"""Operator-only complete scan of the public delivery and reader-visible records."""
import hashlib
import json
from pathlib import Path
import re

from psycopg2 import sql

from .. import database, telemetry

# A standalone word 'turn' is forbidden; legitimate 'return' is not.
FORBIDDEN = re.compile(r"simulation|sandbox|synthetic|synthétique|generator|générateur|_truth|(?<![a-z])(?:seed|oracle|turn)(?![a-z])",re.IGNORECASE)


def inspect_text(value):
    return sorted(set(match.group(0).lower() for match in FORBIDDEN.finditer(str(value))))


def scan(settings, output=None):
    counts={"bundle_bytes":0,"relations":0,"columns":0,"comments":0,"rows":0}
    findings=[];total_findings=0
    def inspect(value, location):
        nonlocal total_findings
        terms=inspect_text(value)
        if terms:
            total_findings+=1
            if len(findings)<100:findings.append({"location":location,"terms":terms})
    bundle=(settings.exports/"metadata.bundle.json").read_bytes()
    counts["bundle_bytes"]=len(bundle)
    inspect(bundle.decode(),"metadata.bundle.json (all keys, embedded dbt compiled SQL and Power BI definitions)")
    for name, schemas in database.READ_SCHEMAS.items():
        with database.connect(settings,name) as db:
            for schema in schemas:
                with db.cursor() as cur:
                    cur.execute("""SELECT c.relname,obj_description(c.oid,'pg_class')
                      FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                      WHERE n.nspname=%s AND c.relkind IN('r','v','m','p') ORDER BY 1""",(schema,))
                    relations=cur.fetchall()
                for table,comment in relations:
                    location=f"{name}.{schema}.{table}"
                    counts["relations"]+=1;inspect(location,location+" name")
                    if comment:counts["comments"]+=1;inspect(comment,location+" comment")
                    with db.cursor() as cur:
                        cur.execute("""SELECT a.attname,col_description(c.oid,a.attnum)
                          FROM pg_attribute a JOIN pg_class c ON a.attrelid=c.oid
                          JOIN pg_namespace n ON n.oid=c.relnamespace
                          WHERE n.nspname=%s AND c.relname=%s AND a.attnum>0 AND NOT a.attisdropped
                          ORDER BY a.attnum""",(schema,table))
                        for column,description in cur.fetchall():
                            counts["columns"]+=1;inspect(column,location+"."+column+" name")
                            if description:counts["comments"]+=1;inspect(description,location+"."+column+" comment")
                    with db.cursor(name="visible_scan") as cur:
                        cur.itersize=2000
                        cur.execute(sql.SQL("SELECT row_to_json(t)::text FROM {}.{} t").format(sql.Identifier(schema),sql.Identifier(table)))
                        for index,(record,) in enumerate(cur,1):
                            counts["rows"]+=1;inspect(record,location+f" row {index}")
    report={"status":"passed" if total_findings==0 else "failed","observed_at":telemetry.now(),
        "bundle_sha256":hashlib.sha256(bundle).hexdigest(),"counts":counts,
        "findings_count":total_findings,"findings":findings,
        "scope":"All bundle bytes including embedded compiled SQL and DAX; all reader-visible names, comments and every row value",
        "word_boundary_rule":"turn is a standalone term; return is legitimate",
        "private_controls":"Generator, API authentication and operator SQLite are not model sources"}
    path=Path(output) if output else settings.state/"oracles/visible-scan.json"
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    path.write_text(json.dumps(report,ensure_ascii=False,sort_keys=True,indent=2));path.chmod(0o600)
    if total_findings:raise RuntimeError(f"Public delivery contains forbidden private-context terms; operator report {path}")
    return {"path":str(path),"status":report["status"],"counts":counts,"bundle_sha256":report["bundle_sha256"]}
