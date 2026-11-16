"""Business ETL observations. Private scheduling/oracle state is never exported."""
from datetime import datetime, timedelta
import fcntl
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit, quote

from psycopg2 import sql

from . import database
from .settings import canonical, fingerprint
from .transform import public_manifest
from . import telemetry


def _dataset(settings,resource,provenance):
    parsed=urlsplit(resource);schema,table=parsed.path.strip("/").split("/")
    observed_schema=schema
    with database.connect(settings,parsed.netloc) as db,db.cursor() as cur:
        cur.execute("SELECT to_regclass(%s)",(schema+"."+table,))
        if not cur.fetchone()[0]:
            if parsed.netloc=="gold" and schema=="pbi_schema":observed_schema="gold_build"
            else:raise ValueError("A transfer dataset is absent from its actual PostgreSQL catalogue")
        cur.execute("""SELECT attname,format_type(atttypid,atttypmod),NOT attnotnull
            FROM pg_attribute WHERE attrelid=%s::regclass AND attnum>0 AND NOT attisdropped ORDER BY attnum""",
            (observed_schema+"."+table,))
        columns=[{"name":name,"type":kind,"nullable":nullable} for name,kind,nullable in cur.fetchall()]
    return {"id":resource,"kind":"dataset","name":table,"namespace":schema,
            "properties":{"columns":columns},"provenance":provenance}


def _copies(entry,identity):
    return entry["transfers"][:1] if identity=="ingestion" else entry["transfers"][1:] if identity=="warehouse" else entry["publications"]


def _edge(source,target,kind,provenance,properties=None):
    return {"id":"urn:procurement:edge:"+fingerprint([source,target,kind]),"source":source,"target":target,
        "kind":kind,"properties":properties or {},"provenance":provenance}


def _column_id(resource,name):
    parsed=urlsplit(resource)
    return "column://"+"/".join(quote(part,safe="") for part in (parsed.netloc,*parsed.path.strip("/").split("/"),name))


def _identity_columns(settings,result,transfer,operation,nodes,edges,provenance):
    source,target=transfer["source"],transfer["target"]
    left=nodes[source]["properties"]["columns"];right=nodes[target]["properties"]["columns"]
    if [(row["name"],row["type"]) for row in left]!=[(row["name"],row["type"]) for row in right]:
        raise ValueError("A complete identity copy requires matching observed column names, order and PostgreSQL types")
    verified=bool(transfer.get("transport_sha256"))
    verification="complete_copy_transport_sha256" if verified else None
    if not verified and urlsplit(target).path.startswith("/pbi_schema/"):
        with database.connect(settings,"gold") as db,db.cursor() as cur:
            cur.execute("SELECT to_regclass('exposure_schema.v_publication')")
            current=None
            if cur.fetchone()[0]:
                cur.execute("SELECT publication_id FROM exposure_schema.v_publication")
                current=cur.fetchone()[0]
        if current==result["publication_id"]:
            source_parts=urlsplit(source);target_parts=urlsplit(target)
            ss,st=source_parts.path.strip("/").split("/");ts,tt=target_parts.path.strip("/").split("/")
            full_source=database.table_fingerprint(settings,source_parts.netloc,ss,st,normalize=False)
            full_target=database.table_fingerprint(settings,target_parts.netloc,ts,tt,normalize=False)
            if full_source!=full_target:raise ValueError("Published identity copy differs in actual complete row values")
            verified=True;verification="current_committed_publication_full_rowset_sha256"
    if not verified:return
    for resource,columns in ((source,left),(target,right)):
        for column in columns:
            identifier=_column_id(resource,column["name"])
            if identifier not in nodes:
                nodes[identifier]={"id":identifier,"kind":"column","name":column["name"],
                    "namespace":nodes[resource]["namespace"],"properties":{**column,"dataset":resource},"provenance":provenance}
                edges.append(_edge(resource,identifier,"contains",provenance))
    for column in left:
        edges.append(_edge(_column_id(source,column["name"]),_column_id(target,column["name"]),"lineage",provenance,
            {"derivation":"identity_copy","via_operations":[operation],"verification":verification,
             "rows":transfer["rows"],"analytical_sha256":transfer["sha256"]}))


