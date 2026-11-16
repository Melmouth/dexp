"""Operator-only acceptance answers observed from the real published databases."""
from datetime import date, datetime
from decimal import Decimal
import json
from pathlib import Path

from .. import database
from ..settings import canonical, fingerprint


def _json(value):
    if isinstance(value,(date,datetime)):return value.isoformat()
    if isinstance(value,Decimal):return str(value)
    raise TypeError(type(value).__name__)


def rows(settings,query,parameters=()):
    with database.connect(settings,"gold") as db,db.cursor() as cur:
        cur.execute(query,parameters)
        columns=[item.name for item in cur.description]
        return [dict(zip(columns,row)) for row in cur.fetchall()]


def export(settings,output=None):
    publication=rows(settings,"SELECT * FROM exposure_schema.v_publication")[0]
    answers={}
    for month,start,end in (("2026-02","2026-02-01","2026-03-01"),("2026-05","2026-05-01","2026-06-01")):
        answers[month]={
            "invoices":rows(settings,"""SELECT count(*) AS invoice_lines,count(DISTINCT invoice_id) AS invoices,
              sum(net_amount_eur) AS known_net_spend_eur,count(*) FILTER(WHERE NOT consolidated AND net_amount<>0) AS excluded_fx_lines
              FROM pbi_schema.f_invoice_item WHERE posting_date>=%s AND posting_date<%s""",(start,end)),
            "by_organisation":rows(settings,"""SELECT organisation_id,organisation_name,count(*) AS invoice_lines,
              sum(net_amount_eur) AS known_net_spend_eur,
              count(*) FILTER(WHERE NOT consolidated AND net_amount<>0) AS excluded_fx_lines FROM pbi_schema.f_invoice_item
              WHERE posting_date>=%s AND posting_date<%s GROUP BY 1,2 ORDER BY 1""",(start,end)),
            "cost_allocations":rows(settings,"""SELECT cost_center_id,cost_center_name,sum(net_amount_eur) AS known_net_spend_eur
              FROM pbi_schema.f_spend_allocation WHERE posting_date>=%s AND posting_date<%s GROUP BY 1,2 ORDER BY 1""",(start,end)),
            "contract_coverage":rows(settings,"""SELECT coverage_status,count(*) AS allocation_rows,sum(net_amount_eur) AS known_net_amount_eur
              FROM pbi_schema.f_contract_coverage_allocation WHERE posting_date>=%s AND posting_date<%s
              AND document_type='invoice' AND net_amount>0 GROUP BY 1 ORDER BY 1""",(start,end)),
            "buyer_allocation":rows(settings,"""SELECT u.user_id,u.name,u.upn,count(DISTINCT p.purchase_order_id) AS purchase_orders,
              sum(a.invoice_amount*f.exchange_rate) AS known_allocated_invoice_eur
              FROM pbi_schema.invoice_order_allocation a JOIN pbi_schema.f_invoice_item f USING(invoice_item_id)
              JOIN pbi_schema.f_purchase_order_item p USING(purchase_order_item_id)
              JOIN pbi_schema.d_user u ON u.user_id=p.user_id AND u.organisation_id=p.organisation_id
                AND p.ordered_at>=u._record_start_date AND (u._record_end_date IS NULL OR p.ordered_at<u._record_end_date)
              WHERE f.posting_date>=%s AND f.posting_date<%s GROUP BY 1,2,3 ORDER BY 1""",(start,end)),
            "open_orders_at_close":rows(settings,"""SELECT snapshot_date,sum(remaining_net_amount_eur) AS known_remaining_net_eur,
              count(*) FILTER(WHERE NOT consolidated AND remaining_net_amount<>0) AS excluded_fx_rows
              FROM pbi_schema.f_open_purchase_order_daily WHERE snapshot_date=(SELECT max(snapshot_date)
              FROM pbi_schema.f_open_purchase_order_daily WHERE snapshot_date<%s::date) GROUP BY 1""",(end,)),
            "payables_at_close":rows(settings,"""SELECT snapshot_date,aging_bucket,sum(balance_amount_eur) AS known_balance_eur,
              count(*) FILTER(WHERE NOT consolidated AND balance_amount<>0) AS excluded_fx_rows
              FROM pbi_schema.f_invoice_balance_daily WHERE snapshot_date=(SELECT max(snapshot_date)
              FROM pbi_schema.f_invoice_balance_daily WHERE snapshot_date<%s::date) GROUP BY 1,2 ORDER BY 2""",(end,)),
        }
    answers["C1_may_net_spend_eur"]={"definition":"Posting date in May 2026; net amounts before tax, credits retain their sign; missing FX explicitly excluded",
        "totals":answers["2026-05"]["invoices"],"by_organisation":answers["2026-05"]["by_organisation"]}
    answers["temporal_join_risk"]=rows(settings,"""SELECT
      (SELECT count(*) FROM pbi_schema.f_invoice_item f JOIN pbi_schema.d_supplier s ON s.supplier_id=f.supplier_id) AS naive_rows,
      (SELECT count(*) FROM pbi_schema.f_invoice_item f JOIN pbi_schema.d_supplier s
         ON s.supplier_id=f.supplier_id AND s.organisation_id=f.organisation_id
         AND f.posting_date>=s._record_start_date AND (s._record_end_date IS NULL OR f.posting_date<s._record_end_date)) AS scoped_temporal_rows,
      (SELECT count(*) FROM pbi_schema.f_invoice_item) AS actual_invoice_rows""")
    answers["C2_active_contracts_february_by_buyer"]=rows(settings,"""WITH active AS (
        SELECT DISTINCT contract_id,contract_version_id FROM pbi_schema.d_contract
        WHERE coalesce(valid_from,'-infinity'::date)<='2026-02-28'::date
          AND coalesce(valid_to,'infinity'::date)>='2026-02-01'::date
          AND _record_start_date<'2026-03-01'::date
          AND (_record_end_date IS NULL OR _record_end_date>'2026-02-01'::date)
      ), assignments AS (
        SELECT DISTINCT a.contract_id,p.user_id
        FROM active a JOIN integration.contract_item ci ON ci.contract_version_id=a.contract_version_id
        JOIN pbi_schema.f_purchase_order_item p ON p.contract_item_id=ci.contract_item_id
        WHERE p.ordered_at<'2026-03-01'::date
      ) SELECT u.user_id,u.name,u.upn,count(DISTINCT a.contract_id) AS active_contracts
      FROM assignments a JOIN pbi_schema.d_user u ON u.user_id=a.user_id
      WHERE u._record_start_date<'2026-03-01'::date AND (u._record_end_date IS NULL OR u._record_end_date>'2026-02-01'::date)
      GROUP BY 1,2,3 ORDER BY active_contracts DESC,u.user_id""")
    answers["C2_active_contracts_without_buyer"]=rows(settings,"""WITH active AS (
        SELECT DISTINCT contract_id,contract_version_id FROM pbi_schema.d_contract
        WHERE coalesce(valid_from,'-infinity'::date)<='2026-02-28'::date
          AND coalesce(valid_to,'infinity'::date)>='2026-02-01'::date
          AND _record_start_date<'2026-03-01'::date
          AND (_record_end_date IS NULL OR _record_end_date>'2026-02-01'::date)
      ) SELECT a.contract_id FROM (SELECT DISTINCT contract_id FROM active) a WHERE NOT EXISTS (
        SELECT 1 FROM active av JOIN integration.contract_item ci ON ci.contract_version_id=av.contract_version_id
        JOIN pbi_schema.f_purchase_order_item p ON p.contract_item_id=ci.contract_item_id
        WHERE av.contract_id=a.contract_id AND p.ordered_at<'2026-03-01'::date
      ) ORDER BY 1""")
    answers["C3_overdue_open_balances_october"]=rows(settings,"""SELECT organisation_id,organisation_name,
      supplier_id,supplier_name,aging_bucket,count(DISTINCT invoice_id) AS invoices,
      sum(balance_amount_eur) AS known_open_balance_eur_including_tax,
      count(*) FILTER(WHERE NOT consolidated) AS excluded_fx_invoices
      FROM pbi_schema.f_invoice_balance_daily WHERE snapshot_date='2026-10-31'::date
      AND balance_amount>0 AND overdue_days>0 GROUP BY 1,2,3,4,5
      ORDER BY known_open_balance_eur_including_tax DESC NULLS LAST,organisation_id,supplier_id,aging_bucket""")
    answers["multi_order_invoices"]=rows(settings,"""SELECT invoice_item_id,count(DISTINCT purchase_order_item_id) AS order_items,
      sum(invoice_amount) AS allocated_invoice_amount FROM pbi_schema.invoice_order_allocation
      GROUP BY 1 HAVING count(DISTINCT purchase_order_item_id)>1 ORDER BY 1""")
    answers["multi_invoice_orders"]=rows(settings,"""SELECT purchase_order_item_id,count(DISTINCT invoice_item_id) AS invoice_items,
      sum(invoice_amount) AS allocated_invoice_amount FROM pbi_schema.invoice_order_allocation
      GROUP BY 1 HAVING count(DISTINCT invoice_item_id)>1 ORDER BY 1""")
    answers["supplier_history"]=rows(settings,"""SELECT supplier_id,name,risk,organisation_id,
      _record_start_date,_record_end_date FROM pbi_schema.d_supplier WHERE supplier_id IN
      (SELECT supplier_id FROM pbi_schema.d_supplier GROUP BY supplier_id HAVING count(*)>1)
      ORDER BY supplier_id,_record_start_date""")
    counts={}
    for name,schemas in database.READ_SCHEMAS.items():
        for schema in schemas:
            for table in database.tables(settings,name,schema):
                counts[f"{name}.{schema}.{table}"]=database.table_fingerprint(settings,name,schema,table)
    payload={"scope":"Private operator oracle; never expose to a model, connector, prompt or business document root",
        "publication":publication,"answers":answers,"table_counts_and_analytical_hashes":counts,
        "calendar":settings.identity,"executed_queries":"Actual read-only SQL against the published physical databases"}
    path=Path(output) if output else settings.state/"oracles/answers.json"
    path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    path.write_text(json.dumps(payload,sort_keys=True,ensure_ascii=False,indent=2,default=_json));path.chmod(0o600)
    return {"path":str(path),"publication_id":publication["publication_id"],"months":["2026-02","2026-05"],"sha256":fingerprint(json.loads(path.read_text()))}
