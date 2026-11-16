"""PostgreSQL analytical statements behind the connector read-session port."""

from __future__ import annotations

from datetime import datetime, timezone

from harness.analysis.errors import AnalysisError
from .sqlite_analysis import SqliteAnalysis


class PostgresAnalysis(SqliteAnalysis):
    """Share aggregation and scoring, specialize only source SQL/type semantics."""

    def __init__(self, *arguments, temporal_timezone=None, **kwargs):
        super().__init__(*arguments, **kwargs)
        self.temporal_timezone = temporal_timezone

    def profile(self, column):
        col = self.column(column)
        kind = next(item["type"] for item in self.columns if item["name"] == column).strip().casefold()
        minimum, maximum = (
            ("BOOL_AND", "BOOL_OR") if kind in {"boolean", "bool", "pg_catalog.bool"} else ("MIN", "MAX")
        )
        stats = self.cells(
            "Statistiques",
            f"SELECT COUNT(*) AS total, COUNT({col}) AS non_null, "
            f"COUNT(DISTINCT {col}) AS distinct_values, "
            f"ROUND(100.0*(COUNT(*)-COUNT({col}))/NULLIF(COUNT(*),0),2) AS null_pct, "
            f"{minimum}({col}) AS min_val, {maximum}({col}) AS max_val "
            f"FROM {self.target}{self.current_filter}",
        )
        self.distribution(column, 10, shape=False)
        self.measurements["profile"] = {"column": column, **stats}

    def distribution(self, column, limit, *, shape=True):
        col = self.column(column)
        if type(limit) is not int:
            raise AnalysisError("invalid_arguments", "The distribution limit must be an integer.")
        limit = max(1, min(limit, 500))
        where = self.current_filter + (" AND " if self.current_filter else " WHERE ") + f"{col} IS NOT NULL"
        self.query(
            "Distribution",
            f"SELECT {col} AS value, pg_typeof({col})::text AS stored_type, "
            f"COUNT(*) AS cnt, ROUND(100.0*COUNT(*)/SUM(COUNT(*)) OVER(),2) AS pct "
            f"FROM {self.target}{where} GROUP BY {col} ORDER BY cnt DESC,value LIMIT {limit}",
            limit,
        )
        if not shape:
            return
        data = self.cells(
            "Forme",
            f"WITH comptes AS (SELECT {col} AS v,COUNT(*) AS c "
            f"FROM {self.target}{where} GROUP BY {col}), "
            "total AS (SELECT COALESCE(SUM(c),0) AS n,COUNT(*) AS modalites FROM comptes), "
            f"tete AS (SELECT COALESCE(SUM(c),0) AS masse FROM (SELECT c FROM comptes ORDER BY c DESC LIMIT {limit}) AS head) "
            "SELECT total.n AS lignes_non_nulles,total.modalites AS valeurs_distinctes,tete.masse AS masse_top_n, "
            "CASE WHEN total.modalites>1 THEN -SUM((1.0*comptes.c/total.n)*LN(1.0*comptes.c/total.n))"
            "/LN(total.modalites) WHEN total.modalites=1 THEN 0.0 ELSE NULL END AS entropie_normalisee "
            "FROM total CROSS JOIN tete LEFT JOIN comptes ON 1=1 GROUP BY total.n,total.modalites,tete.masse",
        )
        # PostgreSQL NUMERIC aggregates cross the connector boundary as exact
        # decimal strings. Counts stay exact integers before deriving a ratio.
        total, head = int(data["lignes_non_nulles"]), int(data["masse_top_n"])
        data.update(
            lignes_non_nulles=total,
            masse_top_n=head,
            tail_rows=total - head,
            tail_pct=100 * (total - head) / total if total else None,
            population="non_null_stored_values",
            empty=total == 0,
        )
        self.measurements["distribution"] = data

    def freshness(self, column="_modified_date"):
        col = self.column(column)
        kind = next(item["type"] for item in self.columns if item["name"] == column).casefold()
        if kind in {"timestamp with time zone", "timestamptz"}:
            timestamp, timezone_status = col, "source_timestamp_with_timezone"
        elif kind in {"timestamp without time zone", "timestamp"} and self.temporal_timezone:
            from zoneinfo import ZoneInfo

            ZoneInfo(self.temporal_timezone)
            zone = self.temporal_timezone.replace("'", "''")
            timestamp, timezone_status = f"({col} AT TIME ZONE '{zone}')", "configured_source_timezone"
        else:
            data = self.cells(
                "Dates observées",
                f"SELECT MAX({col}) AS last_update_raw, "
                f"COUNT(*) AS total_rows, COUNT({col}) AS non_null_timestamps FROM {self.target}",
            )
            data.update(
                delay_hours=None,
                last_update=None,
                global_maximum_verified=False,
                timezone_status="unresolved_timestamp_semantics",
                date_column=column,
            )
            self.measurements["freshness"] = data
            self.limitations.append(
                "Absolute freshness requires a timezone-aware timestamp or an explicitly configured source timezone; no timestamp interpretation was inferred."
            )
            return data
        data = self.cells(
            "Fraîcheur",
            f"SELECT MAX({col}) AS last_update_raw, "
            f"MAX({timestamp}) AS last_update, COUNT(*) AS total_rows, COUNT({col}) AS non_null_timestamps, "
            f"EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP-MAX({timestamp})))/3600.0 AS delay_hours, "
            f"CURRENT_TIMESTAMP AS source_clock_utc FROM {self.target}",
        )
        complete = data["non_null_timestamps"] > 0 and data["delay_hours"] is not None
        data.update(date_column=column, global_maximum_verified=complete, timezone_status=timezone_status)
        if data["delay_hours"] is not None:
            data["delay_hours"] = float(data["delay_hours"])
        self.measurements["freshness"] = data
        if not complete:
            self.limitations.append(
                "The selected timestamp has no non-null observation; freshness is unmeasured."
            )
        return data

    def consistency(self, code_column=""):
        result = super().consistency(code_column)
        self.limitations = [
            value.replace("stored SQLite values", "stored PostgreSQL values") for value in self.limitations
        ]
        return result

    def table_profile(self):
        """Physical columns and all/current row counts share this snapshot."""
        current = (
            ',COUNT(*) FILTER (WHERE "_record_end_date" IS NULL) AS current_rows'
            if self.current_filter
            else ""
        )
        data = self.cells(
            "Volume et statistiques", f"SELECT COUNT(*) AS total_rows{current} FROM {self.target}"
        )
        self.measurements["profile"] = {
            "row_count": data["total_rows"],
            **data,
            "columns": self.columns,
            "historization_observation": bool(self.current_filter),
        }
        self.limitations.append(
            "Current-row counts use the observed validity-column convention; they do not establish a business version-selection rule."
        )
        return self.result("profile_table")

    def result(self, name, text=""):
        value = super().result(name, text)
        value["dialect"] = "postgres"
        value["source_state"]["observed_at"] = datetime.now(timezone.utc).isoformat()
        return value
