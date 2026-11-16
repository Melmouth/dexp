"""AST compilation of the retained state SQL into PostgreSQL.

Only the old state repositories use this compatibility dialect. Customer SQL
does not pass here. SQLAlchemy Core statements bypass it entirely. SQLGlot owns
lexing/parsing, so a quoted value can never be mistaken for SQL syntax.
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import copy
from functools import lru_cache

from sqlglot import ErrorLevel, exp, parse_one
from sqlglot.dialects import Dialect
from sqlglot.dialects.postgres import Postgres
from sqlglot.tokens import TokenType


_COMPILATION_CACHE_ENTRIES = 256
_COMPILATION_CACHE_BYTES = 32 * 1024


def _cacheable(statement):
    if not isinstance(statement,str) or len(statement)>_COMPILATION_CACHE_BYTES:
        return False
    try:
        return len(statement.encode('utf-8'))<=_COMPILATION_CACHE_BYTES
    except UnicodeEncodeError:
        return False


@lru_cache(maxsize=_COMPILATION_CACHE_ENTRIES)
def _token_template(dialect, statement):
    # Templates contain syntax only. Bindings, database metadata, identities
    # and permission decisions never enter either compilation cache.
    return tuple(Dialect.get_or_raise(dialect).tokenize(statement))


def _tokens(dialect, statement):
    if not _cacheable(statement):
        return Dialect.get_or_raise(dialect).tokenize(statement)
    result = []
    for token in _token_template(dialect,statement):
        clone = copy(token)
        clone.comments = list(token.comments) if token.comments is not None else None
        result.append(clone)
    return tuple(result)


@lru_cache(maxsize=_COMPILATION_CACHE_ENTRIES)
def _ast_template(statement, read, error_level):
    return parse_one(statement,read=read,error_level=error_level)


def _parse_one(statement, *, read, error_level=None):
    if not _cacheable(statement):
        return parse_one(statement,read=read,error_level=error_level)
    # All rewrites, including generated identities and conflict targets, own
    # their tree. No caller can mutate a cached template or another compilation.
    return _ast_template(statement,read,error_level).copy()


def _json_extract(generator, expression):
    path = expression.args['expression']
    rendered_path = path.sql(dialect='sqlite')
    value = generator.func('json_extract', expression.this, rendered_path)
    if rendered_path in ("'$.is_scd2'", "'$.healthy'", "'$.ordinal_position'"):
        return 'CAST(' + value + ' AS BIGINT)'
    if rendered_path == "'$.confidence'":
        return 'CAST(' + value + ' AS DOUBLE PRECISION)'
    return value


def _strftime(generator, expression):
    moment = expression.this
    source = moment.this if isinstance(moment, exp.TsOrDsToTimestamp) else moment
    pattern = expression.args.get('format')
    if isinstance(source, exp.Literal) and source.this == 'now' and isinstance(pattern, exp.Literal):
        formats = {'%Y-%m-%dT%H:%M:%S': 'YYYY-MM-DD"T"HH24:MI:SS',
                   '%Y-%m-%dT%H:%M:%fZ': 'YYYY-MM-DD"T"HH24:MI:SS.MS"Z"'}
        if pattern.this in formats:
            return generator.func('to_char', "clock_timestamp() AT TIME ZONE 'UTC'",
                                  exp.Literal.string(formats[pattern.this]))
    return Postgres.Generator.TRANSFORMS[exp.TimeToStr](generator, expression)


def _json_object(generator, expression):
    arguments = []
    for item in expression.expressions:
        arguments.extend((item.this, item.expression))
    return generator.func('jsonb_build_object', *arguments)


class StatePostgres(Postgres):
    class Generator(Postgres.Generator):
        TRANSFORMS = {**Postgres.Generator.TRANSFORMS,
            exp.JSONExtractScalar: _json_extract,
            exp.JSONExtract: _json_extract,
            exp.Chr: lambda g, e: g.func('harness_char', *e.expressions),
            exp.TimeToStr: _strftime,
            exp.JSONObject: _json_object,
        }
        TYPE_MAPPING = {**Postgres.Generator.TYPE_MAPPING,
                        exp.DataType.Type.INT: 'BIGINT',
                        exp.DataType.Type.DOUBLE: 'DOUBLE PRECISION'}

        def placeholder_sql(self, expression):
            return ':' + expression.this


def _parameterize(statement, parameters):
    """Name qmark nodes before parsing, preserving source order in subqueries."""
    if parameters is None:
        parameters = ()
    tokens = _tokens('sqlite',statement)
    if isinstance(parameters, Mapping):
        if any(not isinstance(key, str) or not key.isidentifier() for key in parameters):
            raise ValueError('Invalid state bind parameter name')
        if any(token.token_type == TokenType.PLACEHOLDER for token in tokens):
            raise ValueError('Qmark state parameters require a sequence')
        return statement, dict(parameters)
    if not isinstance(parameters, (tuple, list)):
        raise ValueError('State parameters must be a sequence or named mapping')
    positions = [token for token in tokens if token.token_type == TokenType.PLACEHOLDER]
    if len(positions) != len(parameters):
        raise ValueError('State SQL bind parameter count differs')
    values = {'__state_p' + str(index): value for index, value in enumerate(parameters)}
    parts = []
    offset = 0
    for index, token in enumerate(positions):
        if token.text != '?':
            raise ValueError('Unsupported state parameter syntax')
        parts.extend((statement[offset:token.start], ':__state_p' + str(index)))
        offset = token.end + 1
    parts.append(statement[offset:])
    return ''.join(parts), values


def _driver_sql(statement, values):
    """Compile named bind tokens to the driver without touching quoted data.

    Percent characters need escaping when DBAPI parameters are supplied, even
    inside literals/comments. Only tokenizer-proven binds are interpolations.
    """
    if not values:
        return statement, ()
    tokens = _tokens('postgres',statement)
    spans = []
    for first, second in zip(tokens, tokens[1:]):
        if (first.token_type == TokenType.COLON and second.token_type == TokenType.VAR
                and first.end + 1 == second.start and second.text in values):
            spans.append((first.start, second.end + 1, second.text))
    parts = []
    offset = 0
    for start, stop, name in spans:
        parts.extend((statement[offset:start].replace('%', '%%'), '%(' + name + ')s'))
        offset = stop
    parts.append(statement[offset:].replace('%', '%%'))
    return ''.join(parts), values


def _table_name(expression):
    table = expression.this
    return table.this.name if isinstance(table, exp.Schema) else table.name


def _table_aliases(expression):
    return {table.name: table.alias_or_name for table in expression.find_all(exp.Table)
            if isinstance(table.this, exp.Identifier)}


def _fts_vector(alias):
    return exp.Anonymous(this='to_tsvector', expressions=[exp.Literal.string('simple'),
        exp.Anonymous(this='harness_fts_normalize', expressions=[
            exp.Anonymous(this='harness_fts_text', expressions=[
                exp.Anonymous(this='to_jsonb', expressions=[exp.column(alias)])])])])


def compile_statement(statement, parameters=(), *, columns=None):
    """Return driver SQL, binds and SQLite lastrowid compatibility metadata."""
    try:
        normalized, values = _parameterize(statement, parameters)
        tokens = _tokens('postgres',normalized)
        words = tuple(token.text.upper() for token in tokens)
        control = (words[:1] == ('SAVEPOINT',) and len(tokens) == 2
            or words[:1] == ('RELEASE',) and len(tokens) == 2
            or words[:2] == ('RELEASE','SAVEPOINT') and len(tokens) == 3
            or words[:2] == ('ROLLBACK','TO') and len(tokens) == 3
            or words[:3] == ('ROLLBACK','TO','SAVEPOINT') and len(tokens) == 4)
        if control:
            if values or tokens[-1].token_type not in (TokenType.VAR,TokenType.IDENTIFIER):
                raise ValueError('Invalid state savepoint declaration')
            return statement, (), False
        native_temporary = (len(tokens) > 2 and tokens[0].text.upper() == 'CREATE'
            and tokens[1].text.upper() in ('TEMP', 'TEMPORARY')
            and any(token.token_type == TokenType.LIKE for token in tokens))
        if native_temporary:
            # SQLGlot does not parse PostgreSQL CREATE TABLE LIKE INCLUDING
            # ALL. Admit exactly the native temporary-copy primitive used by
            # observation overlays; never rewrite or accept arbitrary commands.
            expected = ('CREATE','TEMP','TABLE',None,'(','LIKE',None,'.',None)
            valid = len(tokens) >= 15 and not values
            for index, wanted in enumerate(expected):
                if not valid:
                    break
                token = tokens[index]
                if wanted is None:
                    valid = token.token_type in (TokenType.VAR, TokenType.IDENTIFIER)
                elif wanted == 'TEMP':
                    valid = token.text.upper() in ('TEMP','TEMPORARY')
                else:
                    valid = token.text.upper() == wanted
            tail = tokens[len(expected):]
            suffix = (')','ON','COMMIT','DROP')
            if valid:
                valid = tuple(token.text.upper() for token in tail[-4:]) == suffix
            properties = tail[:-4]
            if valid:
                valid = bool(properties) and len(properties) % 2 == 0
            if valid:
                valid = all(properties[index].text.upper() == 'INCLUDING' and
                    properties[index+1].text.upper() in {'ALL','DEFAULTS','GENERATED','IDENTITY','INDEXES'}
                    for index in range(0,len(properties),2))
            if not valid:
                raise ValueError('Unsupported temporary state overlay declaration')
            return statement, (), False
        tree = _parse_one(normalized, read='postgres' if native_temporary else 'sqlite',
                         error_level=ErrorLevel.RAISE)
    except Exception:
        raise ValueError('Unsupported retained state SQL; an explicit dialect contract is required') from None
    if isinstance(tree, exp.Command):
        raise ValueError('Unsupported retained state SQL command')
    hidden = False
    # SQLite INTEGER PRIMARY KEY allocates values, even without AUTOINCREMENT.
    if isinstance(tree, exp.Create) and tree.args.get('kind') == 'TABLE' and isinstance(tree.this, exp.Schema):
        declarations = tree.this.expressions
        for column in declarations:
            if not isinstance(column, exp.ColumnDef):
                continue
            constraints = column.args.get('constraints', [])
            kinds = {type(constraint.kind) for constraint in constraints}
            if (column.kind.this == exp.DataType.Type.INT and exp.PrimaryKeyColumnConstraint in kinds
                    and exp.AutoIncrementColumnConstraint not in kinds):
                constraints.append(exp.ColumnConstraint(kind=exp.AutoIncrementColumnConstraint()))
                column.set('constraints', constraints)
            for constraint in constraints:
                if isinstance(constraint.kind, exp.ComputedColumnConstraint):
                    constraint.kind.set('persisted', True)
        if not any(isinstance(column, exp.ColumnDef) and column.name == 'rowid' for column in declarations):
            identity = _parse_one('CREATE TABLE _ (rowid BIGINT GENERATED BY DEFAULT AS IDENTITY UNIQUE)',
                                 read='postgres').this.expressions[0]
            tree.this.append('expressions', identity)
    aliases = _table_aliases(tree)
    matches = list(tree.find_all(exp.Match))
    query = matches[0].expression.copy() if matches else None

    def transform(node):
        if isinstance(node, exp.Anonymous) and node.name.lower() in ('json_valid', 'json_array'):
            node.set('this', {'json_valid': 'harness_json_valid', 'json_array': 'jsonb_build_array'}[node.name.lower()])
        if isinstance(node, exp.Collate) and node.expression.name.upper() == 'NOCASE':
            return node.this
        if isinstance(node, exp.Where) and isinstance(node.this, exp.Literal) and not node.this.is_string and node.this.this == '1':
            node.set('this', exp.true())
        if isinstance(node, exp.Match):
            alias = aliases.get(node.this.name, node.this.name)
            return exp.Anonymous(this='harness_fts_match', expressions=[
                exp.Anonymous(this='to_jsonb', expressions=[exp.column(alias)]), node.expression.copy()])
        if isinstance(node, exp.Anonymous) and node.name.lower() == 'bm25':
            if query is None or not node.expressions:
                raise ValueError('Full text rank requires its explicit MATCH query')
            name = node.expressions[0].name
            return exp.Neg(this=exp.Anonymous(this='ts_rank_cd', expressions=[
                _fts_vector(aliases.get(name, name)),
                exp.Anonymous(this='harness_fts_query', expressions=[query.copy()])]))
        if isinstance(node, exp.Join) and node.args.get('on') is None and node.args.get('using') is None:
            function = node.this.this if isinstance(node.this, exp.Table) else None
            if isinstance(function, exp.Anonymous) and function.name.lower() in ('json_each', 'json_tree'):
                node.set('kind', 'CROSS')
        return node

    tree = tree.transform(transform)
    if isinstance(tree, exp.Insert):
        alternative = tree.args.get('alternative')
        table = _table_name(tree)
        declared = columns(table) if columns is not None else []
        if alternative:
            tree.set('alternative', None)
            if alternative == 'IGNORE':
                conflict = _parse_one('INSERT INTO _ DEFAULT VALUES ON CONFLICT DO NOTHING',
                                     read='postgres').args['conflict']
            elif alternative == 'REPLACE':
                keys = [column[0] for column in declared if column[6]]
                if not keys:
                    raise ValueError('Replacement requires a declared primary key')
                changes = [column[0] for column in declared if column[0] not in keys and not column[4]]
                target = ','.join(exp.to_identifier(key, quoted=True).sql(dialect='postgres') for key in keys)
                action = ('UPDATE SET ' + ','.join(
                    exp.to_identifier(key, quoted=True).sql(dialect='postgres') + '=EXCLUDED.' +
                    exp.to_identifier(key, quoted=True).sql(dialect='postgres') for key in changes)
                    if changes else 'NOTHING')
                conflict = _parse_one('INSERT INTO _ DEFAULT VALUES ON CONFLICT (' + target + ') DO ' + action,
                                     read='postgres').args['conflict']
            else:
                raise ValueError('Unsupported state insertion conflict mode')
            tree.set('conflict', conflict)
        if not tree.args.get('returning'):
            serial = [column[0] for column in declared if column[5] or column[0] == 'rowid']
            if serial:
                tree.set('returning', exp.Returning(expressions=[exp.column(serial[0], quoted=True)]))
                hidden = True
        conflict = tree.args.get('conflict')
        if conflict is not None:
            # Conflict targets are index inference keys, not an ORDER BY.
            # SQLite's implicit NULLS FIRST must not enter PostgreSQL's target
            # grammar, which rejects ordering clauses at that position.
            keys = conflict.args.get('conflict_keys')
            if keys:
                conflict.set('conflict_keys', [key.this if isinstance(key, exp.Ordered) else key for key in keys])
    try:
        rendered = StatePostgres().generate(tree, unsupported_level=ErrorLevel.RAISE)
    except Exception:
        raise ValueError('State SQL has no reviewed PostgreSQL representation') from None
    sql, binds = _driver_sql(rendered, values)
    return sql, binds, hidden
