"""Three real PostgreSQL databases and explicit, recorded ETL copies."""
from contextlib import contextmanager
import hashlib
import os
import tempfile

import psycopg2
from psycopg2 import sql
from psycopg2.extras import Json, execute_values

from .settings import DATABASES, fingerprint
from . import telemetry

RAW_DDL = """(
 raw_record_id bigint PRIMARY KEY, batch_id text NOT NULL, event_id text NOT NULL,
 source text NOT NULL, entity_type text NOT NULL, entity_id text NOT NULL,
 effective_at timestamptz NOT NULL, published_at timestamptz NOT NULL,
 payload jsonb NOT NULL, collected_at timestamptz NOT NULL)"""
READ_SCHEMAS = {"bronze": ("bronze",), "silver": ("landing", "staging", "silver"),
                "gold": ("integration", "gold_build", "pbi_schema", "exposure_schema")}
BUILD_SCHEMAS = {"bronze": ("bronze",), "silver": ("landing", "staging", "silver"),
                "gold": ("integration", "gold_build", "pbi_schema", "exposure_schema")}
FACT_KEYS = {
 "f_purchase_order_item":"purchase_order_item_id", "f_invoice_item":"invoice_item_id",
 "f_spend_allocation":"spend_allocation_id", "f_goods_receipt_item":"goods_receipt_item_id",
 "f_payment_allocation":"payment_allocation_id", "f_open_purchase_order_daily":"open_purchase_order_daily_id",
 "f_invoice_balance_daily":"invoice_balance_daily_id", "f_contract_coverage_allocation":"coverage_allocation_id",
}


@contextmanager
def connect(settings, database):
    if database not in DATABASES or not settings.dsns[database]:
        raise ValueError("Three explicit database DSNs are required")
    db=psycopg2.connect(settings.dsns[database],connect_timeout=10,
                        options="-c timezone=UTC -c jit=off")
    try:
        with db:
            yield db
    finally:
        db.close()


def bootstrap(settings):
    observed=[]
    for name in DATABASES:
        with connect(settings,name) as db,db.cursor() as cur:
            cur.execute("SELECT current_database(),inet_server_addr()::text,inet_server_port()")
            observed.append(cur.fetchone())
            if observed[-1][0]!=name:
                raise ValueError("Each DSN must select its separately named database")
            for schema in BUILD_SCHEMAS[name]:
                cur.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(schema)))
            cur.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
            cur.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(name)))
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname='dx_reader'")
            password=os.environ.get(f"DEMO_{name.upper()}_READER_PASSWORD")
            local_trust=os.environ.get("DEMO_ALLOW_LOCAL_TRUST")=="1"
            if not password and not local_trust:
                raise ValueError("Reader passwords must be supplied through private operator environment")
            if not cur.fetchone():
                cur.execute("CREATE ROLE dx_reader LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS")
            if password:
                cur.execute("ALTER ROLE dx_reader PASSWORD %s",(password,))
            cur.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO dx_reader").format(sql.Identifier(name)))
            for schema in READ_SCHEMAS[name]:
                cur.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO dx_reader").format(sql.Identifier(schema)))
                cur.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA {} TO dx_reader").format(sql.Identifier(schema)))
                cur.execute(sql.SQL("ALTER DEFAULT PRIVILEGES IN SCHEMA {} GRANT SELECT ON TABLES TO dx_reader").format(sql.Identifier(schema)))
            if name=="bronze":
                cur.execute("CREATE TABLE IF NOT EXISTS bronze.raw_api_record "+RAW_DDL)
                cur.execute("CREATE INDEX IF NOT EXISTS raw_event_identity ON bronze.raw_api_record(source,event_id)")
            if name=="silver":
                cur.execute("CREATE TABLE IF NOT EXISTS landing.raw_api_record "+RAW_DDL)
    if len({row[0] for row in observed})!=3:
        raise ValueError("Three physical databases are required, not three schemas in one database")


def ingest(settings, source, records, clock):
    rows=[]
    for event in records:
        if event["source"]!=source:
            raise ValueError("The source page contains another source's records")
        rows.append((event["delivery_cursor"],fingerprint([source,event["delivery_cursor"]]),
                     event["event_id"],source,event["entity_type"],event["entity_id"],event["effective_at"],
                     event["published_at"],Json(event["payload"]),clock))
    if not rows:return 0
    with connect(settings,"bronze") as db,db.cursor() as cur:
        execute_values(cur,"INSERT INTO bronze.raw_api_record VALUES %s ON CONFLICT(raw_record_id) DO NOTHING",rows,page_size=500)
    return len(rows)


def tables(settings,database,schema):
    with connect(settings,database) as db,db.cursor() as cur:
        cur.execute("SELECT tablename FROM pg_tables WHERE schemaname=%s ORDER BY tablename",(schema,))
        return [row[0] for row in cur.fetchall()]


