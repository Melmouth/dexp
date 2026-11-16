with findings as (
 select 'DQ01'::text as rule_code,'error'::text as severity,'invoice_item'::text as entity_type,l.invoice_item_id as entity_id,l.raw_record_id,'Facture absente ou référentiel obligatoire non résolu à la date métier'::text as message
 from {{ source('silver', 'invoice_item') }} l left join {{ source('silver', 'invoice') }} h using(invoice_id)
 where h.invoice_id is null or not exists(select 1 from {{ source('silver', 'd_supplier') }} s where s.supplier_id=h.supplier_id and h.posting_date>=s._record_start_date and (s._record_end_date is null or h.posting_date<s._record_end_date))
 or not exists(select 1 from {{ source('silver', 'd_organisation') }} o where o.organisation_id=h.organisation_id and h.posting_date>=o._record_start_date and (o._record_end_date is null or h.posting_date<o._record_end_date))
 union all
 select 'DQ01','error','invoice',i.invoice_id,i.raw_record_id,'Devise inconnue, compte hors filiale ou société absente' from {{ source('silver', 'invoice') }} i where not exists(select 1 from {{ source('silver', 'd_currency') }} c where c.currency_code=i.currency_code) or not exists(select 1 from {{ source('silver', 'd_supplier') }} s join {{ source('silver', 'd_company') }} c on c.company_sk=s.company_sk where s.supplier_id=i.supplier_id and s.organisation_id=i.organisation_id and i.posting_date>=s._record_start_date and (s._record_end_date is null or i.posting_date<s._record_end_date))
 union all
 select 'DQ01','error','purchase_order',h.purchase_order_id,h.raw_record_id,'Acheteur obligatoire absent, supprimé ou non résolu à la date de commande' from {{ source('silver', 'purchase_order') }} h where not exists(select 1 from {{ source('silver', 'd_user') }} b where b.user_id=h.user_id and h.ordered_at>=b._record_start_date and (b._record_end_date is null or h.ordered_at<b._record_end_date) and not b.is_deleted)
 union all
 select 'DQ06','error','invoice_item',invoice_item_id,raw_record_id,'HT + taxe ne correspond pas au TTC' from {{ source('silver', 'invoice_item') }} where abs(net_amount+tax_amount-gross_amount)>0.01 or net_amount is null or tax_amount is null or gross_amount is null
 union all
 select 'DQ06','error','invoice_item',l.invoice_item_id,l.raw_record_id,'Signe incompatible avec le type facture ou avoir' from {{ source('silver', 'invoice_item') }} l join {{ source('silver', 'invoice') }} i using(invoice_id) where (i.document_type='credit_note' and l.gross_amount>0) or (i.document_type='invoice' and l.gross_amount<0)
 union all
 select 'DQ07','error','invoice_item',l.invoice_item_id,l.raw_record_id,'Imputations non équilibrées : somme HT ou parts incorrectes' from {{ source('silver', 'invoice_item') }} l join {{ source('silver', 'invoice_accounting_allocation') }} a using(invoice_item_id) group by l.invoice_item_id,l.raw_record_id,l.net_amount having abs(sum(a.share)-1)>0.000001 or abs(sum(a.net_amount)-l.net_amount)>0.01 or min(a.share)<0 or max(a.share)>1 or count(a.share)<>count(*)
 union all
 select 'DQ07','error','invoice_accounting_allocation',a.invoice_accounting_allocation_id,a.raw_record_id,'Centre de coûts absent ou appartenant à une autre organisation' from {{ source('silver', 'invoice_accounting_allocation') }} a join {{ source('silver', 'invoice_item') }} l using(invoice_item_id) join {{ source('silver', 'invoice') }} i using(invoice_id)
 where not exists(select 1 from {{ source('silver', 'd_cost_center') }} c where c.cost_center_id=a.cost_center_id and c.organisation_id=i.organisation_id and i.posting_date>=c._record_start_date and (c._record_end_date is null or i.posting_date<c._record_end_date))
 union all
 select 'DQ08','warning','goods_receipt_item',l.goods_receipt_item_id,l.raw_record_id,'Réception en quarantaine : ligne commandée absente' from {{ source('silver', 'goods_receipt_item') }} l left join {{ source('silver', 'purchase_order_item') }} p using(purchase_order_item_id) where p.purchase_order_item_id is null
 union all
 select 'DQ08','error','goods_receipt_item',l.goods_receipt_item_id,l.raw_record_id,'Unité ou quantité reçue incohérente' from {{ source('silver', 'goods_receipt_item') }} l join {{ source('silver', 'purchase_order_item') }} p using(purchase_order_item_id) where l.unit_code<>p.unit_code or abs(l.quantity-l.accepted_quantity-l.rejected_quantity)>0.000001
 union all
 select 'DQ08','warning','invoice_order_allocation',a.invoice_order_allocation_id,a.raw_record_id,'Rapprochement en attente : ligne commandée absente' from {{ source('silver', 'invoice_order_allocation') }} a left join {{ source('silver', 'purchase_order_item') }} p using(purchase_order_item_id) where p.purchase_order_item_id is null
 union all
 select 'DQ08','error','invoice_item',l.invoice_item_id,l.raw_record_id,'Allocations supérieures au montant de la ligne facturée' from {{ source('silver', 'invoice_item') }} l join {{ source('silver', 'invoice_order_allocation') }} a using(invoice_item_id) group by l.invoice_item_id,l.raw_record_id,l.net_amount having abs(sum(a.invoice_amount))>abs(l.net_amount)+0.01
 union all
 select 'DQ08','warning','purchase_order_item',p.purchase_order_item_id,p.raw_record_id,'Surlivraison : quantités reçues supérieures au disponible' from {{ source('silver', 'purchase_order_item') }} p join {{ source('silver', 'goods_receipt_item') }} r using(purchase_order_item_id) group by p.purchase_order_item_id,p.raw_record_id,p.quantity,p.cancelled_quantity having sum(r.accepted_quantity)>p.quantity-p.cancelled_quantity+0.000001
 union all
 select 'DQ07','error','invoice_item',l.invoice_item_id,l.raw_record_id,'Imputations absentes pour la ligne comptabilisée' from {{ source('silver', 'invoice_item') }} l where not exists(select 1 from {{ source('silver', 'invoice_accounting_allocation') }} a where a.invoice_item_id=l.invoice_item_id)
 union all
 select 'DQ08','error','invoice_receipt_allocation',a.invoice_receipt_allocation_id,a.raw_record_id,'Rapprochement réception invalide : cible, unité, commande ou quantité' from {{ source('silver', 'invoice_receipt_allocation') }} a
 left join {{ source('silver', 'goods_receipt_item') }} r using(goods_receipt_item_id)
 left join {{ source('silver', 'invoice_item') }} i using(invoice_item_id)
 where r.goods_receipt_item_id is null or i.invoice_item_id is null or r.unit_code<>i.unit_code
 or not exists(select 1 from {{ source('silver', 'invoice_order_allocation') }} o where o.invoice_item_id=a.invoice_item_id and o.purchase_order_item_id=r.purchase_order_item_id)
 or abs((select sum(z.quantity) from {{ source('silver', 'invoice_receipt_allocation') }} z where z.goods_receipt_item_id=a.goods_receipt_item_id))>abs(r.accepted_quantity)+0.000001
 or abs((select sum(z.amount) from {{ source('silver', 'invoice_receipt_allocation') }} z where z.invoice_item_id=a.invoice_item_id))>abs(i.net_amount)+0.01
 union all
 select 'DQ08','error','purchase_order_item',p.purchase_order_item_id,p.raw_record_id,'Rapprochement commandes au-delà des quantités ou montants disponibles' from {{ source('silver', 'purchase_order_item') }} p
 join {{ source('silver', 'invoice_order_allocation') }} a using(purchase_order_item_id)
 group by p.purchase_order_item_id,p.raw_record_id,p.quantity,p.cancelled_quantity,p.net_amount
 having abs(sum(a.quantity))>abs(p.quantity-p.cancelled_quantity)+0.000001 or abs(sum(a.order_amount))>abs(p.net_amount)+0.01
 union all
 select 'DQ09','error','payment',p.payment_id,p.raw_record_id,'Paiement affecté au-delà du montant disponible' from {{ source('silver', 'payment') }} p join {{ source('silver', 'payment_invoice_allocation') }} a using(payment_id) group by p.payment_id,p.raw_record_id,p.amount having abs(sum(a.payment_amount))>abs(p.amount)+0.01
 union all
 select 'DQ09','error','credit_note_allocation',a.credit_note_allocation_id,a.raw_record_id,'Avoir affecté absent ou dépassé' from {{ source('silver', 'credit_note_allocation') }} a left join (select invoice_id,sum(gross_amount) amount from {{ source('silver', 'invoice_item') }} group by invoice_id) c on c.invoice_id=a.credit_invoice_id where c.invoice_id is null or abs((select sum(x.amount) from {{ source('silver', 'credit_note_allocation') }} x where x.credit_invoice_id=a.credit_invoice_id))>abs(c.amount)+0.01
 union all
 select 'DQ09','error','payment_invoice_allocation',a.payment_invoice_allocation_id,a.raw_record_id,'Affectation de paiement invalide : cible, bénéficiaire ou limite' from {{ source('silver', 'payment_invoice_allocation') }} a where not exists(select 1 from {{ ref('f_payment_allocation') }} f where f.payment_allocation_id=a.payment_invoice_allocation_id)
 union all
 select 'DQ10','error','invoice',i.invoice_id,i.raw_record_id,'Consolidation bloquée : taux exact absent, non positif ou ambigu' from {{ source('silver', 'invoice') }} i where currency_code<>'EUR' and (select count(*) from {{ source('silver', 'exchange_rate') }} r where r.rate_date=i.posting_date and r.from_currency=i.currency_code and r.to_currency='EUR' and r.rate_type='daily' and r.rate>0)<>1
 union all
 select 'DQ10','error','exchange_rate',exchange_rate_id,raw_record_id,'Taux non positif' from {{ source('silver', 'exchange_rate') }} where rate is null or rate<=0
 union all
 select 'DQ10','error','purchase_order_item',purchase_order_item_id,raw_record_id,'Commande non consolidée : taux exact absent, non positif ou ambigu' from {{ ref('f_purchase_order_item') }} where not consolidated
 union all
 select 'DQ10','error','payment_invoice_allocation',payment_allocation_id,raw_record_id,'Paiement non consolidé : taux exact absent, non positif ou ambigu' from {{ ref('f_payment_allocation') }} where not consolidated
 union all
 select 'DQ10','error','invoice',invoice_id,null::bigint,'Solde non consolidé : taux de clôture indisponible' from {{ ref('f_invoice_balance_daily') }} where not consolidated and snapshot_date='{{ var("reporting_date","2026-01-01") }}'::date
 union all
 select 'DQ10','error','purchase_order_item',purchase_order_item_id,null::bigint,'Reste à recevoir non consolidé : taux de clôture indisponible' from {{ ref('f_open_purchase_order_daily') }} where not consolidated and snapshot_date='{{ var("reporting_date","2026-01-01") }}'::date
 union all
 select 'DQ04','error','supplier',s.supplier_id,s.raw_record_id,'Compte et établissement ne sont pas rattachés à la même société' from {{ source('silver', 'd_supplier') }} s join {{ source('silver', 'd_establishment') }} e on e.establishment_sk=s.establishment_sk where e.company_id<>s.company_id
 union all
 select 'DQ05','warning','invoice_order_allocation',c.coverage_allocation_id,c.raw_record_id,'Contrat non autorisé pour cette filiale ou ce compte' from {{ ref('f_contract_coverage_allocation') }} c where c.contract_id is not null and c.coverage_status='off_contract'
 union all
 select 'DQ12','error','security_organisation_access',a.security_organisation_access_id,a.raw_record_id,'Droit vers une organisation inconnue' from {{ source('silver', 'security_organisation_access') }} a where not exists(select 1 from {{ source('silver', 'd_organisation') }} o where o.organisation_id=a.organisation_id)
)
select md5(rule_code||':'||entity_type||':'||entity_id||':'||message) as issue_id,* from findings
