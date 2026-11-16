"""Private storage transport for trusted compatibility workers.

Only the backend owns database credentials. The short lived worker receives an
authenticated local socket and a fixed allowlist of logical state paths. This
endpoint is never a model tool or a public server route.
"""
from contextlib import contextmanager, nullcontext
import hmac
import os
from pathlib import Path
import secrets
import socket
import socketserver
import sqlite3
import tempfile
import threading
from uuid import uuid4

from .connection import PGConnection, migration_context, _MIGRATING, Row
from .settings import target_for
from harness.compat.query_broker import send, receive


@contextmanager
def serve_storage(paths, *, timeout=180):
    allowed={str(Path(path).resolve()) for path in paths}
    token=secrets.token_urlsafe(32)
    connections={}
    lock=threading.RLock()
    migrating=_MIGRATING.get()
    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            self.request.settimeout(timeout)
            try:
                request=receive(self.request,16_000_000)
                if not isinstance(request,dict) or not hmac.compare_digest(str(request.get('token','')),token):
                    raise ValueError('storage protocol')
                with lock, (migration_context() if migrating else nullcontext()):
                    operation=request['operation']
                    if operation=='connect':
                        path=str(Path(request['path']).resolve())
                        if path not in allowed or target_for(path) is None:
                            raise ValueError('storage scope')
                        identifier=uuid4().hex
                        connections[identifier]=PGConnection(target_for(path))
                        result={'connection':identifier}
                    else:
                        db=connections[request['connection']]
                        if operation=='execute':
                            cursor=db.execute(request['sql'],request.get('parameters',()))
                            description=[column[0] for column in cursor.description] if cursor.description else []
                            result={'columns':description,'rows':cursor.fetchall() if description else [],
                                    'lastrowid':cursor.lastrowid,'rowcount':cursor.rowcount,
                                    'in_transaction':db.in_transaction}
                            cursor.close()
                        elif operation=='commit':db.commit();result={}
                        elif operation=='rollback':db.rollback();result={}
                        elif operation=='close':db.close();connections.pop(request['connection']);result={}
                        elif operation=='begin':
                            if not db.in_transaction:db.execute('BEGIN')
                            result={}
                        else:raise ValueError('storage operation')
                send(self.request,{'ok':True,'result':result},16_000_000)
            except Exception as error:
                try:send(self.request,{'ok':False,'integrity':isinstance(error,sqlite3.IntegrityError),
                                      'code':getattr(error,'sqlstate',None)})
                except OSError:pass
    class Server(socketserver.ThreadingMixIn,socketserver.UnixStreamServer):
        daemon_threads=True
        def handle_error(self,*_):pass
    with tempfile.TemporaryDirectory(prefix='harness-state-') as directory:
        os.chmod(directory,0o700)
        address=directory+'/state.sock'
        with Server(address,Handler) as server:
            os.chmod(address,0o600)
            thread=threading.Thread(target=server.serve_forever,kwargs={'poll_interval':0.05},daemon=True)
            thread.start()
            try:yield {'address':address,'token':token,'timeout':timeout,'paths':sorted(allowed)}
            finally:
                server.shutdown();thread.join(timeout=1)
                for db in connections.values():db.close()


class RemoteConnection:
    is_postgres=True
    dialect='postgres'
    def __init__(self,endpoint,path):
        self.endpoint=endpoint
        self.row_factory=None
        self.in_transaction=False
        self.total_changes=0
        self.identifier=None
        self.identifier=self._request('connect',path=str(Path(path).resolve()))['connection']

    def _request(self,operation,**arguments):
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as channel:
            channel.settimeout(self.endpoint['timeout']);channel.connect(self.endpoint['address'])
            send(channel,{'token':self.endpoint['token'],'operation':operation,'connection':self.identifier,**arguments},16_000_000)
            answer=receive(channel,16_000_000)
        if not answer.get('ok'):
            error=(sqlite3.IntegrityError if answer.get('integrity') else sqlite3.OperationalError)('State operation failed')
            error.sqlstate=answer.get('code')
            raise error
        return answer['result']

    def execute(self,statement,parameters=()):return self.cursor().execute(statement,parameters)
    def cursor(self):return RemoteCursor(self)
    def executemany(self,statement,rows):
        cursor=self.cursor()
        for row in rows:cursor.execute(statement,row)
        return cursor
    def executescript(self,script):
        from .connection import split_script
        for statement in split_script(script):self.execute(statement)
    def commit(self):self._request('commit');self.in_transaction=False
    def rollback(self):self._request('rollback');self.in_transaction=False
    def close(self):
        if self.identifier:self._request('close');self.identifier=None
    def __enter__(self):self._request('begin');self.in_transaction=True;return self
    def __exit__(self,kind,*_):self.rollback() if kind else self.commit()


class RemoteCursor:
    def __init__(self,connection):
        self.connection=connection;self.row_factory=connection.row_factory
        self.rows=[];self.description=None;self.lastrowid=None;self.rowcount=0
    def execute(self,statement,parameters=()):
        result=self.connection._request('execute',sql=statement,parameters=parameters)
        self.connection.in_transaction=result['in_transaction']
        self.lastrowid,self.rowcount=result['lastrowid'],result['rowcount']
        self.description=[(name,None,None,None,None,None,None) for name in result['columns']]
        self.rows=[Row(zip(result['columns'],row)) if self.row_factory is not None else tuple(row) for row in result['rows']]
        return self
    def fetchone(self):return self.rows.pop(0) if self.rows else None
    def fetchall(self):result,self.rows=self.rows,[];return result
    def fetchmany(self,size=1):result,self.rows=self.rows[:size],self.rows[size:];return result
    def close(self):pass
    def __iter__(self):return iter(self.fetchall())
