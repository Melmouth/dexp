"""SQLite analytical statements over the connector's read snapshot.

The SQL dialect, stored-value rules and validity-column compatibility convention
are confined to this adapter. The common plan executor has no such convention.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timezone
from harness.data.sources import identifier
from harness.analysis.errors import AnalysisError as _Unavailable


class SqliteAnalysis:
    def __init__(self, session, alias, schema, table, resource, settings):
        self.session, self.alias, self.schema, self.table = session, alias, schema, table
        self.resource, self.settings = resource, settings
        from harness.analysis.plans import PlanExecutor

        self.dialect = getattr(session, "driver", "sqlite")
        self.executor = PlanExecutor(session, self.dialect)
        self.columns = session.columns(schema, table)
        if not self.columns:
            raise _Unavailable("table_not_found", "The selected table no longer has observable columns.")
        self.names = {column["name"] for column in self.columns}
        self.target = identifier(schema) + "." + identifier(table)
        self.blocks, self.measurements, self.limitations = [], {}, []
        self.current_filter = ' WHERE "_record_end_date" IS NULL' if "_record_end_date" in self.names else ""

    def column(self, name):
        if name not in self.names:
            raise _Unavailable(
                "query_column_unknown", "The requested column is absent from the physical source schema."
            )
        return identifier(name)

    def query(self, label, sql, limit=1000):
        from harness.analysis.plans import ReadPlan, ReadStep

        step = ReadStep(str(len(self.executor.receipts)), label, sql, limit=limit)
        receipt = self.executor.execute(ReadPlan((step,), self.dialect))[0]
        if receipt["status"] != "completed":
            error = receipt["error"]
            raise _Unavailable(error["code"], error["message"])
        result = receipt["result"]
        self.blocks.append({"label": label, **result})
        return result

    def cells(self, label, sql):
        result = self.query(label, sql, 1)
        if len(result["rows"]) != 1 or result["truncated"]:
            raise _Unavailable(
                "query_result_invalid", "An aggregate did not return its exact bounded result."
            )
        return dict(zip(result["columns"], result["rows"][0]))

    def profile(self, column):
        col = self.column(column)
        stats = self.cells(
            "Statistiques",
            f"SELECT COUNT(*) AS total, COUNT({col}) AS non_null, "
            f"COUNT(DISTINCT {col}) AS distinct_values, "
            f"ROUND(100.0*(COUNT(*)-COUNT({col}))/NULLIF(COUNT(*),0),2) AS null_pct, "
            f"MIN({col}) AS min_val, MAX({col}) AS max_val FROM {self.target}{self.current_filter}",
        )
        self.distribution(column, 10, shape=False)
        self.measurements["profile"] = {"column": column, **stats}
        self.limitations.append(
            "MIN/MAX use SQLite stored values and type affinity; no text identifier is converted to a number."
        )

    def distribution(self, column, limit, *, shape=True):
        col = self.column(column)
        if type(limit) is not int:
            raise _Unavailable("invalid_arguments", "The distribution limit must be an integer.")
        limit = max(1, min(limit, 500))
        where = self.current_filter + (" AND " if self.current_filter else " WHERE ") + f"{col} IS NOT NULL"
        self.query(
            "Distribution",
            f"SELECT {col} AS value, GROUP_CONCAT(DISTINCT typeof({col})) AS stored_type, COUNT(*) AS cnt, "
            f"ROUND(100.0*COUNT(*)/SUM(COUNT(*)) OVER(),2) AS pct FROM {self.target}{where} "
            f"GROUP BY {col} ORDER BY cnt DESC,value LIMIT {limit}",
            limit,
        )
        if not shape:
            return
        data = self.cells(
            "Forme",
            f"WITH comptes AS (SELECT {col} AS v,COUNT(*) AS c "
            f"FROM {self.target}{where} GROUP BY {col}), "
            "total AS (SELECT COALESCE(SUM(c),0) AS n,COUNT(*) AS modalites FROM comptes), "
            f"tete AS (SELECT COALESCE(SUM(c),0) AS masse FROM (SELECT c FROM comptes ORDER BY c DESC LIMIT {limit})) "
            "SELECT total.n AS lignes_non_nulles,total.modalites AS valeurs_distinctes,tete.masse AS masse_top_n, "
            "CASE WHEN total.modalites>1 THEN -SUM((1.0*comptes.c/total.n)*harness_ln(1.0*comptes.c/total.n))"
            "/harness_ln(total.modalites) WHEN total.modalites=1 THEN 0.0 ELSE NULL END AS entropie_normalisee "
            "FROM total CROSS JOIN tete LEFT JOIN comptes ON 1=1 GROUP BY total.n,total.modalites,tete.masse",
        )
        total, head = data["lignes_non_nulles"], data["masse_top_n"]
        data.update(
            tail_rows=total - head,
            tail_pct=(100 * (total - head) / total if total else None),
            population="non_null_stored_values",
            empty=total == 0,
        )
        self.measurements["distribution"] = data

    def freshness(self, column="_modified_date"):
        col = self.column(column)
        # SQLite's Julian-date function understands explicit offsets. Requiring
        # one avoids interpreting a client-local/naive source date as UTC.
        explicit = (
            f"typeof({col})='text' AND length({col})>=20 AND "
            f"substr({col},1,10) GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' "
            f"AND substr({col},1,4) BETWEEN '0001' AND '9999' "
            f"AND date(substr({col},1,10),'+0 days')=substr({col},1,10) "
            f"AND substr({col},12,2) BETWEEN '00' AND '23' "
            f"AND substr({col},15,2) BETWEEN '00' AND '59' "
            f"AND substr({col},18,2) BETWEEN '00' AND '59' AND "
            f"(upper(substr({col},-1))='Z' OR (substr({col},-6,1) IN ('+','-') "
            f"AND substr({col},-3,1)=':')) AND julianday({col}) IS NOT NULL"
        )
        data = self.cells(
            "Fraîcheur",
            f"SELECT MAX({col}) AS last_update_raw,COUNT(*) AS total_rows, "
            f"COUNT({col}) AS non_null_timestamps,COALESCE(SUM(CASE WHEN {explicit} THEN 1 ELSE 0 END),0) AS comparable_timestamps, "
            f"MAX(CASE WHEN {explicit} THEN julianday({col}) END) AS latest_julian_day, "
            f"(julianday('now')-MAX(CASE WHEN {explicit} THEN julianday({col}) END))*24.0 AS comparable_delay_hours, "
            f"strftime('%Y-%m-%dT%H:%M:%fZ','now') AS source_clock_utc FROM {self.target}",
        )
        complete = (
            data["non_null_timestamps"] > 0 and data["non_null_timestamps"] == data["comparable_timestamps"]
        )
        data["delay_hours"] = data["comparable_delay_hours"] if complete else None
        data["timezone_status"] = "explicit_offsets" if complete else "unresolved_or_invalid_timestamps"
        data["global_maximum_verified"] = complete
        data["last_update"] = (
            datetime.fromtimestamp((data["latest_julian_day"] - 2440587.5) * 86400, timezone.utc).isoformat()
            if complete
            else None
        )
        data["date_column"] = column
        self.measurements["freshness"] = data
        if not complete:
            self.limitations.append(
                "Absolute freshness is unmeasured for empty, naive, date-only or invalid timestamps; no timezone or epoch unit was inferred."
            )
        return data

    def completeness(self, columns):
        for name in columns:
            self.column(name)
        expressions = ",".join(
            f"COUNT({identifier(name)}) AS {identifier(name + '_filled')}" for name in columns
        )
        data = self.cells(
            "Nullité",
            f"SELECT COUNT(*) AS total"
            + ("," + expressions if expressions else "")
            + f" FROM {self.target}{self.current_filter}",
        )
        total = data["total"]
        rates = {name: (100 * data[name + "_filled"] / total if total else None) for name in columns}
        self.measurements["completeness"] = {"row_count": total, "fill_pct": rates, "columns": columns}
        return total, {name: value for name, value in rates.items() if value is not None}

    def duplicates(self, columns):
        keys = ",".join(self.column(name) for name in columns)
        self.query(
            "Doublons",
            f"SELECT {keys},COUNT(*) AS nb_duplicates FROM {self.target}{self.current_filter} "
            f"GROUP BY {keys} HAVING COUNT(*)>1 ORDER BY nb_duplicates DESC LIMIT 20",
            20,
        )
        data = self.cells(
            "Ampleur",
            f"WITH groupes AS (SELECT COUNT(*) AS n FROM {self.target}{self.current_filter} "
            f"GROUP BY {keys} HAVING COUNT(*)>1) SELECT COUNT(*) AS duplicate_groups,COALESCE(SUM(n),0) AS implicated_rows, "
            f"(SELECT COUNT(*) FROM {self.target}{self.current_filter}) AS total_rows FROM groupes",
        )
        self.measurements["duplicates"] = data

    def consistency(self, code_column=""):
        from harness.analysis.quality import ConsistencyInput

        if code_column:
            self.column(code_column)
        if not {"_record_start_date", "_record_end_date"} <= self.names:
            self.limitations.append(
                "The conventional validity columns are absent; this does not establish absence of another historization convention."
            )
            return None
        data = self.cells(
            "Dates de validité",
            f"SELECT COUNT(*) AS total_rows, "
            'COALESCE(SUM(CASE WHEN "_record_start_date">"_record_end_date" THEN 1 ELSE 0 END),0) AS incoherent_dates '
            f"FROM {self.target}",
        )
        duplicate_count = 0
        if code_column:
            code = self.column(code_column)
            extra = self.cells(
                "Versions courantes multiples",
                f"SELECT COUNT(*) AS duplicate_groups FROM "
                f'(SELECT {code} FROM {self.target} WHERE "_record_end_date" IS NULL GROUP BY {code} HAVING COUNT(*)>1)',
            )
            duplicate_count = extra["duplicate_groups"]
        self.measurements["consistency"] = {
            **data,
            "active_duplicate_groups": duplicate_count if code_column else None,
            "duplicates_checked": bool(code_column),
            "dates_checked": True,
        }
        self.limitations.append(
            "Validity comparison uses the stored SQLite values; these conventional controls do not establish a business version-selection rule."
        )
        return ConsistencyInput(
            total_rows=data["total_rows"],
            active_duplicates=duplicate_count,
            incoherent_dates=data["incoherent_dates"],
            is_scd2=True,
            duplicates_checked=bool(code_column),
            dates_checked=True,
        )

    def pair(self, name, column, target_schema, target_table, target_column):
        """The old named key checks, without claiming a complete business join."""
        source_column = self.column(column)
        target_columns = self.session.columns(target_schema, target_table)
        names = {item["name"] for item in target_columns}
        if target_column not in names:
            raise _Unavailable(
                "query_column_unknown", "The target column is absent from the physical schema."
            )
        target = identifier(target_schema) + "." + identifier(target_table)
        target_column = identifier(target_column)
        target_filter = ' WHERE "_record_end_date" IS NULL' if "_record_end_date" in names else ""
        if name == "check_cardinality":
            source_where = (
                self.current_filter
                + (" AND " if self.current_filter else " WHERE ")
                + source_column
                + " IS NOT NULL"
            )
            target_where = (
                target_filter + (" AND " if target_filter else " WHERE ") + target_column + " IS NOT NULL"
            )
            data = self.cells(
                "Cardinalité",
                f"WITH source_counts AS (SELECT {source_column},COUNT(*) AS cnt "
                f"FROM {self.target}{source_where} GROUP BY {source_column}), "
                f"target_counts AS (SELECT {target_column},COUNT(*) AS cnt FROM {target}{target_where} GROUP BY {target_column}) "
                "SELECT (SELECT COUNT(*) FROM source_counts) AS source_keys, "
                "(SELECT COUNT(*) FROM source_counts WHERE cnt>1) AS source_duplicates, "
                "(SELECT MAX(cnt) FROM source_counts) AS source_max_per_key, "
                "(SELECT COUNT(*) FROM target_counts) AS target_keys, "
                "(SELECT COUNT(*) FROM target_counts WHERE cnt>1) AS target_duplicates, "
                "(SELECT MAX(cnt) FROM target_counts) AS target_max_per_key",
            )
            if not data["source_keys"] or not data["target_keys"]:
                data["observed_cardinality"] = "unknown"
            else:
                data["observed_cardinality"] = (
                    ("N" if data["source_duplicates"] else "1")
                    + ":"
                    + ("N" if data["target_duplicates"] else "1")
                )
            self.measurements["cardinality"] = data
        else:
            source_filter = ' AND s."_record_end_date" IS NULL' if self.current_filter else ""
            parent_filter = ' AND t."_record_end_date" IS NULL' if target_filter else ""
            data = self.cells(
                "Orphelins",
                f"SELECT COUNT(*) AS orphans, "
                f"(SELECT COUNT(*) FROM {self.target}{self.current_filter}) AS total_child "
                f"FROM {self.target} s WHERE s.{source_column} IS NOT NULL{source_filter} AND NOT EXISTS "
                f"(SELECT 1 FROM {target} t WHERE t.{target_column}=s.{source_column}{parent_filter})",
            )
            data["orphan_rate"] = data["orphans"] / data["total_child"] if data["total_child"] else None
            self.measurements["orphans"] = data
        self.limitations.append(
            "This declared column-pair check does not validate additional business predicates, historical selection or aggregate safety; use the complete relation definition for those claims."
        )

    def quality(self, *, columns=None, code_column="", audit=False, supplied=None):
        from harness.analysis.quality import QualityEngine, FreshnessInput, CompletenessInput

        engine = QualityEngine(self.settings)
        supplied = supplied or {}
        fresh = self.freshness() if "freshness" not in supplied and "_modified_date" in self.names else None
        freshness = supplied.get(
            "freshness",
            (
                FreshnessInput(delay_hours=fresh["delay_hours"])
                if fresh and fresh["delay_hours"] is not None and fresh["delay_hours"] >= 0
                else None
            ),
        )
        configured = self.settings.get_completeness_thresholds(self.alias, self.schema, self.table)
        if columns is None:
            if configured:
                columns = [row["column_name"] for row in configured]
                columns_total = len(columns)
            else:
                skip = {"_id", "_created_date", "_modified_date", "_record_start_date", "_record_end_date"}
                all_columns = [item["name"] for item in self.columns if item["name"] not in skip]
                columns_total, columns = len(all_columns), all_columns[:30]
        else:
            columns_total = len(columns)
        completeness = None
        if columns:
            _, rates = self.completeness(columns)
            completeness = CompletenessInput(fill_rates=rates, columns_total=columns_total) if rates else None
            if audit:
                self.duplicates(columns)
        consistency = self.consistency(code_column)
        report = engine.score_table(
            self.alias,
            self.schema,
            self.table,
            freshness=freshness,
            completeness=completeness,
            consistency=consistency,
            volume=supplied.get("volume"),
            referential=supplied.get("referential"),
        )
        self.measurements["quality"] = asdict(report)
        if supplied.get("referential") is None or supplied.get("volume") is None:
            self.limitations.append(
                "Unavailable referential health or comparable historical volume is not measured by this source audit; absent dimensions are never credited."
            )
        return engine.format_report(report)

    def result(self, name, text=""):
        resources = [self.resource]
        freshness = self.measurements.get("freshness") or {}
        quality = self.measurements.get("quality") or {}
        dimensions = {
            item["name"]: item["measured"] and item["applicable"] for item in quality.get("dimensions", ())
        }
        availability = {
            "schema_version": 1,
            "claims": {
                "observation": bool(self.blocks),
                "freshness": freshness.get("global_maximum_verified") is True,
                "quality": any(dimensions.values())
                if quality
                else any(
                    key in self.measurements
                    for key in (
                        "profile",
                        "distribution",
                        "completeness",
                        "duplicates",
                        "consistency",
                        "cardinality",
                        "orphans",
                    )
                ),
            },
            "quality_dimensions": dimensions,
        }
        return {
            "format": "connector_measurement",
            "schema_version": 1,
            "tool": name,
            "db": self.alias,
            "schema": self.schema,
            "table": self.table,
            "resource": self.resource,
            "resources": resources,
            "dialect": self.dialect,
            "blocks": self.blocks,
            "measurements": self.measurements,
            "claim_availability": availability,
            "execution_plan": {
                "schema_version": 1,
                "steps": [
                    {key: value for key, value in receipt.items() if key != "result"}
                    for receipt in self.executor.receipts
                ],
            },
            "source_state": {
                "read_snapshot": self.session.snapshot_id,
                "observed_at": datetime.now(timezone.utc).isoformat(),
            },
            "scope": {
                "rows": "conventional_current_rows"
                if self.current_filter and name not in {"check_freshness", "find_join_columns"}
                else "all_visible_rows",
                "current_filter_applied": bool(
                    self.current_filter and name not in {"check_freshness", "find_join_columns"}
                ),
                **({"conditions": {"op": "is_null", "operand": {"side": "source", "column": "_record_end_date"}}}
                    if self.current_filter and name not in {"check_freshness", "find_join_columns"} else {}),
            },
            "limitations": self.limitations,
            "text": text,
            "_execution_receipts": list(self.session.receipts),
        }
