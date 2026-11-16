"""Explicit disposable PostgreSQL qualification; never uses an existing cluster."""
import argparse
from dataclasses import replace, asdict
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

import psycopg2
from psycopg2.extensions import make_dsn
from psycopg2 import sql
import uvicorn

from .api import create_app
from . import database, pipeline
from .settings import Settings, canonical
from . import telemetry
from .private.audit_visible import scan
from .private.oracles import export as export_oracles


def binary(name):
    for directory in sorted(Path("/usr/lib/postgresql").glob("*/bin"),reverse=True):
        path=directory/name
        if path.is_file():return str(path)
    found=shutil.which(name)
    if not found:raise RuntimeError("PostgreSQL qualification binaries are unavailable")
    return found


def signatures(settings):
    result={}
    for name,schemas in database.READ_SCHEMAS.items():
        for schema in schemas:
            with database.connect(settings,name) as db,db.cursor() as cur:
                cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema=%s ORDER BY table_name",(schema,))
                names=[row[0] for row in cur.fetchall()]
            for table in names:
                result[f"{name}.{schema}.{table}"]=database.table_fingerprint(settings,name,schema,table)
    return result


def check_roles(settings):
    for name in database.DATABASES:
        parameters=psycopg2.extensions.parse_dsn(settings.dsns[name]);parameters["user"]="dx_reader"
        with psycopg2.connect(**parameters) as db,db.cursor() as cur:
            cur.execute("SELECT table_schema,table_name,column_name FROM information_schema.columns WHERE table_schema NOT IN('pg_catalog','information_schema')")
            visible=cur.fetchall()
            assert visible,(name,"empty reader catalogue")
            assert {row[0] for row in visible}<=set(database.READ_SCHEMAS[name]),name
            assert not any(any(word in str(row).lower() for word in ("simulation","sandbox_","generator","_truth")) for row in visible),name
        with psycopg2.connect(**parameters) as db,db.cursor() as cur:
            try:cur.execute("CREATE TABLE public.unwanted_write(id int)")
            except psycopg2.errors.InsufficientPrivilege:db.rollback()
            else:raise AssertionError("An analytical reader can write")
        with psycopg2.connect(**parameters) as db,db.cursor() as cur:
            for schema in database.READ_SCHEMAS[name]:
                cur.execute("SELECT has_schema_privilege(current_user,%s,'USAGE')",(schema,))
                assert cur.fetchone()[0],(name,schema,"business schema cannot be inspected")
                cur.execute("SELECT table_name FROM information_schema.tables WHERE table_schema=%s ORDER BY table_name",(schema,))
                for (table,) in cur.fetchall():
                    cur.execute(sql.SQL("SELECT * FROM {}.{} LIMIT 0").format(sql.Identifier(schema),sql.Identifier(table)))
                    cur.execute("SELECT has_table_privilege(current_user,%s,'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')",(schema+"."+table,))
                    assert not cur.fetchone()[0],(name,schema,table,"business reader has write privileges")


