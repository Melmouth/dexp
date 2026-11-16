CREATE OR REPLACE VIEW exposure_schema.v_spend_monthly AS
 select date_trunc('month',posting_date)::date as month,organisation_id,supplier_id,category_id,
 sum(net_amount_eur) as net_amount_eur,count(*) filter(where not consolidated) as unconsolidated_lines
 from pbi_schema.f_invoice_item group by 1,2,3,4;
CREATE OR REPLACE VIEW exposure_schema.v_supplier_performance AS
 select p.supplier_id,p.organisation_id,count(*) as order_lines,
 sum(p.net_amount_eur) as ordered_net_eur,sum(coalesce(r.received_net_eur,0)) as received_net_eur
 from pbi_schema.f_purchase_order_item p left join
 (select purchase_order_item_id,sum(accepted_net_amount_eur) as received_net_eur from pbi_schema.f_goods_receipt_item group by 1) r using(purchase_order_item_id)
 group by 1,2;
CREATE OR REPLACE VIEW exposure_schema.v_contract_coverage AS
 select organisation_id,supplier_id,
 sum(net_amount_eur) filter(where coverage_status='under_contract') as under_contract_eur,
 sum(net_amount_eur) filter(where coverage_status='off_contract') as off_contract_eur,
 sum(net_amount_eur) filter(where coverage_status='unresolved') as unresolved_eur,
 sum(net_amount_eur) filter(where coverage_status='under_contract')/nullif(sum(net_amount_eur),0) as coverage_rate
 from pbi_schema.f_contract_coverage_allocation where document_type='invoice' and net_amount>0 group by 1,2;
CREATE OR REPLACE VIEW exposure_schema.v_invoice_matching AS
 select p.purchase_order_item_id,p.organisation_id,p.supplier_id,p.net_amount as ordered_net_amount,
 coalesce(r.received_quantity,0) as received_quantity,coalesce(i.invoiced_quantity,0) as invoiced_quantity,
 coalesce(i.invoice_amount,0) as invoiced_net_amount,
 coalesce(i.invoiced_quantity,0)-coalesce(r.received_quantity,0) as quantity_difference
 from pbi_schema.f_purchase_order_item p left join
 (select purchase_order_item_id,sum(accepted_quantity) as received_quantity from pbi_schema.f_goods_receipt_item group by 1) r using(purchase_order_item_id)
 left join (select purchase_order_item_id,sum(quantity) as invoiced_quantity,sum(order_amount) as invoice_amount from pbi_schema.invoice_order_allocation group by 1) i using(purchase_order_item_id);
CREATE OR REPLACE VIEW exposure_schema.v_accounts_payable_aging AS
 select snapshot_date,organisation_id,supplier_id,aging_bucket,sum(balance_amount_eur) as balance_amount_eur,
 count(*) filter(where not consolidated) as unconsolidated_documents
 from pbi_schema.f_invoice_balance_daily
 where snapshot_date=(select max(snapshot_date) from pbi_schema.f_invoice_balance_daily) group by 1,2,3,4;