def copy_table(settings,source_db,source_schema,table,target_db,target_schema):
    """A real COPY between two connections; receipt fingerprints both populations."""
    timer=telemetry.start()
    with connect(settings,source_db) as source,source.cursor() as src:
        src.execute("""SELECT attname,format_type(atttypid,atttypmod),attnotnull
          FROM pg_attribute WHERE attrelid=%s::regclass AND attnum>0 AND NOT attisdropped ORDER BY attnum""",
          (source_schema+"."+table,))
        columns=src.fetchall()
        if not columns:raise ValueError("Cannot transfer an absent relation")
        definition=sql.SQL(",").join(sql.SQL("{} {}{}").format(sql.Identifier(name),sql.SQL(kind),
            sql.SQL(" NOT NULL" if required else "")) for name,kind,required in columns)
        # This temporary file is operator-private and is removed even after failed copies.
        with tempfile.TemporaryFile(mode="w+",encoding="utf-8") as stream:
            src.copy_expert(sql.SQL("COPY {}.{} TO STDOUT WITH(FORMAT CSV)").format(
                sql.Identifier(source_schema),sql.Identifier(table)).as_string(source),stream)
            stream.seek(0)
            with connect(settings,target_db) as target,target.cursor() as dst:
                dst.execute(sql.SQL("CREATE TABLE IF NOT EXISTS {}.{} ({})").format(
                    sql.Identifier(target_schema),sql.Identifier(table),definition))
                dst.execute(sql.SQL("TRUNCATE {}.{}").format(sql.Identifier(target_schema),sql.Identifier(table)))
                dst.copy_expert(sql.SQL("COPY {}.{} FROM STDIN WITH(FORMAT CSV)").format(
                    sql.Identifier(target_schema),sql.Identifier(table)).as_string(target),stream)
                if target_db=="gold" and target_schema=="integration" and table=="exchange_rate":
                    dst.execute("CREATE INDEX IF NOT EXISTS ix_rate_date_currency ON integration.exchange_rate(rate_date,from_currency,to_currency,rate_type) INCLUDE(rate)")
                dst.execute(sql.SQL("ANALYZE {}.{}").format(sql.Identifier(target_schema),sql.Identifier(table)))
    before_full=table_fingerprint(settings,source_db,source_schema,table,normalize=False)
    after_full=table_fingerprint(settings,target_db,target_schema,table,normalize=False)
    if before_full!=after_full:
        raise RuntimeError("The real ETL copy does not match its observed source")
    before=table_fingerprint(settings,source_db,source_schema,table)
    return {"source":f"data://{source_db}/{source_schema}/{table}",
            "target":f"data://{target_db}/{target_schema}/{table}",**before,
            "transport_sha256":before_full["sha256"],"started_at":timer[0],"finished_at":telemetry.finish(timer)}


def table_fingerprint(settings,database,schema,table,*,normalize=True):
    digest=hashlib.sha256();count=0
    with connect(settings,database) as db,db.cursor() as cur:
        value=sql.SQL("(to_jsonb(t)-ARRAY['collected_at','recorded_at'])::text") if normalize else sql.SQL("to_jsonb(t)::text")
        cur.execute(sql.SQL("SELECT {value} AS document FROM {schema}.{table} t ORDER BY ({value}) COLLATE \"C\"").format(
            value=value,schema=sql.Identifier(schema),table=sql.Identifier(table)))
        while True:
            rows=cur.fetchmany(1000)
            if not rows:break
            for row in rows:
                digest.update(row[0].encode());digest.update(b"\n");count+=1
    return {"rows":count,"sha256":digest.hexdigest(),
            "excluded_execution_columns":["collected_at","recorded_at"] if normalize else []}


def primary_key(name,columns):
    if name in FACT_KEYS:return FACT_KEYS[name]
    if name=="d_contract":return "contract_version_sk"
    if name=="d_exchange_rate":return "exchange_rate_id"
    if name=="d_date":return "date_id"
    if name in ("d_currency","d_country","d_region","d_unit"):return name[2:]+"_code"
    if name.startswith("d_") and name[2:]+"_sk" in columns:return name[2:]+"_sk"
    if name=="security_organisation_access":return "security_organisation_access_id"
    if name+"_id" in columns:return name+"_id"
    return None


def gold_foreign_keys(columns):
    targets={primary_key(name,cols):(name,primary_key(name,cols)) for name,cols in columns.items() if name.startswith("d_")}
    targets.update({"buyer_organisation_sk":("d_organisation","organisation_sk"),
        "parent_organisation_sk":("d_organisation","organisation_sk"),
        "parent_category_sk":("d_product_category","product_category_sk"),
        "category_sk":("d_product_category","product_category_sk")})
    for name,fields in columns.items():
        for field in fields:
            if field in targets and targets[field]!=(name,field):
                yield name,field,*targets[field]


def reset(settings):
    for name in DATABASES:
        with connect(settings,name) as db,db.cursor() as cur:
            for schema in reversed(BUILD_SCHEMAS[name]):
                cur.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))
