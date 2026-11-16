"""Authenticated source APIs and a separate operator control plane."""
from contextlib import asynccontextmanager
import asyncio
import hmac
import json
from uuid import uuid4

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from . import pipeline, metadata
from .private.control import Control
from .private.world import SOURCES
from .settings import Settings, canonical, fingerprint


def create_app(settings=None,*,initialize=False):
    settings=settings or Settings.from_env()
    control=Control(settings)
    running=set()
    metadata_state={"status":"not_published"}

    async def execute_operation(identity,target):
        try:
            result=await asyncio.to_thread(pipeline.run,settings,target)
            status="completed"
        except Exception as exc:
            result={"error_code":type(exc).__name__};status="failed"
        with control.connect() as db:
            db.execute("UPDATE operations SET status=?,result=? WHERE idempotency_key=?",(status,canonical(result),identity))

    def schedule_operation(identity,target):
        task=asyncio.create_task(execute_operation(identity,target))
        running.add(task);task.add_done_callback(running.discard)

    @asynccontextmanager
    async def lifespan(app):
        if initialize:
            await asyncio.to_thread(pipeline.bootstrap,settings)
            with control.connect() as db:
                pending=db.execute("SELECT idempotency_key,request FROM operations WHERE status='queued'").fetchall()
                for operation in pending:
                    target=json.loads(operation["request"]).get("target_cycle")
                    if type(target) is int and 1<=target<=20:schedule_operation(operation["idempotency_key"],target)
                    else:
                        db.execute("UPDATE operations SET status='failed',result=? WHERE idempotency_key=?",
                            (canonical({"error_code":"InterruptedLegacyRequestRequiresExplicitRetry"}),operation["idempotency_key"]))
        async def refresh_loop():
            while True:
                if (settings.exports/"metadata.bundle.json").is_file():
                    try:
                        await asyncio.to_thread(metadata.refresh,settings)
                        metadata_state.update(status="verified",error_code=None)
                    except Exception as exc:
                        # No renewal on mismatch or failed observation; the old receipt expires.
                        metadata_state.update(status="unavailable",error_code=type(exc).__name__)
                await asyncio.sleep(300)
        refresher=asyncio.create_task(refresh_loop())
        try:yield
        finally:
            refresher.cancel();await asyncio.gather(refresher,return_exceptions=True)
            if running:await asyncio.gather(*running,return_exceptions=True)

    app=FastAPI(title="Procurement source services",docs_url=None,redoc_url=None,openapi_url=None,lifespan=lifespan)

    def authenticate(value,secret):
        if not value or not hmac.compare_digest(value,"Bearer "+secret):
            raise HTTPException(401,"Authentication required")

    @app.get("/health")
    def health():
        return {"status":"ready"}

    @app.get("/sources/{source}/records")
    def source_records(source:str,cursor:int=Query(0,ge=0),limit:int=Query(100,ge=1,le=200),authorization:str|None=Header(None)):
        authenticate(authorization,settings.source_token)
        if source not in SOURCES:raise HTTPException(404,"Unknown source")
        cycle,attempt=control.request_attempt(source)
        if cycle==8 and source=="erp_b" and attempt==1:
            raise HTTPException(503,"The upstream source is temporarily unavailable")
        return control.page(source,cursor,limit)

    @app.get("/operator/status")
    def operator_status(authorization:str|None=Header(None)):
        authenticate(authorization,settings.operator_token)
        return dict(pipeline.status(settings),metadata_delivery=metadata_state)

    @app.get("/operator/metadata/head")
    @app.post("/operator/metadata/refresh")
    def metadata_refresh(authorization:str|None=Header(None)):
        authenticate(authorization,settings.operator_token)
        try:result=metadata.refresh(settings)
        except (ValueError,RuntimeError,FileNotFoundError):
            raise HTTPException(409,"Current metadata and SQL publication could not be verified") from None
        metadata_state.update(status="verified",error_code=None)
        return result

    @app.post("/operator/advance")
    async def operator_advance(request:Request,authorization:str|None=Header(None),idempotency_key:str|None=Header(None)):
        authenticate(authorization,settings.operator_token)
        body=await request.json()
        if not isinstance(body,dict) or set(body)-{"cycles","count"}:
            raise HTTPException(422,"Expected a bounded cycle count")
        count=body.get("cycles",body.get("count",1))
        if not idempotency_key or len(idempotency_key)>200:raise HTTPException(422,"An idempotency key is required")
        if type(count) is not int or not 1<=count<=20:
            raise HTTPException(422,"Expected a cycle count between 1 and 20")
        with control.connect() as db:
            previous=db.execute("SELECT * FROM operations WHERE idempotency_key=?",(idempotency_key,)).fetchone()
            if previous:
                if json.loads(previous["request"]).get("count")!=count:raise HTTPException(409,"The key belongs to another operation")
                return JSONResponse({"operation_id":idempotency_key,"status":previous["status"],
                    "result":json.loads(previous["result"]) if previous["result"] else None},status_code=200)
            current=control.progress()
            if current["status"]=="running" or db.execute("SELECT 1 FROM operations WHERE status='queued'").fetchone():
                raise HTTPException(409,"Another execution is running")
            if type(count) is not int or not 1<=count<=20-current["cycle"]:
                raise HTTPException(409,"The fixed environment stops at cycle 20")
            target=current["cycle"]+count
            encoded=canonical({"count":count,"target_cycle":target})
            db.execute("INSERT INTO operations VALUES(?,?,'queued',NULL)",(idempotency_key,encoded))

        schedule_operation(idempotency_key,target)
        return JSONResponse({"operation_id":idempotency_key,"status":"queued"},status_code=202)

    @app.get("/operator/operations/{identity}")
    def operator_operation(identity:str,authorization:str|None=Header(None)):
        authenticate(authorization,settings.operator_token)
        with control.connect() as db:
            row=db.execute("SELECT status,result FROM operations WHERE idempotency_key=?",(identity,)).fetchone()
        if not row:raise HTTPException(404,"Unknown operation")
        return {"status":row["status"],"result":json.loads(row["result"]) if row["result"] else None}

    return app
