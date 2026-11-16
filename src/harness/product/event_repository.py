"""Native Core writes for the immutable product journal.

PostgreSQL allocates a sequence before INSERT and does not request a returned
row. In particular, leaving a shared conversation must notify its remaining
participants without granting its former reader access to the journal again.
"""
from functools import lru_cache

from sqlalchemy import BigInteger, Column, Float, MetaData, Table, Text, func, insert, select


@lru_cache(maxsize=128)
def _events(schema):
    return Table('events', MetaData(schema=schema),
                 Column('sequence', BigInteger, primary_key=True),
                 Column('session_id', Text, nullable=False), Column('task_id', Text),
                 Column('type', Text, nullable=False), Column('payload', Text, nullable=False),
                 Column('created_at', Float, nullable=False))


def append_event(connection, session_id, task_id, event_type, payload, created_at):
    values = {'session_id': session_id, 'task_id': task_id, 'type': event_type,
              'payload': payload, 'created_at': created_at}
    core = getattr(connection, 'core', None)
    if core is not None:
        postgres = core.dialect.name == 'postgresql'
        table = _events(connection.target.schema if postgres else None)
        if postgres:
            identity = connection.target.schema + '.events'
            sequence = connection.execute(select(func.nextval(func.pg_get_serial_sequence(identity, 'sequence')))).fetchone()[0]
            connection.execute(insert(table).inline().values(sequence=sequence, **values))
            return sequence
        # The reviewed SQLite schema owns INTEGER PRIMARY KEY allocation.
        return connection.execute(insert(table).inline().values(**values)).lastrowid
    # A retained caller outside a registered state tree still uses SQLite's
    # native API; it is never the shared PostgreSQL authority.
    return connection.execute('INSERT INTO events(session_id,task_id,type,payload,created_at) VALUES(?,?,?,?,?)',
                              (session_id, task_id, event_type, payload, created_at)).lastrowid