def transfer_snapshot(settings,result,history):
    observed=telemetry.now()
    provenance={"ref":"urn:procurement:publication:"+result["publication_id"],"method":"observed","confidence":None}
    nodes={};edges=[]
    for identity,label,selection in (
        ("ingestion","Collecte des écritures sources",result["transfers"][:1]),
        ("warehouse","Alimentation du modèle d’analyse",result["transfers"][1:]),
        ("publication","Publication du modèle de restitution",result["publications"]),
    ):
        group="etl://procurement/pipelines/"+identity
        group_history=[]
        for entry in history:
            copies=_copies(entry,identity)
            group_history.append({"run_id":fingerprint([entry["publication_id"],identity]),"state":"completed",
                "started_at":min(item["started_at"] for item in copies),
                "finished_at":max(item["finished_at"] for item in copies),
                "metrics":[{"name":"rows_transferred","value":sum(item["rows"] for item in copies),"unit":"rows","scope":"self"},
                           {"name":"datasets_written","value":len(copies),"unit":"datasets","scope":"self"}]})
        nodes[group]={"id":group,"kind":"pipeline","name":label,"namespace":"procurement",
            "properties":{"business_window":settings.period(result["cycle"]),
                "urn:harness:signal:1":{"version":1,"operation":{"kind":"etl.pipeline"},
                    "execution":{"state":"completed","observed_at":observed,"origin":"artifact",
                        "metrics":group_history[-1]["metrics"],"history":group_history}}},"provenance":provenance}
        for transfer in selection:
            pair=(transfer["source"],transfer["target"])
            operation="etl://procurement/operations/copy/"+fingerprint(pair)
            records=[];windows=[]
            for entry in history:
                matching=[item for item in _copies(entry,identity) if (item["source"],item["target"])==pair]
                if len(matching)!=1:raise ValueError("Each completed copy needs exactly one observed source/target receipt")
                receipt=matching[0]
                run_id=fingerprint([entry["publication_id"],*pair])
                records.append({"run_id":run_id,"state":"completed","started_at":receipt["started_at"],"finished_at":receipt["finished_at"],
                    "metrics":[{"name":"rows_transferred","value":receipt["rows"],"unit":"rows","scope":"self"},
                               {"name":"datasets_written","value":1,"unit":"datasets","scope":"self"}]})
                windows.append({"run_id":run_id,**entry["period"]})
            properties={"business_window":settings.period(result["cycle"]),"business_windows":windows,
                "transfer_method":"transactional_etl_copy","source_dataset":pair[0],"target_dataset":pair[1],
                "execution_interval_scope":"enclosing_atomic_publication_and_verification" if identity=="publication" else "individual_copy_and_verification",
                "execution_clock":"wall_utc_monotonic_elapsed",
                "urn:harness:signal:1":{"version":1,"operation":{"kind":"etl.transfer"},
                    "execution":{"state":"completed","observed_at":observed,"origin":"artifact",
                        "metrics":records[-1]["metrics"],"history":records}}}
            if identity=="publication" and result.get("publication_observation"):
                properties["publication_observation"]=result["publication_observation"]
            name=pair[0].removeprefix("data://")+" → "+pair[1].removeprefix("data://")
            nodes[operation]={"id":operation,"kind":"operation","name":name,"namespace":"procurement",
                "properties":properties,"provenance":provenance}
            edges.append(_edge(group,operation,"contains",provenance))
            for field,kind in (("source","reads"),("target","writes")):
                resource=transfer[field]
                if resource not in nodes:nodes[resource]=_dataset(settings,resource,provenance)
                source,target=(resource,operation) if kind=="reads" else (operation,resource)
                edges.append(_edge(source,target,kind,provenance,{"rows":transfer["rows"],
                    "analytical_sha256":transfer["sha256"],"excluded_execution_columns":transfer.get("excluded_execution_columns",[])}))
            _identity_columns(settings,result,transfer,operation,nodes,edges,provenance)
    for source in ("erp_a","erp_b","reference","contracts","finance"):
        identity="etl://procurement/operations/source/"+source
        records=[]
        for entry in history:
            execution=entry["source_observations"][source]
            records.append({"run_id":fingerprint([entry["publication_id"],source]),"state":"completed",
                "started_at":execution["started_at"],"finished_at":execution["finished_at"],
                "metrics":[{"name":"records_received","value":entry["source_counts"].get(source,0),"unit":"rows","scope":"self"},
                           {"name":"upstream_errors","value":entry["source_errors"].get(source,0),"unit":"errors","scope":"self"}]})
        nodes[identity]={"id":identity,"kind":"operation","name":"Collecte "+source,"namespace":"procurement",
            "properties":{"http_method":"GET","relative_path":"/sources/"+source+"/records",
                "business_window":settings.period(result["cycle"]),"execution_clock":"wall_utc_monotonic_elapsed",
                "urn:harness:signal:1":{"version":1,"operation":{"kind":"http.request"},
                    "execution":{"state":"completed","observed_at":observed,"origin":"artifact",
                        "metrics":records[-1]["metrics"],"history":records}}},"provenance":provenance}
        target="data://bronze/bronze/raw_api_record"
        edges.append({"id":"urn:procurement:edge:"+fingerprint([identity,target]),"source":identity,
            "target":target,"kind":"writes","properties":{},"provenance":provenance})
    pipeline="etl://procurement/pipelines/purchase-to-pay"
    history_records=[{"run_id":entry["publication_id"],"state":"completed",
        "started_at":entry["started_at"],"finished_at":entry["finished_at"],
        "metrics":[{"name":"records_received","value":sum(entry["source_counts"].values()),"unit":"rows","scope":"self"},
                   {"name":"rows_published","value":sum(copy["rows"] for copy in entry["publications"]),"unit":"rows","scope":"self"}]}
        for entry in history]
    nodes[pipeline]={"id":pipeline,"kind":"pipeline","name":"Achats — clôture et restitution",
        "namespace":"procurement","provenance":provenance,
        "properties":{"business_window":settings.period(result["cycle"]),
            "urn:harness:signal:1":{"version":1,"operation":{"kind":"etl.pipeline"},
                "execution":{"state":"completed","observed_at":observed,"origin":"artifact",
                    "metrics":history_records[-1]["metrics"],"history":history_records}}}}
    for node in list(nodes.values()):
        if (node["kind"]=="pipeline" and node["id"]!=pipeline) or (node["kind"]=="operation" and "http_method" in node["properties"]):
            edges.append({"id":"urn:procurement:edge:"+fingerprint([pipeline,node["id"],"contains"]),
                "source":pipeline,"target":node["id"],"kind":"contains","properties":{},"provenance":provenance})
    # Use the typed public signal port: facade property projections intentionally
    # do not publish arbitrary producer-specific fields.
    for node in nodes.values():
        signal=node["properties"].get("urn:harness:signal:1")
        if not signal:continue
        props=node["properties"]
        records=signal["execution"]["history"]
        windows=props.get("business_windows") or [
            {"run_id":record["run_id"],**entry["period"]} for record,entry in zip(records,history)]
        scope=props.get("execution_interval_scope") or (
            "enclosing_group_interval" if node["kind"]=="pipeline" else "individual_source_collection_and_retries")
        signal["configuration"]=[
            {"name":"business_window","kind":"literal","status":"observed","value":props["business_window"]},
            {"name":"business_windows","kind":"literal","status":"observed","value":windows},
            {"name":"execution_interval_scope","kind":"literal","status":"observed","value":scope}]
    # Sharing a dataset between several explicit transfers is ordinary graph composition.
    edges={edge["id"]:edge for edge in edges}
    return {"schema_version":1,"connector":"etl","snapshot_id":result["publication_id"],
            "observed_at":observed,"complete":True,"nodes":list(nodes.values()),"edges":list(edges.values())}


