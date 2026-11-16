"""Explicit same-input index benchmark, restricted to the disposable qualifier cluster."""
import hashlib
import json
from pathlib import Path
import time

from psycopg2.extensions import parse_dsn

from .. import database
from .control import Control

INDEXES={
    'f_open_purchase_order_daily':[
        ('integration','ix_revision_entity_effective','CREATE INDEX ix_revision_entity_effective ON integration.document_revision(entity_type,entity_id,effective_at desc,raw_record_id desc)'),
        ('gold_build','ix_receipt_order_date','CREATE INDEX ix_receipt_order_date ON gold_build.f_goods_receipt_item(purchase_order_item_id,received_at) INCLUDE(accepted_quantity)'),
        ('integration','ix_rate_date_currency','CREATE INDEX ix_rate_date_currency ON integration.exchange_rate(rate_date,from_currency,to_currency,rate_type) INCLUDE(rate)')],
    'f_invoice_balance_daily':[
        ('gold_build','ix_payment_invoice_date','CREATE INDEX ix_payment_invoice_date ON gold_build.f_payment_allocation(invoice_id,allocated_at) INCLUDE(invoice_amount)'),
        ('integration','ix_credit_credit_date','CREATE INDEX ix_credit_credit_date ON integration.credit_note_allocation(credit_invoice_id,allocated_at) INCLUDE(amount)')]
}


def compare(settings):
    expected=settings.state.parent/'socket'
    if not settings.state.parent.name.startswith('data-explorer-environment-'):
        raise ValueError('Index benchmark requires its own disposable qualification cluster')
    if any(parse_dsn(dsn).get('host')!=str(expected) for dsn in settings.dsns.values()):
        raise ValueError('Index benchmark refuses external or pre-existing PostgreSQL endpoints')
    cycle=Control(settings).progress()['cycle']
    manifest=json.loads((settings.state/'builds'/f'{cycle:02d}'/'gold/manifest.json').read_text())
    report={'status':'running','scope':'Identical compiled SQL and immutable inputs in the disposable qualification cluster','models':[]}
    with database.connect(settings,'gold') as db,db.cursor() as cur:
        cur.execute("SET statement_timeout='900s'")
        for entries in INDEXES.values():
            for schema,name,_ in entries:cur.execute(f'DROP INDEX IF EXISTS {schema}.{name}')
        for name,entries in INDEXES.items():
            query=next(node['compiled_code'] for node in manifest['nodes'].values() if node.get('name')==name and node['resource_type']=='model')
            started=time.monotonic();cur.execute('CREATE TEMP TABLE old_result AS '+query);before=time.monotonic()-started
            for _,_,command in entries:cur.execute(command)
            for table in ('integration.document_revision','gold_build.f_goods_receipt_item','integration.exchange_rate','gold_build.f_payment_allocation','integration.credit_note_allocation'):
                cur.execute('ANALYZE '+table)
            started=time.monotonic();cur.execute('CREATE TEMP TABLE new_result AS '+query);after=time.monotonic()-started
            cur.execute('SELECT count(*) FROM ((TABLE old_result EXCEPT ALL TABLE new_result) UNION ALL (TABLE new_result EXCEPT ALL TABLE old_result)) difference')
            difference=cur.fetchone()[0]
            columns=[]
            for table in ('old_result','new_result'):
                cur.execute("SELECT attname,format_type(atttypid,atttypmod) FROM pg_attribute WHERE attrelid=%s::regclass AND attnum>0 ORDER BY attnum",(table,))
                columns.append(cur.fetchall())
            cur.execute('SELECT count(*) FROM old_result');count=cur.fetchone()[0]
            if difference or columns[0]!=columns[1]:raise AssertionError('Index optimization changed business results or their schema')
            report['models'].append({'name':name,'rows':count,'baseline_seconds':before,'indexed_seconds':after,
                'speedup':before/after,'differences_except_all_both_directions':difference,'same_columns_and_types':True,
                'compiled_sql_identical':True,'compiled_sql_sha256':hashlib.sha256(query.encode()).hexdigest()})
            cur.execute('DROP TABLE old_result,new_result')
    report['status']='passed'
    return report
