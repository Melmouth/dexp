"""Actual dbt builds, with execution diagnostics kept outside model-visible data."""
from datetime import datetime
import getpass
import json
import os
from pathlib import Path
import subprocess
import sys

from psycopg2.extensions import parse_dsn

from .settings import START_DATE, canonical
from . import telemetry

ROOT=Path(__file__).resolve().parent


def build(settings,stage,cycle):
    timer=telemetry.start()
    target=settings.state/"builds"/f"{cycle:02d}"/stage
    target.mkdir(parents=True,exist_ok=True)
    env={key:value for key,value in os.environ.items() if key in
         {"PATH","HOME","LANG","LC_ALL","PYTHONPATH","VIRTUAL_ENV","SYSTEMROOT","LD_LIBRARY_PATH"}}
    params=parse_dsn(settings.dsns[stage])
    params.setdefault("user",getpass.getuser())
    for key,name in {"host":"PGHOST","port":"PGPORT","user":"PGUSER","password":"PGPASSWORD","dbname":"PGDATABASE"}.items():
        if key in params:env[name]=params[key]
    env.update(PGOPTIONS="-c timezone=UTC -c jit=off",DBT_SEND_ANONYMOUS_USAGE_STATS="false",DO_NOT_TRACK="1",
               DBT_LOG_PATH=str(target/"logs"))
    variables={"reporting_date":settings.period(cycle)["period_end"],"snapshot_grain":"month","start_date":START_DATE}
    command=[sys.executable,"-m","demo_environment.transform","_dbt","build","--project-dir",str(ROOT/"dbt"/stage),
             "--profiles-dir",str(ROOT/"dbt"/stage),"--target-path",str(target),"--vars",canonical(variables),
             "--no-use-colors","--no-partial-parse"]
    result=subprocess.run(command,env=env,capture_output=True,text=True,timeout=900)
    output=result.stdout+result.stderr
    for value in (params.get("password"),settings.dsns[stage]):
        if value:output=output.replace(value,"[redacted]")
    (target/"console.log").write_text(output)
    report=target/"run_results.json"
    checks=[]
    if report.is_file():
        checks=[{"name":row["unique_id"],"status":row["status"],"failures":row.get("failures")}
                for row in json.loads(report.read_text()).get("results",[]) if row["unique_id"].startswith("test.")]
    if result.returncode:
        failures=[row["name"] for row in checks if row["status"] not in ("pass","warn")]
        raise RuntimeError("dbt "+stage+" failed: "+(",".join(failures[:5]) or "see private operator build log"))
    return target,checks,{"started_at":timer[0],"finished_at":telemetry.finish(timer)}


def public_manifest(path,observed_at,publication_id):
    """Keep actual compiled SQL, DAG and dbt observation times; remove operator paths."""
    value=json.loads(path.read_text())
    value["metadata"]={key:item for key,item in value.get("metadata",{}).items()
        if key in ("dbt_schema_version","dbt_version","project_name","adapter_type","project_id","generated_at","invocation_id")}
    for section in ("nodes","sources","macros"):
        for node in value.get(section,{}).values():
            for key in ("root_path","build_path","_event_status","patch_path"):
                node.pop(key,None)
            if "compiled_path" in node:node["compiled_path"]=node.get("original_file_path",node["name"]+".sql")
            for key in ("nodes","macros"):
                if key in node.get("depends_on",{}):node["depends_on"][key].sort()
            if "sources" in node:node["sources"].sort(key=canonical)
            if "refs" in node:node["refs"].sort(key=canonical)
    for section in ("parent_map","child_map"):
        for names in value.get(section,{}).values():names.sort()
    # Export the executed business DAG/compiled SQL and its required macros,
    # not the unrelated vendor seed/test materialization library.
    macros=value.get("macros",{})
    required={name for node in value.get("nodes",{}).values() for name in node.get("depends_on",{}).get("macros",[])}
    pending=list(required)
    while pending:
        for name in macros.get(pending.pop(),{}).get("depends_on",{}).get("macros",[]):
            if name not in required:required.add(name);pending.append(name)
    value["macros"]={name:macros[name] for name in sorted(required) if name in macros}
    return value


if __name__=="__main__":
    # Isolated dbt clock anchoring avoids host/WSL wall-clock jumps during parsing.
    import time
    origin,start=time.time(),time.monotonic()
    time.time=lambda:origin+time.monotonic()-start
    from dbt.cli.main import cli
    cli(sys.argv[2:])