def export(settings,result,control,builds):
    root=settings.exports
    root.mkdir(parents=True,exist_ok=True)
    observed=telemetry.now()
    for name,path in builds.items():
        destination=root/"dbt"/name/"manifest.json"
        destination.parent.mkdir(parents=True,exist_ok=True)
        destination.write_text(canonical(public_manifest(path/"manifest.json",observed,result["publication_id"])))
    history=control.results()
    history=[row for row in history if row["cycle"]!=result["cycle"]]+[result]
    (root/"transfers.json").write_text(canonical(transfer_snapshot(settings,result,history)))
    exporter=Path(__file__).resolve().parents[1]/"semantic/export_metadata.py"
    if not exporter.is_file():
        raise RuntimeError("The reviewed metadata assembler is missing")
    command=[sys.executable,str(exporter),"--silver-manifest",str(root/"dbt/silver/manifest.json"),
             "--gold-manifest",str(root/"dbt/gold/manifest.json"),"--transfers",str(root/"transfers.json"),
             "--output",str(root/"metadata.bundle.json"),"--observed-at",observed,"--expires-seconds","900"]
    completed=subprocess.run(command,capture_output=True,text=True,timeout=30)
    if completed.returncode:
        raise RuntimeError("Business metadata assembly failed; publication requires operator recovery")
    return {"bundle_sha256":fingerprint(json.loads((root/"metadata.bundle.json").read_text())),
            "transfers_sha256":fingerprint(json.loads((root/"transfers.json").read_text())),
            "analytical_sha256":fingerprint(telemetry.analytical(json.loads((root/"metadata.bundle.json").read_text())))}


