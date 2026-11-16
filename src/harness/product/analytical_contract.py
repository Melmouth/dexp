"""Typed obligations and receipt-bound analytical scope, independent of a model.

Intent selects obligations. Only committed, server-produced observations can
discharge them; a function name, prompt claim or decorative SQL filter cannot.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
import hashlib
import json
import re

_MONTHS = {
    name: index
    for index, names in enumerate(
        [
            ("janvier", "january"),
            ("fevrier", "february"),
            ("mars", "march"),
            ("avril", "april"),
            ("mai", "may"),
            ("juin", "june"),
            ("juillet", "july"),
            ("aout", "august"),
            ("septembre", "september"),
            ("octobre", "october"),
            ("novembre", "november"),
            ("decembre", "december"),
        ],
        1,
    )
    for name in names
}


@dataclass(frozen=True)
class PeriodConstraint:
    status: str
    start: str | None = None
    end: str | None = None
    end_exclusive: bool = True
    basis: str = "authenticated_user_request"
    schema_version: int = 2
    windows: tuple[dict, ...] = ()


def requested_period(text, required):
    if not required:
        return PeriodConstraint("not_requested")
    days = re.findall(r"\b((?:19|20)\d\d-\d\d-\d\d)\b", text)
    month_mentions = list(re.finditer(r"\b(" + "|".join(_MONTHS) + r")\b", text))
    named_months = [match[1] for match in month_mentions]
    years = re.findall(r"\b((?:19|20)\d\d)\b", text)
    # An explicit situation date is a single day, not its enclosing month.
    # Resolve only one literal date under these closed FR/EN markers.
    marker = r"\b(?:au|a la date du|as of|on)\s+"
    point = re.search(marker + r"(\d{1,2})(?:er|st|nd|rd|th)?\s+(" + "|".join(_MONTHS)
        + r")\s+((?:19|20)\d\d)\b", text)
    iso_point = re.search(marker + r"((?:19|20)\d\d-\d\d-\d\d)\b", text)
    if (point and len(month_mentions) == 1 and not days and len(years) == 1
            or iso_point and len(days) == 1 and not month_mentions and len(years) == 1):
        try:
            lower = date(int(point[3]),_MONTHS[point[2]],int(point[1])) if point else date.fromisoformat(iso_point[1])
            return PeriodConstraint("resolved",lower.isoformat(),(lower+timedelta(days=1)).isoformat())
        except (ValueError,OverflowError):
            return PeriodConstraint("unresolved")
    if point or iso_point:
        return PeriodConstraint("unresolved")
    # A month can be repeated as the explicit deadline of a different event:
    # active during February, assigned from orders on or before 28 February.
    # That repetition is not a second comparison window. Keep arbitrary day
    # ranges, conflicting years and unqualified month references unresolved.
    if 1 < len(month_mentions) <= 24 and not days:
        identities = []
        bare_month = False
        for match in month_mentions:
            adjacent = re.match(r"\s+((?:19|20)\d\d)\b", text[match.end() :])
            if adjacent is None:
                break
            year, month = int(adjacent[1]), _MONTHS[match[1]]
            day = re.search(r"\b(\d{1,2})\s+$", text[:match.start()])
            if day:
                if not re.search(r"\b(?:au plus tard(?: le)?|on or before|by)\s+$", text[:day.start()]):
                    break
                try:
                    date(year, month, int(day[1]))
                except ValueError:
                    break
            else:
                bare_month = True
            identities.append((year, month))
        if (bare_month and len(identities) == len(month_mentions) and len(set(identities)) == 1
                and set(years) == {str(identities[0][0])}):
            year, month = identities[0]
            lower = date(year, month, 1)
            upper = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
            return PeriodConstraint("resolved", lower.isoformat(), upper.isoformat())
    if len(named_months) > 1 and not days:
        connectors = (
            r"(?:\s+(?:19|20)\d\d)?\s*(?:,|et|and|vs\.?|versus|a|à|to|through|-)\s*(?:de\s+|en\s+|in\s+)?"
        )
        if len(month_mentions) > 24 or any(
            not re.fullmatch(connectors, text[left.end() : right.start()])
            for left, right in zip(month_mentions, month_mentions[1:])
        ):
            return PeriodConstraint("unresolved")
        windows = []
        for match in month_mentions:
            adjacent = re.match(r"\s+((?:19|20)\d\d)\b", text[match.end() :])
            year = int(adjacent[1]) if adjacent else int(years[0]) if len(set(years)) == 1 else None
            if year is None:
                return PeriodConstraint("unresolved")
            month = _MONTHS[match[1]]
            lower = date(year, month, 1)
            upper = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
            window = {
                "status": "resolved",
                "start": lower.isoformat(),
                "end": upper.isoformat(),
                "end_exclusive": True,
                "mode": "window",
            }
            if window not in windows:
                windows.append(window)
        if len(windows) > 1:
            return PeriodConstraint("resolved", windows=tuple(windows))
        return PeriodConstraint("resolved", windows[0]["start"], windows[0]["end"])
    if named_months and (len(years) != 1 or days):
        return PeriodConstraint("unresolved")
    try:
        if len(days) == 2:
            lower, upper = (date.fromisoformat(value) for value in days)
            if lower <= upper:
                return PeriodConstraint(
                    "resolved", lower.isoformat(), (upper + timedelta(days=1)).isoformat()
                )
        matches = list(re.finditer(r"\b(" + "|".join(_MONTHS) + r")\s+((?:19|20)\d\d)\b", text))
        if len(matches) == 1:
            month, year = _MONTHS[matches[0][1]], int(matches[0][2])
            lower = date(year, month, 1)
            upper = date(year + 1, 1, 1) if month == 12 else date(year, month + 1, 1)
            return PeriodConstraint("resolved", lower.isoformat(), upper.isoformat())
        if (
            len(years) == 1
            and not days
            and not named_months
            and not re.search(r"\b(?:mois|month|trimestre|quarter|periode|period)\b", text)
        ):
            year = int(years[0])
            return PeriodConstraint(
                "resolved", date(year, 1, 1).isoformat(), date(year + 1, 1, 1).isoformat()
            )
    except (ValueError, OverflowError):
        pass
    return PeriodConstraint("unresolved")


def obligation_contract(text, *, kind, claims, period_required):
    period = requested_period(text, period_required)
    mode = "overlap" if re.search(r"\b(?:actif\w*|activ\w*|en cours|in force)\b", text) else "window"
    return {
        "schema_version": 1,
        "kind": kind,
        "authority": "authenticated_user_request",
        "obligations": [
            {"kind": claim, "required": True, "support": "committed_scoped_measurement"}
            for claim in dict.fromkeys(["observation", *claims])
        ]
        if kind == "analysis"
        else [],
        "period": dict(
            asdict(period),
            mode=mode,
            quantifier="all",
            windows=[dict(window, mode=mode) for window in period.windows],
        ),
        "unknown_is_empirical_evidence": False,
    }


def candidate_asserts_empirical(text):
    """A conservative fallback for an unclassified request, never proof of truth."""
    from .methodology_intent import normalized

    value = normalized(text)
    if re.search(
        r"\b(?:je ne peux|impossible de|non verifie|not verified|cannot confirm|unable to|reste a verifier)\b",
        value,
    ):
        return False
    entities = r"(?:factures?|invoices?|fournisseurs?|suppliers?|acheteurs?|buyers?|contrats?|contracts?|commandes?|orders?|donnees|records?|lignes?|rows?)"
    return bool(
        re.search(r"\b(?:aucun\w*|tous|toutes|chaque|all|every|no)\b.{0,60}\b" + entities + r"\b", value)
        or re.search(
            r"\b"
            + entities
            + r"\b.{0,100}\b(?:\d+(?:[.,]\d+)?|plus|moins|more|less|higher|lower|doubl\w*|duplicate\w*|absent\w*|missing|impaye\w*|unpaid)\b",
            value,
        )
    )


def _iso(value):
    if not isinstance(value, str):
        return None
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return date.fromisoformat(value)
        point = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if point.hour or point.minute or point.second or point.microsecond:
            return None
        if point.utcoffset() is not None and point.utcoffset() != timedelta(0):
            return None
        return point.date()
    except ValueError:
        return None


def period_matches(period, observations):
    if not isinstance(period, dict) or period.get("status") == "not_requested":
        return True
    if period.get("status") != "resolved":
        return False
    if period.get("windows"):
        return all(period_matches(window, observations) for window in period["windows"])
    start, end = _iso(period.get("start")), _iso(period.get("end"))
    if start is None or end is None:
        return False
    for item in observations:
        if period.get("mode", "window") != item.get("mode", "window"):
            continue
        lower, upper = _iso(item.get("start")), _iso(item.get("end"))
        if lower == start and upper is not None:
            exclusive = item.get("end_exclusive", True)
            if (exclusive is True and upper == end) or (
                exclusive is False and upper + timedelta(days=1) == end
            ):
                return True
        # A measured monthly grouping retains each requested month within one
        # enclosing query. A single ungrouped total cannot prove a comparison.
        if (
            item.get("partition_unit") == "month"
            and period.get("mode", "window") == "window"
            and lower is not None
            and upper is not None
            and start.day == 1
            and end
            == (date(start.year + 1, 1, 1) if start.month == 12 else date(start.year, start.month + 1, 1))
        ):
            limit = upper if item.get("end_exclusive", True) is True else upper + timedelta(days=1)
            if lower <= start and limit >= end:
                return True
    return False


def period_windows(period):
    """Closed AND units; a single-window v1 contract remains compatible."""
    if not isinstance(period, dict) or period.get("status") != "resolved":
        return []
    return period.get("windows") or [period]


def sql_periods(sql):
    """Return explicit bounded temporal predicates; reject OR/NOT shortcuts.

    These are facts about executed predicates, not certification that the
    chosen business date is the right one. Statement resolution binds objects.
    """
    try:
        from sqlglot import exp, parse
        from sqlglot.optimizer.scope import Scope, traverse_scope

        def operand(value):
            while isinstance(value, (exp.Cast, exp.Paren)):
                value = value.this
            if isinstance(value, exp.Column):
                return ("column", value.sql().casefold())
            if isinstance(value, exp.Literal) and value.is_string and _iso(value.this):
                return ("date", value.this)
            return None

        def monthly_partitions(scope):
            query = scope.expression
            group = query.args.get("group")
            if group is None or scope is not scopes[-1]:
                return set()
            selected = query.expressions
            aliases = {item.alias.casefold(): item.this for item in selected if isinstance(item, exp.Alias)}
            result = set()
            for item in group.expressions:
                if isinstance(item, exp.Literal) and not item.is_string and item.this.isdigit():
                    index = int(item.this) - 1
                    if not 0 <= index < len(selected):
                        continue
                    item = selected[index]
                elif isinstance(item, exp.Column) and not item.table:
                    item = aliases.get(item.name.casefold(), item)
                if isinstance(item, exp.Alias):
                    item = item.this
                if not any(
                    item == (value.this if isinstance(value, exp.Alias) else value) for value in selected
                ):
                    continue
                column = None
                if isinstance(item, (exp.DateTrunc, exp.TimestampTrunc)):
                    unit = item.args.get("unit")
                    if str(getattr(unit, "this", "")).casefold() == "month":
                        column = item.this
                elif isinstance(item, exp.Anonymous) and item.name.casefold() == "strftime":
                    args = item.expressions
                    if (
                        len(args) == 2
                        and isinstance(args[0], exp.Literal)
                        and args[0].is_string
                        and args[0].this == "%Y-%m"
                    ):
                        column = args[1]
                if isinstance(column, exp.Column):
                    result.add(column.sql().casefold())
            return result

        def predicates(node):
            if isinstance(node, exp.Paren):
                return predicates(node.this)
            if isinstance(node, exp.And):
                return predicates(node.left) + predicates(node.right)
            if isinstance(node, exp.Or):
                left, right = node.left, node.right
                while isinstance(left, exp.Paren):
                    left = left.this
                while isinstance(right, exp.Paren):
                    right = right.this
                for null_check, bound in ((left, right), (right, left)):
                    if (
                        isinstance(null_check, exp.Is)
                        and isinstance(null_check.this, exp.Column)
                        and isinstance(null_check.expression, exp.Null)
                        and isinstance(bound, (exp.GTE, exp.GT))
                        and isinstance(bound.left, exp.Column)
                        and operand(bound.right)
                        and bound.left.sql().casefold() == null_check.this.sql().casefold()
                    ):
                        return [(bound, True)]
                return []
            if isinstance(node, exp.Not):
                return []
            return [(node, False)]

        answer = []
        for tree in parse(sql):
            if tree is None:
                continue
            if isinstance(tree, exp.Union):
                branches = []

                def contributing(node):
                    if isinstance(node, exp.Union):
                        contributing(node.this)
                        contributing(node.expression)
                    elif isinstance(node, exp.Select):
                        branch = node.copy()
                        if tree.args.get("with_") is not None:
                            if branch.args.get("with_") is not None:
                                branches.append([])
                                return
                            branch.set("with_", tree.args["with_"].copy())
                        branches.append(sql_periods(branch.sql()))
                    else:
                        branches.append([])

                contributing(tree)
                # A bounded branch cannot qualify another UNION branch. Only
                # windows genuinely covered by every contributing population
                # belong to this executed statement's common scope.
                if branches and all(branches):
                    for candidate in branches[0]:
                        requirement = dict(candidate, status="resolved")
                        if all(period_matches(requirement, periods) for periods in branches[1:]):
                            common = dict(
                                candidate,
                                contributing_branches=len(branches),
                                scope="all_contributing_union_branches",
                            )
                            if candidate.get("partition_unit") and not all(
                                any(
                                    item.get("partition_unit") == candidate["partition_unit"]
                                    and period_matches(requirement, [item])
                                    for item in periods
                                )
                                for periods in branches[1:]
                            ):
                                common.pop("partition_unit", None)
                            answer.append(common)
                continue
            scopes = list(traverse_scope(tree))
            if not scopes or not isinstance(scopes[-1].expression, exp.Select):
                continue
            from .temporal_entailment import event_interval_periods

            answer.extend(event_interval_periods(tree))
            selected,visited = [],set()

            def column_origin(scope,column,depth=0):
                """A literal counted key must survive both sides of a CTE join."""
                if depth>=8 or not isinstance(column,exp.Column):
                    return None
                sources=scope.selected_sources
                aliases=[name for name in sources if not column.table or name.casefold()==column.table.casefold()]
                if len(aliases)!=1:
                    return None
                producer=sources[aliases[0]][1]
                if isinstance(producer,exp.Table):
                    def identifier(value):
                        return value.name if value.args.get('quoted') else value.name.casefold()
                    return tuple(identifier(part) for part in producer.parts),identifier(column.this)
                if not isinstance(producer,Scope):
                    return None
                projected=[item for item in producer.expression.expressions
                    if item.alias_or_name.casefold()==column.name.casefold()]
                if len(projected)==1:
                    value=projected[0]
                    return column_origin(producer,value.this if isinstance(value,exp.Alias) else value,depth+1)
                if not projected and len(producer.selected_sources)==1 and any(
                        isinstance(item,exp.Star) for item in producer.expression.expressions):
                    value=column.copy();value.set('table',None)
                    return column_origin(producer,value,depth+1)
                return None

            def visit(scope, *, overlap_only=False, needed=None):
                identity=(id(scope),overlap_only,None if needed is None else tuple(sorted(needed)))
                if identity in visited:
                    return
                visited.add(identity)
                sources = scope.selected_sources
                columns = [
                    column
                    for aggregate in scope.expression.find_all(exp.AggFunc)
                    if aggregate.find_ancestor(exp.Select) is scope.expression
                    for column in aggregate.find_all(exp.Column)
                ]
                aliases = {column.table.casefold() for column in columns if column.table}
                if not aliases:
                    aliases = {next(iter(sources)).casefold()} if sources else set()
                # A reachable INNER JOIN CTE can restrict the counted keys
                # without producing the aggregate column itself. Follow an
                # exact equality to the DISTINCT counted key, tracked through
                # each projection, never an arbitrary projected grouping key,
                # an unused CTE,
                # optional LEFT/FULL join or a decorative ON 1=1 predicate.
                grain = []
                for item in scope.expression.expressions:
                    if needed is not None and item.alias_or_name.casefold() not in needed:
                        continue
                    for count in item.find_all(exp.Count):
                        if count.find_ancestor(exp.Select) is not scope.expression:
                            continue
                        distinct=count.this
                        if (isinstance(distinct,exp.Distinct) and distinct.expressions
                                and all(isinstance(value,exp.Column) for value in distinct.expressions)):
                            grain.extend(distinct.expressions)
                    if isinstance(item, exp.Alias):
                        item = item.this
                    if needed is not None and isinstance(item,exp.Column):
                        grain.append(item)
                projected={column.sql().casefold() for column in grain}
                if overlap_only:
                    # The interval must constrain the role carrying this key,
                    # not another alias of the same physical dataset.
                    aliases={column.table.casefold() for column in grain if column.table}
                    if not aliases and grain and len(sources)==1:
                        aliases={next(iter(sources)).casefold()}
                interval_filters = {}
                for join in scope.expression.args.get("joins") or []:
                    alias = join.this.alias_or_name.casefold()
                    if (join.args.get("side") or str(join.args.get("kind") or "").upper() not in {"", "INNER"}
                            or alias not in sources or not isinstance(sources[alias][1], Scope)):
                        continue
                    condition = join.args.get("on")
                    if condition is None:
                        continue
                    for equality, _ in predicates(condition):
                        if not isinstance(equality, exp.EQ):
                            continue
                        for key, measured in ((equality.left, equality.right), (equality.right, equality.left)):
                            if (isinstance(key, exp.Column) and key.table.casefold() == alias
                                    and isinstance(measured, exp.Column) and measured.sql().casefold() in projected
                                    and measured.table.casefold() != alias
                                    and column_origin(scope,key) is not None
                                    and column_origin(scope,key)==column_origin(scope,measured)):
                                aliases.add(alias)
                                interval_filters.setdefault(alias,set()).add(key.name.casefold())
                selected.append((scope, aliases, overlap_only))
                for alias, (_, producer) in sources.items():
                    if alias.casefold() in aliases and isinstance(producer, Scope):
                        keys={column.name.casefold() for column in grain if column.table.casefold()==alias.casefold()
                            or not column.table and len(sources)==1}
                        keys.update(interval_filters.get(alias.casefold(),()))
                        visit(producer,overlap_only=overlap_only or alias.casefold() in interval_filters,
                            needed=keys if needed is not None or grain else None)

            visit(scopes[-1])
            for scope, aliases, overlap_only in selected:
                where = scope.expression.args.get("where")
                if where is None:
                    continue
                bounds = {}
                nullable = set()
                for node, open_end in predicates(where.this):
                    if isinstance(node, exp.Between):
                        column, low, high = (
                            operand(node.this),
                            operand(node.args.get("low")),
                            operand(node.args.get("high")),
                        )
                        if column and low and high and column[0] == "column" and low[0] == high[0] == "date":
                            bounds[column[1]] = {
                                "column": column[1],
                                "start": low[1],
                                "end": high[1],
                                "end_exclusive": False,
                            }
                    elif isinstance(node, (exp.GTE, exp.GT, exp.LT, exp.LTE, exp.EQ)):
                        left, right = operand(node.left), operand(node.right)
                        if not left or not right:
                            continue
                        reverse = left[0] == "date" and right[0] == "column"
                        column, literal = (right, left) if reverse else (left, right)
                        if column[0] != "column" or literal[0] != "date":
                            continue
                        current = bounds.setdefault(column[1], {"column": column[1]})
                        if open_end:
                            nullable.add(column[1])
                        kind = type(node)
                        if kind is exp.EQ:
                            current.update(start=literal[1], end=literal[1], end_exclusive=False)
                        elif kind in ((exp.LTE, exp.LT) if reverse else (exp.GTE, exp.GT)):
                            if kind is (exp.LTE if reverse else exp.GTE):
                                current["start"] = literal[1]
                        else:
                            current.update(
                                end=literal[1], end_exclusive=kind is (exp.GT if reverse else exp.LT)
                            )
                for column, item in bounds.items():
                    pieces = column.replace('"', "").split(".")
                    qualifier = pieces[-2] if len(pieces) > 1 else None
                    if qualifier is not None and qualifier not in aliases:
                        continue
                    if qualifier is None and len(scope.selected_sources) != 1:
                        continue
                    if "start" in item and "end" in item and column not in nullable and not overlap_only:
                        if column in monthly_partitions(scope):
                            item = dict(item, partition_unit="month")
                        answer.append(item)
                # An active interval overlaps a window when its start precedes
                # the window end and its end follows the window start. The two
                # endpoints must belong to the same measured source role.
                for beginning, upper in bounds.items():
                    if "end" not in upper or "start" in upper:
                        continue
                    for ending, lower in bounds.items():
                        if beginning == ending or "start" not in lower or "end" in lower:
                            continue
                        a = beginning.replace('"', "").split(".")
                        b = ending.replace('"', "").split(".")
                        left_alias = a[-2] if len(a) > 1 else None
                        right_alias = b[-2] if len(b) > 1 else None
                        if left_alias != right_alias or left_alias is not None and left_alias not in aliases:
                            continue
                        if left_alias is None and len(scope.selected_sources) != 1:
                            continue
                        if (
                            _iso(lower["start"])
                            and _iso(upper["end"])
                            and _iso(lower["start"]) < _iso(upper["end"])
                        ):
                            answer.append(
                                {
                                    "mode": "overlap",
                                    "start": lower["start"],
                                    "end": upper["end"],
                                    "end_exclusive": upper.get("end_exclusive", True),
                                    "start_column": beginning,
                                    "end_column": ending,
                                    "open_end_allowed": ending in nullable,
                                }
                            )
        return answer
    except Exception:
        return []


def result_observation(semantics, data):
    """Consume only the explicit verified-result contract, never model arguments."""
    value = data.get("observation") if isinstance(data, dict) else None
    if value is None and isinstance(data, dict) and data.get("format") == "file_result":
        value = _file_observation(data)
    if value is None:
        value = _producer_observation(semantics, data)
    if not isinstance(value, dict) or value.get("schema_version") != 1 or value.get("measured") is not True:
        return {"measured": False, "subjects": [], "measures": [], "periods": []}
    subjects = value.get("subjects", [])
    measures = value.get("measures", [])
    periods = value.get("periods", [])
    if (
        not isinstance(subjects, list)
        or not subjects
        or len(subjects) > 128
        or any(not isinstance(item, str) or not item or len(item) > 4096 for item in subjects)
        or not isinstance(measures, list)
        or len(measures) > 256
        or not isinstance(periods, list)
        or len(periods) > 128
    ):
        return {"measured": False, "subjects": [], "measures": [], "periods": []}
    valid = [item for item in measures if isinstance(item, dict) and item.get("kind") in semantics.supports]
    return {
        "measured": bool(valid),
        "subjects": subjects,
        "measures": valid,
        "periods": periods,
        "population": value.get("population"),
        "source_sha256": value.get("source_sha256"),
    }


def _producer_observation(semantics, data):
    """Share producer availability without inventing aggregate semantics.

    A generic table of numbers does not establish a SUM, a business population,
    or the user's requested period. Detailed measures must be explicit in the
    backend contract; the common receipt can establish a scoped observation.
    """
    from harness.core.observations import claim_availability, result_observation_view

    view = result_observation_view(data)
    availability = claim_availability(data)
    if (view is None or not view['executed'] or availability is None
            or availability['claims'].get('observation') is not True):
        return None
    subjects = [value for value in view['resources'] if isinstance(value, str) and value]
    if not subjects:
        return None
    measures = []
    if 'observation' in semantics.supports:
        measures.append({'kind': 'observation', 'operation': 'reported_measurement',
            'population_scope': 'reported_producer_scope',
            'population_complete': view['coverage'].get('truncated') is False})
    # This is an explicit producer field, never inferred from the name of the
    # tool, a SQL string, a scalar cell, or a rendered paragraph.
    declared = view['payload'].get('measures', [])
    for measure in declared[:256] if isinstance(declared, list) else []:
        if (isinstance(measure, dict) and measure.get('kind') in semantics.supports
                and availability['claims'].get(measure['kind']) is True):
            measures.append(measure)
    return {'schema_version': 1, 'measured': bool(measures), 'subjects': subjects,
        'measures': measures, 'periods': [], 'population': 'reported_producer_scope'}


def _file_observation(data):
    """Facts from the isolated worker's typed file receipt, not its rendered text."""
    from harness.core.observations import result_observation_view

    producer = result_observation_view(data)
    if producer is None:
        return None
    files = data.get("source_files")
    meta = data.get("meta")
    command = data.get("command")
    if not isinstance(files, list) or not isinstance(meta, dict):
        return None
    sources = [
        item
        for item in files
        if isinstance(item, dict)
        and isinstance(item.get("sha256"), str)
        and re.fullmatch("[a-f0-9]{64}", item["sha256"])
        and isinstance(item.get("resource"), str)
        and item['resource'] in producer['resources']
    ]
    if not sources:
        return None
    # New, model-authored contents are artifacts, not observations of a source.
    if command not in {"inspect", "read", "search", "write", "join", "export"}:
        return None
    measures = []
    from harness.results.file_relations import relationship_observation
    relationship = relationship_observation(data)
    if relationship is not None:
        measures.append(relationship)
    if command in {"inspect", "read", "search"}:
        rows = meta.get("rows_total")
        if type(rows) is int and rows >= 0:
            measures.append(
                {
                    "kind": "count",
                    "operation": "count",
                    "value": rows,
                    "population_complete": True,
                    "population_scope": "entire_source_file",
                }
            )
        if command in {"read", "search"}:
            measures.append(
                {
                    "kind": "observation",
                    "population_scope": "returned_source_rows",
                    "population_complete": meta.get("truncated") is False,
                }
            )
    reports = []

    def walk(operations):
        for op in operations if isinstance(operations, list) else []:
            if not isinstance(op, dict):
                continue
            name = op.get("op")
            details = op.get("details")
            if name in {"aggregate_rows", "pivot_table"}:
                reports.append(op)
            if name in {"aggregate_rows", "pivot_table", "partition_sheets", "consolidate_sheets"}:
                measures.append(
                    {
                        "kind": "observation",
                        "operation": name,
                        "population_scope": "transformed_file",
                        "population_complete": meta.get("truncated") is not True,
                    }
                )
            if isinstance(details, dict):
                walk(details.get("operations"))

    if command in {"write", "join"}:
        walk(meta.get("operations"))
    periods = []
    operations = meta.get("executed_operations")
    try:
        digest = hashlib.sha256(
            json.dumps(
                operations, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
            ).encode()
        ).hexdigest()
        verified = isinstance(operations, list) and digest == meta.get("executed_plan_sha256")
    except (TypeError, ValueError):
        verified = False
    if command == "write" and verified:
        report_index = 0
        for operation in operations:
            if not isinstance(operation, dict):
                continue
            if operation.get("op") == "filter_rows":
                periods.extend(predicate_periods(operation.get("predicate")))
            if operation.get("op") not in {"aggregate_rows", "pivot_table"}:
                continue
            while report_index < len(reports) and reports[report_index].get("op") != operation["op"]:
                report_index += 1
            if report_index == len(reports):
                continue
            report = reports[report_index]
            report_index += 1
            actual = report.get("measured_result") or {}
            headers, rows, types = actual.get("headers"), actual.get("rows"), actual.get("row_types")
            if (
                actual.get("complete") is not True
                or not isinstance(headers, list)
                or not isinstance(rows, list)
                or not rows
                or not isinstance(types, list)
                or len(types) != len(rows)
            ):
                continue
            specifications = (
                operation.get("aggregations", [])
                if operation["op"] == "aggregate_rows"
                else [{"function": operation.get("function", "error"), "column": operation.get("values")}]
            )
            for spec in specifications:
                function = spec.get("function")
                column = spec.get("column")
                if function not in {"sum", "avg", "min", "max", "count", "count_values"}:
                    continue
                name = spec.get("as") or (function + "_" + column if column is not None else function)
                positions = (
                    ([headers.index(name)] if name in headers else [])
                    if operation["op"] == "aggregate_rows"
                    else [
                        index
                        for index, header in enumerate(headers)
                        if header not in operation.get("index", [])
                    ]
                )
                if not positions or any(
                    index >= len(row)
                    or index >= len(kinds)
                    or kinds[index] not in {"int", "float", "Decimal", "NoneType"}
                    for row, kinds in zip(rows, types)
                    for index in positions
                ):
                    continue
                measures.append(
                    {
                        "kind": "count" if function in {"count", "count_values"} else "amount",
                        "operation": function,
                        "column": column,
                        "grouped": bool(operation.get("group_by") or operation.get("index")),
                        "population_complete": True,
                        "population_scope": "executed_operation_result",
                        "result_complete": True,
                        "result_headers": headers,
                        "result_rows": rows,
                        "result_types": types,
                    }
                )
        scoped = [
            item
            for item in operations
            if isinstance(item, dict) and item.get("op") in {"filter_rows", "aggregate_rows", "pivot_table"}
        ]
        if len({item.get("sheet") for item in scoped}) > 1 or any(
            isinstance(item, dict)
            and item.get("op")
            in {"create_sheet", "copy_sheet", "rename_sheet", "delete_sheet", "consolidate_sheets"}
            for item in operations
        ):
            # A filter on one worksheet cannot prove the temporal population of
            # another. Complex sheet lineage requires explicit backend scope.
            periods = []
    return {
        "schema_version": 1,
        "measured": bool(measures),
        "subjects": [item["resource"] for item in sources],
        "measures": measures,
        "periods": periods,
        "population": "verified_file_snapshot",
        "source_sha256": sources[0]["sha256"],
    }


def predicate_periods(predicate):
    """Describe bounds from a predicate confirmed in a successfully executed plan."""

    def parts(value):
        if not isinstance(value, dict):
            return []
        if set(value) == {"and"} and isinstance(value["and"], list):
            return [node for child in value["and"] for node in parts(child)]
        if "or" in value or "not" in value:
            return []
        return [value]

    columns = {}
    for node in parts(predicate):
        column = node.get("column")
        value = node.get("value")
        operator = node.get("operator")
        if isinstance(value, dict) and set(value) == {"typed_value"}:
            value = (value.get("typed_value") or {}).get("value")
        if not isinstance(column, str) or _iso(value) is None:
            continue
        current = columns.setdefault(column, {"column": column})
        if operator in {"gte", "ge"}:
            current["start"] = value
        if operator in {"lt", "lte", "le"}:
            current.update(end=value, end_exclusive=operator == "lt")
        if operator == "eq":
            current.update(start=value, end=value, end_exclusive=False)
    return [value for value in columns.values() if "start" in value and "end" in value]