def check_recovery(settings):
    """Observe abrupt worker death at four real SQL/filesystem boundaries."""
    from .private.control import Control
    from .metadata import refresh
    from .private import delivery
    pipeline.reset(settings,confirm=True)
    pipeline.advance(settings)
    before=signatures(settings)
    config=settings.state/"crash-probe-settings.json"
    config.write_text(canonical(asdict(settings)));config.chmod(0o600)
    exit_codes={}
    def terminate(phase,expected):
        result=subprocess.run([sys.executable,"-m","demo_environment.private.crash_probe",str(config),phase],
            capture_output=True,text=True,timeout=180)
        if result.returncode!=expected:
            (settings.state/"crash-probe.log").write_text(result.stdout+result.stderr)
            raise AssertionError("Abrupt crash boundary not reached; see private crash-probe.log")
        exit_codes[phase]=result.returncode
        assert Control(settings).progress()["status"]=="running","Worker unwound instead of abruptly terminating"
    try:
        terminate("before_commit",72)
        after=signatures(settings)
        assert {key:value for key,value in before.items() if key.startswith(("gold.pbi_schema.","gold.exposure_schema."))}=={
            key:value for key,value in after.items() if key.startswith(("gold.pbi_schema.","gold.exposure_schema."))},"Failed SQL commit changed published Gold"
        pipeline.bootstrap(settings)
        assert Control(settings).progress()["status"]=="failed","Orphan running state blocks an API retry"
        refresh(settings)
        pipeline.advance(settings)
        assert Control(settings).progress()["cycle"]==2
        terminate("after_commit",73)
        committed=signatures(settings)
        try:refresh(settings)
        except RuntimeError:pass
        else:raise AssertionError("A stale bundle received a fresh head after the SQL switch")
        pipeline.bootstrap(settings)
        assert Control(settings).progress()["cycle"]==3
        assert signatures(settings)==committed,"Postcommit recovery rebuilt or changed analytical rows"
        refresh(settings)
        terminate("after_delivery",75)
        committed=signatures(settings)
        pipeline.bootstrap(settings)
        assert Control(settings).progress()["cycle"]==4
        assert signatures(settings)==committed
        terminate("partial_delivery",74)
        committed=signatures(settings)
        pipeline.bootstrap(settings)
        assert Control(settings).progress()["cycle"]==5
        assert signatures(settings)==committed
        assert delivery.load(settings) is None
        refresh(settings)
        return {"status":"passed","abrupt_worker_exit_codes":exit_codes,
            "postcommit_crash":True,"postdelivery_crash":True,"partial_multifile_delivery_crash":True,
            "stale_head_refused":True,"orphan_running_repaired":True,
            "recovery_preserved_every_analytical_row":True}
    finally:config.unlink(missing_ok=True)


