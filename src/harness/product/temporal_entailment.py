"""Bounded order proofs over executed SQL, without business interpretation.

An interval containing an event in a window overlaps that window. The proof
does not establish the completeness of a business population, the meaning of
its dates, its grain, or the correctness of an attribution.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date
import re

from sqlglot import exp
from sqlglot.optimizer.scope import Scope, traverse_scope


@dataclass(frozen=True)
class _Ref:
    role: tuple
    column: str
    casts: tuple = ()


def _identifier(value):
    return value.name if value.args.get('quoted') else value.name.casefold()


def _unwrap(node):
    while isinstance(node, exp.Paren):
        node = node.this
    return node


def _sources(scope):
    answer = {}
    for name, (node, producer) in scope.selected_sources.items():
        alias = node.args.get('alias')
        identifier = alias.this if isinstance(alias, exp.TableAlias) else node.args.get('this')
        key = _identifier(identifier) if isinstance(identifier, exp.Identifier) else name.casefold()
        if key in answer:
            return {}
        answer[key] = producer
    return answer


def _resolve(scope, path, node, depth=0):
    if depth >= 8:
        return None
    node = _unwrap(node)
    casts = []
    while isinstance(node, exp.Cast):
        target = node.args.get('to')
        kind = getattr(getattr(target, 'this', None), 'name', '')
        if kind not in {'DATE', 'TIMESTAMP'} or target.expressions:
            return None
        casts.append(kind)
        node = _unwrap(node.this)
    if not isinstance(node, exp.Column) or node.is_star or node.db or node.catalog:
        return None
    sources = _sources(scope)
    qualifier = node.args.get('table')
    alias = _identifier(qualifier) if isinstance(qualifier, exp.Identifier) else None
    if alias is None:
        if len(sources) != 1:
            return None
        alias = next(iter(sources))
    producer = sources.get(alias)
    if isinstance(producer, exp.Table):
        role = (path, id(scope), alias, tuple(_identifier(part) for part in producer.parts))
        return _Ref(role, _identifier(node.this), tuple(casts))
    if not isinstance(producer, Scope) or not isinstance(producer.expression, exp.Select):
        return None
    selected = []
    for item in producer.expression.expressions:
        ident = item.args.get('alias') if isinstance(item, exp.Alias) else item.args.get('this')
        if isinstance(ident, exp.Identifier) and _identifier(ident) == _identifier(node.this):
            selected.append(item.this if isinstance(item, exp.Alias) else item)
    child = path + ((id(scope), alias),)
    if len(selected) == 1:
        result = _resolve(producer, child, selected[0], depth + 1)
    elif not selected and len(_sources(producer)) == 1 and any(
        isinstance(item, exp.Star) or isinstance(item, exp.Column) and item.is_star
        for item in producer.expression.expressions
    ):
        column = node.copy()
        column.set('table', None)
        result = _resolve(producer, child, column, depth + 1)
    else:
        result = None
    return replace(result, casts=tuple(casts) + result.casts) if result else None


def _literal(node):
    node = _unwrap(node)
    if isinstance(node, exp.Cast):
        target = node.args.get('to')
        if getattr(getattr(target, 'this', None), 'name', '') != 'DATE' or target.expressions:
            return None
        node = _unwrap(node.this)
    if not isinstance(node, exp.Literal) or not node.is_string or not re.fullmatch(
        r'\d{4}-\d{2}-\d{2}', node.this
    ):
        return None
    try:
        return ('date', date.fromisoformat(node.this))
    except ValueError:
        return None


def _atoms(node):
    node = _unwrap(node)
    if isinstance(node, exp.And):
        return _atoms(node.left) + _atoms(node.right)
    if isinstance(node, exp.Or):
        left, right = _unwrap(node.left), _unwrap(node.right)
        for nullable, bound in ((left, right), (right, left)):
            if (isinstance(nullable, exp.Is) and isinstance(nullable.expression, exp.Null)
                    and isinstance(bound, (exp.LT, exp.LTE, exp.GT, exp.GTE))):
                return [(bound, nullable.this)]
        return []
    if isinstance(node, exp.Not):
        return []
    return [(node, None)]


def event_interval_periods(tree):
    """Infer only intervals of the DISTINCT counted role in required scopes.

    CTE uses retain distinct role paths. Optional joins, ambiguous projections,
    arbitrary disjunctions, date arithmetic and timezone conversions contribute
    no proof. NULL-open alternatives are used only as interval membership;
    they never manufacture a finite bound on an event.
    """
    scopes = list(traverse_scope(tree))
    if not scopes or not isinstance(scopes[-1].expression, exp.Select):
        return []
    root = scopes[-1]
    roles = set()
    for count in root.expression.find_all(exp.Count):
        if count.find_ancestor(exp.Select) is not root.expression:
            continue
        value = count.this
        if not isinstance(value, exp.Distinct) or not value.expressions:
            continue
        refs = [_resolve(root, (), item) for item in value.expressions]
        if all(refs) and len({ref.role for ref in refs}) == 1 and all(not ref.casts for ref in refs):
            roles.add(refs[0].role)
    if not roles:
        return []
    instances, queue = [], [(root, (), 0)]
    while queue:
        scope, path, depth = queue.pop()
        if depth >= 8 or len(instances) >= 64 or not isinstance(scope.expression, exp.Select):
            return []
        joins = scope.expression.args.get('joins') or []
        if any(join.args.get('side') or str(join.args.get('kind') or '').upper()
                not in {'', 'INNER'} or not (join.args.get('on') is not None or join.args.get('using'))
                for join in joins):
            return []
        instances.append((scope, path))
        for alias, producer in _sources(scope).items():
            if isinstance(producer, Scope):
                queue.append((producer, path + ((id(scope), alias),), depth + 1))
    edges, nullable, nodes = {}, set(), set()

    def add(left, right, strict):
        nodes.update((left, right))
        edges.setdefault(left, {})[right] = edges.get(left, {}).get(right, False) or strict

    for scope, path in instances:
        conditions = [join.args['on'] for join in scope.expression.args.get('joins') or []
            if join.args.get('on') is not None]
        if scope.expression.args.get('where') is not None:
            conditions.append(scope.expression.args['where'].this)
        for condition in conditions:
            for atom, null_node in _atoms(condition):
                if isinstance(atom, exp.Between):
                    current = _resolve(scope, path, atom.this)
                    lower, upper = _literal(atom.args.get('low')), _literal(atom.args.get('high'))
                    if current and lower and upper and null_node is None:
                        add(lower, current, False)
                        add(current, upper, False)
                    continue
                if not isinstance(atom, (exp.LT, exp.LTE, exp.GT, exp.GTE, exp.EQ)):
                    continue
                left = _resolve(scope, path, atom.left) or _literal(atom.left)
                right = _resolve(scope, path, atom.right) or _literal(atom.right)
                if left is None or right is None:
                    continue
                if isinstance(atom, (exp.GT, exp.GTE)):
                    left, right = right, left
                strict = isinstance(atom, (exp.LT, exp.GT))
                if null_node is not None:
                    null_ref = _resolve(scope, path, null_node)
                    if (isinstance(left, _Ref) and isinstance(right, _Ref)
                            and null_ref in (left, right)):
                        nullable.add((left, right, null_ref))
                    continue
                add(left, right, strict)
                if isinstance(atom, exp.EQ):
                    add(right, left, False)
    if len(nodes) > 256:
        return []
    dates = [node for node in nodes if isinstance(node, tuple) and node[0] == 'date']
    for left in dates:
        for right in dates:
            if left[1] < right[1]:
                add(left, right, True)
    cache = {}

    def reachable(start):
        if start not in cache:
            result, pending = {start: False}, [start]
            while pending:
                current = pending.pop()
                for target, strict in edges.get(current, {}).items():
                    stronger = result[current] or strict
                    if target not in result or stronger and not result[target]:
                        result[target] = stronger
                        pending.append(target)
            cache[start] = result
        return cache[start]

    if any(reachable(node).get(node) is True for node in nodes):
        return []
    answer = []
    refs = [node for node in nodes if isinstance(node, _Ref)]
    refs += [node for edge in nullable for node in edge[:2] if node not in refs]
    for event in refs:
        lowers = [node for node in dates if event in reachable(node)]
        uppers = [node for node in dates if node in reachable(event)]
        if not lowers or not uppers:
            continue
        lower, upper = max(lowers, key=lambda node: node[1]), min(uppers, key=lambda node: node[1])
        if (reachable(lower)[event] or lower[1] >= upper[1]):
            continue
        starts = [ref for ref in refs if ref.role in roles and (event in reachable(ref)
            or (ref, event, ref) in nullable)]
        ends = [ref for ref in refs if ref.role in roles and (ref in reachable(event)
            or (event, ref, ref) in nullable)]
        for start in starts:
            for end in ends:
                if start.role != end.role or start.column == end.column:
                    continue
                candidate = {'mode': 'overlap', 'start': lower[1].isoformat(),
                    'end': upper[1].isoformat(), 'end_exclusive': reachable(event)[upper],
                    'start_column': start.column, 'end_column': end.column,
                    'event_column': event.column, 'proof': 'interval_contains_bounded_event',
                    'open_start_allowed': (start, event, start) in nullable,
                    'open_end_allowed': (event, end, end) in nullable,
                    'scope': 'executed_counted_role_only', 'business_correctness_certified': False}
                if candidate not in answer:
                    answer.append(candidate)
                if len(answer) >= 64:
                    return answer
    return answer
