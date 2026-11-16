"""Native insertion into the private dispatch queue, without returned context.

Submission is an actor operation. Reading/checkpointing the queue is reserved
for the coordinator and must never be granted to make INSERT..RETURNING work.
"""
from functools import lru_cache

from sqlalchemy import Column, Float, MetaData, Table, Text, insert


@lru_cache(maxsize=128)
def _dispatch(schema):
    return Table('task_dispatch',MetaData(schema=schema),
        Column('task_id',Text,primary_key=True),Column('session_id',Text,nullable=False),
        Column('context',Text,nullable=False),Column('status',Text,nullable=False),
        Column('host_id',Text),Column('account_scope',Text),
        Column('created_at',Float,nullable=False),Column('updated_at',Float,nullable=False))


def enqueue(connection,task_id,session_id,context,host_id,account_scope,timestamp):
    values={'task_id':task_id,'session_id':session_id,'context':context,'status':'queued',
            'host_id':host_id,'account_scope':account_scope,
            'created_at':timestamp,'updated_at':timestamp}
    core=getattr(connection,'core',None)
    if core is not None:
        schema=connection.target.schema if core.dialect.name=='postgresql' else None
        connection.execute(insert(_dispatch(schema)).inline().values(**values))
        return
    connection.execute('''INSERT INTO task_dispatch(task_id,session_id,context,status,host_id,account_scope,created_at,updated_at)
        VALUES(?,?,?,'queued',?,?,?,?)''',
        (task_id,session_id,context,host_id,account_scope,timestamp,timestamp))