def qualify(output,*,cycles=20,repeats=2,orders=1000,stddev=200,verify_recovery=False,benchmark_indexes=False):
    if not 1<=cycles<=20 or not 1<=repeats<=2:raise ValueError("Bounded qualification requested")
    root=Path(tempfile.mkdtemp(prefix="data-explorer-environment-"));data=root/"pgdata";sockets=root/"socket"
    sockets.mkdir(mode=0o700);output=Path(output).resolve();output.parent.mkdir(parents=True,exist_ok=True)
    report={"status":"running","cycles":cycles,"repeats":repeats,"orders_per_cycle":orders,
        "private_root":str(root),"existing_clusters_touched":False,"paid_model_requests":0,"runs":[]}
    output.write_text(json.dumps(report,indent=2))
    started=False;server=None;thread=None
    try:
        subprocess.run([binary("initdb"),"-D",str(data),"--auth-local=trust","--auth-host=reject","--encoding=UTF8","--locale=C.UTF-8"],check=True,capture_output=True)
        (data/"postgresql.conf").open("a").write("\nlisten_addresses=''\nport=55441\nunix_socket_directories='"+str(sockets)+"'\nmax_connections=100\n")
        subprocess.run([binary("pg_ctl"),"-D",str(data),"-l",str(root/"postgres.log"),"-w","start"],check=True,capture_output=True);started=True
        admin=psycopg2.connect(host=str(sockets),port=55441,dbname="postgres");admin.autocommit=True
        with admin.cursor() as cur:
            for name in database.DATABASES:cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
        admin.close()
        os.environ["DEMO_ALLOW_LOCAL_TRUST"]="1"
        settings=Settings(root/"etl",root/"exports",{name:make_dsn(host=str(sockets),port=55441,dbname=name) for name in database.DATABASES},
            "source-qualification-credential-00000001","operator-qualification-credential-000001","",42,orders,stddev)
        sock=socket.socket();sock.bind(("127.0.0.1",0));port=sock.getsockname()[1]
        settings=replace(settings,api_url=f"http://127.0.0.1:{port}")
        server=uvicorn.Server(uvicorn.Config(create_app(settings),log_level="warning",lifespan="on"))
        thread=threading.Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True);thread.start()
        deadline=time.monotonic()+10
        while not server.started:
            if time.monotonic()>deadline:raise RuntimeError("The isolated HTTP source API did not start")
            time.sleep(.02)
        for repeat in range(repeats):
            if repeat:pipeline.reset(settings,confirm=True)
            else:pipeline.bootstrap(settings)
            rows=[]
            for cycle in range(1,cycles+1):
                start=time.monotonic();result=pipeline.advance(settings)
                normalized=root/"normalized-metadata"/str(repeat+1)/f"{cycle:02d}.json"
                normalized.parent.mkdir(parents=True,exist_ok=True)
                normalized.write_text(canonical(telemetry.analytical(json.loads((settings.exports/"metadata.bundle.json").read_text()))))
                rows.append({"cycle":cycle,"publication_id":result["publication_id"],
                    "tables":result["tables"],"metadata":{"analytical_sha256":result["metadata"]["analytical_sha256"]},
                    "source_errors":result["source_errors"]})
                report.update(current_repeat=repeat+1,current_cycle=cycle)
                report["runs"]=(report["runs"][:repeat]+[{"cycles":rows}])
                output.write_text(json.dumps(report,indent=2))
                print(f"repeat={repeat+1} cycle={cycle} seconds={time.monotonic()-start:.2f}",flush=True)
            report["runs"][repeat]["final_signatures"]=signatures(settings)
            check_roles(settings)
        if repeats==2:
            assert report["runs"][0]==report["runs"][1],"The two complete physical replays differ"
        if cycles==20:
            assert pipeline.status(settings)["locked"]
            before=signatures(settings)
            try:pipeline.advance(settings)
            except ValueError:pass
            else:raise AssertionError("Cycle 21 was accepted")
            assert before==signatures(settings),"Rejected cycle 21 modified analytical data"
        report["visible_delivery_scan"]=scan(settings,output.with_suffix(".visible-scan.json"))
        report["private_oracles"]=export_oracles(settings,output.with_suffix(".oracles.json"))
        if cycles>=13:
            answers=json.loads(Path(report["private_oracles"]["path"]).read_text())["answers"]
            assert answers["multi_order_invoices"],"No real invoice spans two orders"
            assert answers["multi_invoice_orders"],"No real order receives two invoices"
            report["multi_order_and_multi_invoice_cases"]="passed: both directions observed in published Gold"
        for name in ("metadata.bundle.json","metadata.receipt.json","transfers.json"):
            destination=output.with_name(output.stem+"."+name)
            shutil.copyfile(settings.exports/name,destination)
            report.setdefault("public_artifacts",{})[name]=str(destination)
        # Concurrent real head refresh must keep an integrity-coupled 900-second receipt.
        from concurrent.futures import ThreadPoolExecutor
        from .metadata import refresh
        with ThreadPoolExecutor(max_workers=4) as executor:
            list(executor.map(lambda _:refresh(settings),range(8)))
        report["concurrent_metadata_refresh"]="passed: 8 actual verified refreshes"
        if benchmark_indexes:
            from .private.index_benchmark import compare
            report["same_input_index_benchmark"]=compare(settings)
        if verify_recovery:report["publication_recovery"]=check_recovery(settings)
        report.update(status="passed",deterministic_replays_match=True if repeats==2 else None,reader_boundaries="passed",
                      excluded_volatile_execution_fields=sorted(telemetry.VOLATILE_FIELDS),
                      execution_timestamps="Real observed UTC times; retained, never replaced by business dates",
                      three_physical_databases=list(database.DATABASES),source_api="actual_authenticated_http")
        output.write_text(json.dumps(report,indent=2));return report
    except BaseException as exc:
        report.update(status="failed",error_type=type(exc).__name__,error=str(exc)[:1500]);output.write_text(json.dumps(report,indent=2));raise
    finally:
        if server:
            server.should_exit=True
            if thread:thread.join(timeout=20)
        if started:
            subprocess.run([binary("pg_ctl"),"-D",str(data),"-w","-m","fast","stop"],check=True,capture_output=True)
        # Preserve failed diagnostic state for the operator. A successful run is self-contained evidence.
        if report.get("status")=="passed":shutil.rmtree(root)


def main():
    parser=argparse.ArgumentParser();parser.add_argument("--run",action="store_true",required=True)
    parser.add_argument("--output",type=Path,required=True);parser.add_argument("--cycles",type=int,default=20)
    parser.add_argument("--check-recovery",action="store_true")
    parser.add_argument("--benchmark-indexes",action="store_true")
    parser.add_argument("--repeats",type=int,default=2);parser.add_argument("--orders",type=int,default=1000)
    parser.add_argument("--stddev",type=int,default=200);args=parser.parse_args()
    qualify(args.output,cycles=args.cycles,repeats=args.repeats,orders=args.orders,stddev=args.stddev,verify_recovery=args.check_recovery,benchmark_indexes=args.benchmark_indexes)


if __name__=="__main__":main()
