"""Lexical single-statement gate shared by SQL connectors and legacy tools.

This is not an SQL parser or a substitute for database read-only privileges.
It distinguishes code from SQL literals, quoted identifiers and comments so
ordinary data cannot be mistaken for a second statement or a write keyword.
"""
from __future__ import annotations

from dataclasses import dataclass
import re


@dataclass(frozen=True)
class Token:
    kind: str
    value: str
    start: int
    end: int


_WRITES = frozenset(('INSERT UPDATE DELETE MERGE DROP ALTER TRUNCATE CREATE GRANT REVOKE COPY '
                    'VACUUM REINDEX CLUSTER REFRESH EXECUTE CALL INTO').split())
_SIDE_EFFECT_FUNCTIONS = frozenset(('LO_EXPORT LO_IMPORT LOWRITE LOREAD LO_UNLINK LO_CREAT LO_CREATE '
    'LO_FROM_BYTEA LO_PUT DBLINK DBLINK_EXEC DBLINK_CONNECT DBLINK_CONNECT_U '
    'PG_READ_FILE PG_READ_BINARY_FILE PG_LS_DIR PG_STAT_FILE PG_TERMINATE_BACKEND '
    'PG_CANCEL_BACKEND SET_CONFIG PG_RELOAD_CONF PG_ROTATE_LOGFILE PG_SWITCH_WAL '
    'PG_LOGICAL_EMIT_MESSAGE PG_ADVISORY_LOCK PG_ADVISORY_XACT_LOCK PG_TRY_ADVISORY_LOCK '
    'PG_ADVISORY_UNLOCK PG_ADVISORY_UNLOCK_ALL LOAD_EXTENSION WRITEFILE').split())
_DOLLAR_QUOTE = re.compile(r'\$(?:[A-Za-z_][A-Za-z0-9_]*)?\$')


def _tokens(sql: str, dialect: str):
    index, length = 0, len(sql)
    while index < length:
        char = sql[index]
        if char.isspace():
            index += 1
            continue
        if sql.startswith('--', index):
            newline = sql.find('\n', index + 2)
            index = length if newline < 0 else newline + 1
            continue
        if sql.startswith('/*', index):
            depth, index = 1, index + 2
            while index < length and depth:
                if sql.startswith('/*', index):
                    depth += 1
                    index += 2
                elif sql.startswith('*/', index):
                    depth -= 1
                    index += 2
                else:
                    index += 1
            if depth:
                raise ValueError('Unterminated SQL block comment')
            continue
        if dialect == 'postgres' and char == '$' and (match := _DOLLAR_QUOTE.match(sql, index)):
            delimiter = match.group()
            end = sql.find(delimiter, match.end())
            if end < 0:
                raise ValueError('Unterminated SQL dollar-quoted literal')
            yield Token('literal', '', index, end + len(delimiter))
            index = end + len(delimiter)
            continue
        if dialect == 'sqlite' and char == '[':
            end = sql.find(']', index + 1)
            if end < 0:
                raise ValueError('Unterminated SQL quoted identifier')
            yield Token('identifier', sql[index + 1:end], index, end + 1)
            index = end + 1
            continue
        if char in "'\"" or (dialect == 'sqlite' and char == '`'):
            start, quote = index, char
            # PostgreSQL E'...' permits backslash escapes. Ordinary string
            # literals follow standard_conforming_strings=on (set by drivers).
            escapes = dialect == 'postgres' and quote == "'" and index > 0 and sql[index - 1] in 'eE' and (
                index < 2 or not (sql[index - 2].isalnum() or sql[index - 2] in '_$'))
            index += 1
            content = []
            while index < length:
                if escapes and sql[index] == '\\':
                    index += 2
                    continue
                if sql[index] == quote:
                    if index + 1 < length and sql[index + 1] == quote:
                        content.append(quote)
                        index += 2
                        continue
                    index += 1
                    break
                content.append(sql[index])
                index += 1
            else:
                raise ValueError('Unterminated SQL quoted value')
            yield Token('literal' if quote == "'" else 'identifier', ''.join(content), start, index)
            continue
        if char.isalpha() or char == '_':
            start = index
            index += 1
            while index < length and (sql[index].isalnum() or sql[index] in '_$'):
                index += 1
            yield Token('word', sql[start:index], start, index)
            continue
        yield Token('symbol', char, index, index + 1)
        index += 1


def validate_readonly_sql(sql: str, *, max_length: int = 10000, dialect: str = 'postgres') -> str:
    if dialect not in ('postgres', 'sqlite'):
        raise ValueError('Unsupported SQL dialect')
    if not isinstance(sql, str) or not sql.strip():
        raise ValueError('SQL must be a nonempty string')
    if len(sql) > max_length:
        raise ValueError(f'SQL exceeds the {max_length} character limit')
    if '\x00' in sql:
        raise ValueError('SQL cannot contain NUL')
    tokens = list(_tokens(sql, dialect))
    if not tokens or tokens[0].kind != 'word' or tokens[0].value.upper() not in ('SELECT', 'WITH'):
        raise ValueError('Only SELECT/WITH queries are accepted')
    separators = [i for i, token in enumerate(tokens) if token.kind == 'symbol' and token.value == ';']
    if separators:
        if separators != [len(tokens) - 1]:
            raise ValueError('Only one SQL statement is accepted')
        tokens.pop()
    for index, token in enumerate(tokens):
        value = token.value.upper()
        if token.kind == 'word' and value in _WRITES:
            raise ValueError(f'Write or transaction keyword is not allowed: {value}')
        if token.kind in ('word', 'identifier') and index + 1 < len(tokens) and tokens[index + 1].value == '(':
            if value in _SIDE_EFFECT_FUNCTIONS or value.startswith(('DBLINK_', 'PG_ADVISORY_', 'PG_TRY_ADVISORY_')):
                raise ValueError('Function with external or session effects is not allowed')
        # Unicode-escaped identifiers can hide a prohibited function name. They
        # are deliberately unsupported until a dialect parser resolves them.
        if token.kind == 'word' and value == 'U' and index + 2 < len(tokens) and tokens[index + 1].value == '&' and tokens[index + 2].kind == 'identifier':
            raise ValueError('Unicode-escaped SQL identifiers are not supported')
    return sql[tokens[0].start:tokens[-1].end].strip()
