"""Real HTTP ingestion, independent databases, dbt and coherent Gold publication."""
from contextlib import contextmanager
from dataclasses import replace
import fcntl
import hashlib
import json
import os
from pathlib import Path
import time

import requests
from psycopg2 import sql

from . import database, metadata, transform
from .private.control import Control
from .private import delivery
from .private.world import SOURCES, ensure_schedule
from .settings import CYCLES, fingerprint, canonical
from . import telemetry


@contextmanager
def operation_lock(settings):
    settings.state.mkdir(parents=True,exist_ok=True,mode=0o700)
    with (settings.state/"operation.lock").open("a+") as stream:
        try:fcntl.flock(stream,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError as exc:raise RuntimeError("Another operator execution is running") from exc
        try:yield
        finally:fcntl.flock(stream,fcntl.LOCK_UN)


def bootstrap(settings,*,_locked=False):
    control=Control(settings)
    database.bootstrap(settings)
    ensure_schedule(settings,control,0)
    def resume_delivery():
        recover(settings)
        with control.connect() as db:
            db.execute("UPDATE progress SET status='failed',serving_cycle=cycle,error_code='InterruptedBeforePublication' WHERE singleton=1 AND status='running'")
    if _locked:resume_delivery()
    else:
        try:
            with operation_lock(settings):resume_delivery()
        except RuntimeError as exc:
            if not isinstance(exc.__cause__,BlockingIOError):raise
            # A separate live operator still owns this execution; the source API can restart.
    return status(settings)


def status(settings):
    control=Control(settings);progress=control.progress()
    return {"status":progress["status"],"cycle":progress["cycle"],"maximum_cycles":CYCLES,
        "locked":progress["cycle"]==CYCLES,"period":settings.period(progress["cycle"]),
        "target_cycle":progress["serving_cycle"],"publication_id":progress["publication"],
        "error_code":progress["error_code"],"history":control.results()}


def collect(settings,control,cycle):
    counts={};observations={}
    with requests.Session() as session:
        session.trust_env=False
        session.headers["Authorization"]="Bearer "+settings.source_token
        for source in SOURCES:
            timer=telemetry.start()
            cursor=control.checkpoint(source);received=0
            while True:
                response=None
                for attempt in range(3):
                    try:
                        response=session.get(settings.api_url+f"/sources/{source}/records",
                            params={"cursor":cursor,"limit":200},timeout=30)
                        response.raise_for_status();break
                    except requests.RequestException:
                        control.source_failure(cycle,source)
                        if attempt==2:raise RuntimeError("Source collection failed: "+source) from None
                        time.sleep(.05)
                page=response.json()
                expected=page.pop("page_sha256",None)
                if fingerprint(page)!=expected or page.get("source")!=source:
                    raise RuntimeError("Source page integrity validation failed")
                records=page["records"]
                if len(records)>200 or type(page["cursor"]) is not int or page["cursor"]<cursor:
                    raise RuntimeError("Invalid source pagination")
                if page["has_more"] and page["cursor"]==cursor:
                    raise RuntimeError("Source pagination made no progress")
                database.ingest(settings,source,records,telemetry.now())
                received+=len(records)
                cursor=page["cursor"];control.save_checkpoint(source,cursor)
                if not page["has_more"]:break
            counts[source]=received
            observations[source]={"started_at":timer[0],"finished_at":telemetry.finish(timer)}
    return counts,observations


def _publish(settings,cycle,publication_id,*,fail_before_commit=False):
    """All published facts/dimensions/views change in one PostgreSQL transaction."""
    timer=telemetry.start()
    names=[name for name in database.tables(settings,"gold","gold_build") if name!="quality_findings"]
    if not set(database.FACT_KEYS)<=set(names):
        raise RuntimeError("The Gold candidate is missing a required business fact")
    columns={};transfers=[]
    with database.connect(settings,"gold") as db,db.cursor() as cur:
        cur.execute("SET CONSTRAINTS ALL DEFERRED")
        for name in names:
            cur.execute(sql.SQL("CREATE TABLE IF NOT EXISTS pbi_schema.{} (LIKE gold_build.{} INCLUDING ALL)").format(sql.Identifier(name),sql.Identifier(name)))
            cur.execute("SELECT attname FROM pg_attribute WHERE attrelid=%s::regclass AND attnum>0 AND NOT attisdropped ORDER BY attnum",("gold_build."+name,))
            columns[name]=[row[0] for row in cur.fetchall()]
        relations=sql.SQL(",").join(sql.Identifier("pbi_schema",name) for name in names)
        cur.execute(sql.SQL("LOCK TABLE {} IN ACCESS EXCLUSIVE MODE").format(relations))
        cur.execute(sql.SQL("TRUNCATE {}").format(relations))
        for name in names:
            cur.execute(sql.SQL("INSERT INTO pbi_schema.{} SELECT * FROM gold_build.{}").format(sql.Identifier(name),sql.Identifier(name)))
            count=cur.rowcount
            key=database.primary_key(name,columns[name])
            if key:
                cur.execute("SELECT 1 FROM pg_constraint WHERE conrelid=%s::regclass AND contype='p'",("pbi_schema."+name,))
                if not cur.fetchone():cur.execute(sql.SQL("ALTER TABLE pbi_schema.{} ADD PRIMARY KEY({})").format(sql.Identifier(name),sql.Identifier(key)))
            transfers.append({"source":"data://gold/gold_build/"+name,"target":"data://gold/pbi_schema/"+name,
                              "rows":count,"sha256":fingerprint([publication_id,name,count])})
        cur.execute("SET CONSTRAINTS ALL IMMEDIATE")
        for table,column,target,key in database.gold_foreign_keys(columns):
            constraint="fk_"+fingerprint([table,column,target])[:20]
            cur.execute("SELECT 1 FROM pg_constraint WHERE conname=%s AND connamespace='pbi_schema'::regnamespace",(constraint,))
            if not cur.fetchone():
                cur.execute(sql.SQL("ALTER TABLE pbi_schema.{} ADD CONSTRAINT {} FOREIGN KEY({}) REFERENCES pbi_schema.{}({}) DEFERRABLE INITIALLY DEFERRED").format(*map(sql.Identifier,[table,constraint,column,target,key])))
        exposure=Path(__file__).resolve().parent/"exposure.sql"
        cur.execute(exposure.read_text())
        cur.execute("CREATE OR REPLACE VIEW exposure_schema.v_publication AS SELECT %s::text AS publication_id,%s::date AS reporting_date,'month'::text AS period_grain",(publication_id,settings.period(cycle)["period_end"]))
        if fail_before_commit:
            raise RuntimeError("Injected operator publication failure before commit")
    # Record actual candidate content, after the single committed SQL switch.
    for transfer in transfers:
        name=transfer["target"].split("/")[-1]
        observed=database.table_fingerprint(settings,"gold","pbi_schema",name)
        transfer.update(observed,started_at=timer[0],finished_at=telemetry.finish(timer))
    return transfers


def recover(settings):
    """Complete an interrupted delivery only after observing its exact committed SQL."""
    journal=delivery.load(settings)
    if not journal:return None
    control=Control(settings);result=journal["result"]
    with database.connect(settings,"gold") as db,db.cursor() as cur:
        cur.execute("SELECT to_regclass('exposure_schema.v_publication')")
        current=None
        if cur.fetchone()[0]:
            cur.execute("SELECT publication_id FROM exposure_schema.v_publication")
            current=cur.fetchone()[0]
    if current!=result["publication_id"]:
        if journal["phase"]=="prepared" and current==journal["previous_publication"]:
            # SQL rolled back; keep the previous delivery and allow an explicit retry.
            delivery.clear(settings)
            with control.connect() as db:
                db.execute("UPDATE progress SET status='failed',serving_cycle=cycle,error_code='InterruptedBeforeCommit' WHERE singleton=1")
            return None
        raise RuntimeError("Interrupted delivery does not match the current SQL generation")
    for name,expected in result["tables"].items():
        if database.table_fingerprint(settings,"gold","pbi_schema",name)!=expected:
            raise RuntimeError("Interrupted SQL publication failed full content verification")
    if journal["phase"]=="prepared":
        observed=telemetry.now()
        result["publications"]=[dict(item,started_at=journal["publication_started_at"],finished_at=observed)
            for item in result["publications"]]
        result["finished_at"]=observed
        result["publication_observation"]="Commit confirmed by recovery; completion time is the actual recovery observation"
    staged=replace(settings,exports=Path(journal["staging"]))
    builds={name:Path(path) for name,path in journal["builds"].items()}
    result["metadata"]=metadata.export(staged,result,control,builds)
    delivery.activate(settings,staged.exports)
    control.save_cycle(result["cycle"],result)
    delivery.clear(settings)
    return result


def execute_cycle(settings,*,fail_before_publish=False,fail_after_commit=False,fail_after_delivery=False):
    cycle_timer=telemetry.start()
    control=Control(settings);previous=control.progress();cycle=previous["cycle"]+1
    if cycle>CYCLES:raise ValueError("Cycle 20 is final; no cycle 21 exists")
    ensure_schedule(settings,control,cycle)
    with control.connect() as db:
        db.execute("UPDATE progress SET serving_cycle=?,status='running',error_code=NULL WHERE singleton=1",(cycle,))
    try:
        source_counts,source_observations=collect(settings,control,cycle)
        copies=[database.copy_table(settings,"bronze","bronze","raw_api_record","silver","landing")]
        silver_build,silver_checks,silver_execution=transform.build(settings,"silver",cycle)
        for table in database.tables(settings,"silver","silver"):
            copies.append(database.copy_table(settings,"silver","silver",table,"gold","integration"))
        gold_build,gold_checks,gold_execution=transform.build(settings,"gold",cycle)
        candidate={name:database.table_fingerprint(settings,"gold","gold_build",name)
            for name in database.tables(settings,"gold","gold_build") if name!="quality_findings"}
        publication_id=fingerprint({"cycle":cycle,"clock":settings.clock(cycle),"tables":candidate})
        publications=[{"source":"data://gold/gold_build/"+name,"target":"data://gold/pbi_schema/"+name,
                       "started_at":gold_execution["finished_at"],"finished_at":gold_execution["finished_at"],
                       **content} for name,content in candidate.items()]
        result={"cycle":cycle,"period":settings.period(cycle),"publication_id":publication_id,
            "status":"completed","transfers":copies,"publications":publications,
            "source_counts":source_counts,"source_errors":control.source_errors(cycle),"source_observations":source_observations,
            "executions":{"silver":silver_execution,"gold":gold_execution},
            "started_at":cycle_timer[0],"finished_at":telemetry.finish(cycle_timer),
            "tables":candidate,"checks":silver_checks+gold_checks,"clock":settings.clock(cycle)}
        # Validate and assemble metadata before touching the published SQL state.
        staging=settings.exports/".staging"/publication_id
        staged=replace(settings,exports=staging)
        result["metadata"]=metadata.export(staged,result,control,{"silver":silver_build,"gold":gold_build})
        settings.exports.mkdir(parents=True,exist_ok=True)
        probe=settings.exports/".publication-write-check"
        probe.write_bytes(b"");probe.unlink()
        # The complete native manifests and journal are durable before SQL can commit.
        builds={"silver":silver_build,"gold":gold_build}
        for build in builds.values():delivery.sync_file(build/"manifest.json")
        for path in staging.rglob("*"):
            if path.is_file():delivery.sync_file(path)
        journal={"phase":"prepared","result":result,"previous_publication":previous["publication"],
            "publication_started_at":telemetry.now(),"staging":str(staging),
            "builds":{name:str(path) for name,path in builds.items()}}
        delivery.save(settings,journal)
        observed_publications=_publish(settings,cycle,publication_id,fail_before_commit=fail_before_publish)
        if fail_after_commit:raise RuntimeError("Injected interruption immediately after SQL commit")
        if {item["target"]:item["sha256"] for item in observed_publications}!={item["target"]:item["sha256"] for item in publications}:
            raise RuntimeError("Published SQL content differs from the validated candidate")
        result["publications"]=observed_publications
        result["finished_at"]=telemetry.finish(cycle_timer)
        journal.update(phase="committed",result=result)
        delivery.save(settings,journal)
        # Execution times are measured after publication and are exported as observations.
        result["metadata"]=metadata.export(staged,result,control,{"silver":silver_build,"gold":gold_build})
        # Bundle+receipt are integrity coupled; interrupted promotion is recoverable.
        delivery.activate(settings,staging)
        if fail_after_delivery:raise RuntimeError("Injected interruption after delivery before operator state")
        control.save_cycle(cycle,result)
        delivery.clear(settings)
        return result
    except BaseException as exc:
        with control.connect() as db:
            db.execute("UPDATE progress SET status='failed',error_code=? WHERE singleton=1",(type(exc).__name__,))
        raise


def run(settings,cycles=CYCLES):
    if type(cycles) is not int or not 1<=cycles<=CYCLES:
        raise ValueError("Requested final cycle must be in 1..20")
    with operation_lock(settings):
        bootstrap(settings,_locked=True)
        while Control(settings).progress()["cycle"]<cycles:
            execute_cycle(settings)
    return status(settings)


def advance(settings,count=1):
    with operation_lock(settings):
        current=Control(settings).progress()["cycle"]
        if type(count) is not int or not 1<=count<=CYCLES-current:
            raise ValueError("Requested advance exceeds the locked final cycle")
        target=current+count
        result=recover(settings)
        while Control(settings).progress()["cycle"]<target:result=execute_cycle(settings)
        return result


def reset(settings,confirm=False):
    if not confirm:raise ValueError("Reset requires explicit --confirm")
    with operation_lock(settings):
        delivery.clear(settings)
        database.reset(settings)
        for filename in ("control.sqlite3","control.sqlite3-wal","control.sqlite3-shm"):
            (settings.state/filename).unlink(missing_ok=True)
        for filename in ("metadata.bundle.json","metadata.receipt.json","transfers.json"):
            (settings.exports/filename).unlink(missing_ok=True)
        # Generated builds/exports remain versioned diagnostics; active state is recreated.
        return bootstrap(settings)