def refresh(settings):
    """Reobserve a generation while preventing an ETL switch during the head check."""
    with (settings.state/"operation.lock").open("a+") as stream:
        try:fcntl.flock(stream,fcntl.LOCK_SH|fcntl.LOCK_NB)
        except BlockingIOError:raise RuntimeError("An ETL publication is in progress; no head renewal") from None
        try:return _refresh(settings)
        finally:fcntl.flock(stream,fcntl.LOCK_UN)


def _refresh(settings):
    """Reobserve a fixed bundle and the actual SQL publication, without running ETL."""
    root=settings.exports;path=root/"metadata.bundle.json"
    raw=path.read_bytes()
    if len(raw)>32*1024*1024:raise ValueError("Metadata bundle exceeds the delivery limit")
    value=json.loads(raw)
    import hashlib
    old_receipt=json.loads((root/"metadata.receipt.json").read_text())
    actual_digest=hashlib.sha256(raw).hexdigest()
    if old_receipt.get("artifacts",{}).get(path.name)!=actual_digest:
        raise RuntimeError("The current metadata bytes differ from the last admitted publication")
    for entry in value["components"]:
        for record in entry["artifacts"].values():
            if hashlib.sha256(record["text"].encode()).hexdigest()!=record["sha256"]:
                raise RuntimeError("An embedded metadata artifact failed its integrity check")
    component=next(item for item in value["components"] if item["id"]=="transfers")
    transfers=json.loads(component["artifacts"]["location"]["text"])
    with database.connect(settings,"gold") as db,db.cursor() as cur:
        cur.execute("SELECT publication_id FROM exposure_schema.v_publication")
        current=cur.fetchone()[0]
    if transfers["snapshot_id"]!=current:
        raise RuntimeError("Business metadata does not match the currently published SQL generation")
    now=datetime.now().astimezone()
    receipt={"schema_version":1,"head_checked_at":now.isoformat(),
        "expires_at":(now+timedelta(seconds=900)).isoformat(),
        "artifacts":{path.name:actual_digest}}
    with tempfile.NamedTemporaryFile(mode="w",dir=root,prefix=".metadata-refresh-",delete=False) as stream:
        temporary=Path(stream.name)
        try:
            stream.write(canonical(receipt));stream.flush()
            temporary.replace(root/"metadata.receipt.json")
        finally:temporary.unlink(missing_ok=True)
    return receipt
