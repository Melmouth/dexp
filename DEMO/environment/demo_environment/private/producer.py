"""Deterministic source events. No database, clock or random global state is used here."""
from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
import hashlib
import random

from ..calendar import month_start, period_metadata, turn_for_date

SOURCES = ('erp_a', 'erp_b', 'reference', 'contracts', 'finance')
SCENARIOS = [
    {'id': 'random', 'name': 'Monde achats', 'description': 'Trois filiales, deux ERP et des cycles achats continus.', 'turns': 10, 'expected': 'Volumes et incidents déterministes pour un seed et des règles identiques.'},
    {'id': 'S01', 'name': 'Cycle partiel', 'description': 'Commande de 100 × 100 EUR, réception de 60, facture et paiement partiel.', 'turns': 3, 'expected': 'Dépense 6 000 HT ; reste à recevoir 4 000 HT ; dette 3 200 TTC.'},
    {'id': 'S02', 'name': 'Imputations 60/40', 'description': 'Même cycle, avec deux centres de coûts.', 'turns': 3, 'expected': 'Imputations 3 600 et 2 400 HT ; total 6 000.'},
    {'id': 'S03', 'name': 'Avoir affecté', 'description': 'Progression du cycle partiel avec un avoir de 1 200 TTC.', 'turns': 4, 'expected': 'Dépense nette 5 000 HT ; dette 2 000 TTC.'},
    {'id': 'S04', 'name': 'Historique tardif', 'description': 'Factures de mai et septembre reçues après un changement de risque en juillet.', 'turns': 2, 'expected': 'Les deux factures utilisent deux versions fournisseur distinctes.'},
    {'id': 'S05', 'name': 'Double collecte', 'description': 'Même lot livré deux fois puis rejouable.', 'turns': 3, 'expected': 'Le brut conserve les livraisons ; faits et montants restent uniques.'},
    {'id': 'S06', 'name': 'Plusieurs commandes', 'description': 'Une ligne facturée couvre deux lignes commandées.', 'turns': 1, 'expected': 'Deux allocations de 3 000 HT ; dépense totale 6 000.'},
    {'id': 'S07', 'name': 'Hors commande', 'description': 'Facture valide sans référence de commande.', 'turns': 1, 'expected': 'Dépense 6 000 HT ; couverture hors contrat.'},
    {'id': 'S08', 'name': 'Rachat fournisseur', 'description': 'Une société change de groupe au 1er juillet.', 'turns': 2, 'expected': 'La dépense de mai reste dans le groupe initial ; septembre utilise le nouveau groupe.'},
    {'id': 'S09', 'name': 'Taux absent', 'description': 'Une facture USD arrive sans taux de conversion.', 'turns': 1, 'expected': 'Montant local conservé ; consolidation concernée bloquée et anomalie DQ10.'},
    {'id': 'S10', 'name': 'Réception en avance', 'description': 'La réception arrive avant sa commande, disponible au tour suivant.', 'turns': 2, 'expected': 'Quarantaine au tour 1 ; résolution au tour 2.'},
    {'id': 'S11', 'name': 'Accès par filiale', 'description': 'Deux utilisateurs et deux filiales distinctes.', 'turns': 1, 'expected': 'alice@example.test : 1 000 HT ; bob@example.test : 2 000 HT.'},
]


def money(value):
    return str(Decimal(str(value)).quantize(Decimal('.01')))


def event(source, entity_type, entity_id, payload, effective_at='2026-01-01', available_turn=0, revision='1'):
    return {'event_id': f'{source}:{entity_type}:{entity_id}:{revision}', 'source': source,
            'entity_type': entity_type, 'entity_id': entity_id, 'effective_at': effective_at,
            'available_turn': available_turn, 'payload': payload}


def reference_events(full=False, start_date='2026-01-01'):
    """Reference identities are stable; fictional labels do not encode real organisations."""
    rows = []
    start=date.fromisoformat(start_date)
    contract_end=(month_start(start,24)-timedelta(days=1)).isoformat()
    def add(entity_kind, key, **data):
        rows.append(event('reference', entity_kind, key, data))
    for i in range(2):
        add('supplier_group', f'group_{i}', name=['Groupe Aurore', 'Groupe Boréal'][i])
    for i in range(3):
        add('organisation', f'org_{i}', name=['France', 'Belgique', 'Suisse'][i], kind='subsidiary', country_code=['FR','BE','CH'][i], timezone=['Europe/Paris','Europe/Brussels','Europe/Zurich'][i])
        add('cost_center', f'cc_{i}_a', name=f'Production {i+1}', organisation_id=f'org_{i}')
        add('cost_center', f'cc_{i}_b', name=f'Services {i+1}', organisation_id=f'org_{i}')
        add('user', f'user_{i}', name=['Alice','Bob','Camille'][i], organisation_id=f'org_{i}', upn=['alice@example.test','bob@example.test','camille@example.test'][i])
        add('security_organisation_access', f'access_{i}', upn=['alice@example.test','bob@example.test','camille@example.test'][i], organisation_id=f'org_{i}')
    for i in range(10):
        add('product_category', f'cat_{i}', name=['Composants','Équipements','Maintenance','Énergie','Transport','Services IT','Emballages','Fournitures','Conseil','Outillage'][i])
    for i in range(30 if full else 3):
        add('company', f'company_{i}', name=f'Société synthétique {i+1:02}', supplier_group_id=f'group_{i%2}', country_code='FR')
        for j in range(2):
            add('establishment', f'est_{i}_{j}', name=f'Atelier {i+1:02}-{j+1}', company_id=f'company_{i}',country_code='FR')
    for i in range(80 if full else 3):
        org, co = i%3, i%30 if full else i
        add('supplier', f'supplier_{i}', name=f'Compte fournisseur {i+1:02}', company_id=f'company_{co}', organisation_id=f'org_{org}', establishment_id=f'est_{co}_0', risk='Faible')
        cid=f'contract_{i}'; vid=f'cv_{i}'
        rows.extend([
            event('contracts','contract',cid,{'name':f'Accord cadre {i+1:02}'}),
            event('contracts','contract_version',vid,{'contract_id':cid,'company_id':f'company_{co}','organisation_id':f'org_{org}','currency_code':'EUR','valid_from':start_date,'valid_to':contract_end}),
            event('contracts','contract_organisation',f'coauth_{i}',{'contract_version_id':vid,'organisation_id':f'org_{org}'}),
            event('contracts','contract_supplier',f'csauth_{i}',{'contract_version_id':vid,'supplier_id':f'supplier_{i}'})])
        for k in range(10):
            rows.append(event('contracts','contract_item',f'ci_{i}_{k}',{'contract_version_id':vid,'category_id':f'cat_{k}','unit_code':'EA','unit_price':'100.00'}))
    for i in range(500 if full else 10):
        add('product', f'product_{i}', name=f'Article {i+1:03}', product_category_id=f'cat_{i%10}',unit_code='EA')
    for row in rows:
        row['effective_at']=start_date
    return rows


def order_events(key, supplier=0, org=0, day='2026-01-02', turn=1, quantity=100, price=100, contracted=True, product=0, currency='EUR'):
    source='erp_a' if org%2==0 else 'erp_b'; amount=Decimal(str(quantity))*Decimal(str(price))
    return [event(source,'purchase_order',f'po_{key}',{'supplier_id':f'supplier_{supplier}','organisation_id':f'org_{org}','user_id':f'user_{org}','establishment_id':f'est_{supplier%30}_0','currency_code':currency,'ordered_at':day,'status':'published','number':f'PO-{key}'},day,turn),
            event(source,'purchase_order_item',f'poi_{key}',{'purchase_order_id':f'po_{key}','product_id':f'product_{product}','category_id':f'cat_{product%10}','contract_item_id':f'ci_{supplier}_{product%10}' if contracted else None,'unit_code':'EA','quantity':str(quantity),'cancelled_quantity':'0','unit_price':money(price),'net_amount':money(amount)},day,turn),
            event(source,'purchase_order_accounting_allocation',f'poaa_{key}',{'purchase_order_item_id':f'poi_{key}','cost_center_id':f'cc_{org}_a','share':'1','net_amount':money(amount)},day,turn)]


def receipt_events(key, org=0, day='2026-01-03',turn=2,quantity=60):
    source='erp_a' if org%2==0 else 'erp_b'
    return [event(source,'goods_receipt',f'gr_{key}',{'organisation_id':f'org_{org}','received_at':day,'number':f'GR-{key}'},day,turn),
            event(source,'goods_receipt_item',f'gri_{key}',{'goods_receipt_id':f'gr_{key}','purchase_order_item_id':f'poi_{key}','quantity':str(quantity),'accepted_quantity':str(quantity),'rejected_quantity':'0','unit_code':'EA'},day,turn)]


def invoice_events(key,supplier=0,org=0,day='2026-01-03',turn=2,net=6000,quantity=60,order=True,receipt=True,currency='EUR',product=0,credit=False,split=True):
    source='erp_a' if org%2==0 else 'erp_b'; net=Decimal(str(net)); tax=net*Decimal('.2')
    due=(date.fromisoformat(day)+timedelta(days=30)).isoformat()
    rows=[event(source,'invoice',f'inv_{key}',{'supplier_id':f'supplier_{supplier}','organisation_id':f'org_{org}','establishment_id':f'est_{supplier%30}_0','currency_code':currency,'invoice_date':day,'posting_date':day,'due_date':due,'document_type':'credit_note' if credit else 'invoice','number':f'INV-{key}'},day,turn),
          event(source,'invoice_item',f'ii_{key}',{'invoice_id':f'inv_{key}','product_id':f'product_{product}','category_id':f'cat_{product%10}','unit_code':'EA','quantity':str(quantity),'net_amount':money(net),'tax_amount':money(tax),'gross_amount':money(net+tax)},day,turn)]
    for suffix,share in ([('a',Decimal('.6')),('b',Decimal('.4'))] if split else [('a',Decimal('1'))]):
        rows.append(event(source,'invoice_accounting_allocation',f'iaa_{key}_{suffix}',{'invoice_item_id':f'ii_{key}','cost_center_id':f'cc_{org}_{suffix}','share':str(share),'net_amount':money(net*share)},day,turn))
    if order:
        rows.append(event(source,'invoice_order_allocation',f'ioa_{key}',{'invoice_item_id':f'ii_{key}','purchase_order_item_id':f'poi_{key}','quantity':str(quantity),'invoice_amount':money(net),'order_amount':money(net)},day,turn))
    if receipt:
        rows.append(event(source,'invoice_receipt_allocation',f'ira_{key}',{'invoice_item_id':f'ii_{key}','goods_receipt_item_id':f'gri_{key}','quantity':str(quantity),'amount':money(net)},day,turn))
    return rows


def payment_events(key,supplier=0,org=0,day='2026-01-04',turn=3,amount=4000,currency='EUR'):
    return [event('finance','payment',f'pay_{key}',{'organisation_id':f'org_{org}','company_id':f'company_{supplier%30}','currency_code':currency,'paid_at':day,'amount':money(amount)},day,turn),
            event('finance','payment_invoice_allocation',f'pia_{key}',{'payment_id':f'pay_{key}','invoice_id':f'inv_{key}','payment_amount':money(amount),'invoice_amount':money(amount),'allocated_at':day},day,turn)]


def scenario_events(scenario, time_step='day', start_date='2026-01-01'):
    if scenario not in {x['id'] for x in SCENARIOS}:
        raise ValueError('Scénario inconnu')
    if time_step not in ('day','month'): raise ValueError('Calendrier inconnu')
    rows=reference_events(full=scenario=='random',start_date=start_date if scenario=='random' and time_step=='month' else '2026-01-01')
    if scenario=='random': return rows
    if scenario in ('S01','S02','S03','S05'):
        rows += order_events('cycle')+receipt_events('cycle')+invoice_events('cycle',split=scenario!='S01')+payment_events('cycle')
        if scenario=='S03':
            rows += invoice_events('credit',day='2026-01-05',turn=4,net=-1000,quantity=-10,order=False,receipt=False,credit=True)
            rows.append(event('finance','credit_note_allocation','credit_cycle',{'credit_invoice_id':'inv_credit','invoice_id':'inv_cycle','amount':'1200.00','allocated_at':'2026-01-05'},'2026-01-05',4))
    elif scenario in ('S04','S08'):
        if scenario=='S04':
            rows.append(event('reference','supplier','supplier_0',{'name':'Compte fournisseur 01','company_id':'company_0','organisation_id':'org_0','establishment_id':'est_0_0','risk':'Élevé'},'2026-07-01',1,'2'))
        else:
            rows.append(event('reference','company','company_0',{'name':'Société synthétique 01','supplier_group_id':'group_1','country_code':'FR'},'2026-07-01',1,'2'))
        rows += invoice_events('may',day='2026-05-15',turn=2,net=1000,order=False,receipt=False)+invoice_events('september',day='2026-09-15',turn=2,net=2000,order=False,receipt=False)
    elif scenario=='S06':
        rows += order_events('multi_a',quantity=30)+order_events('multi_b',quantity=30)+invoice_events('multi',turn=1,day='2026-01-02',order=False,receipt=False)
        for suffix in ('a','b'):
            rows.append(event('erp_a','invoice_order_allocation',f'ioa_multi_{suffix}',{'invoice_item_id':'ii_multi','purchase_order_item_id':f'poi_multi_{suffix}','quantity':'30','invoice_amount':'3000.00','order_amount':'3000.00'},'2026-01-02',1))
    elif scenario in ('S07','S09'):
        rows += invoice_events('standalone',day='2026-01-02',turn=1,order=False,receipt=False,currency='USD' if scenario=='S09' else 'EUR')
    elif scenario=='S10':
        rows += receipt_events('early',day='2026-01-02',turn=1)+order_events('early',day='2026-01-01',turn=2)
    elif scenario=='S11':
        rows += invoice_events('alice',day='2026-01-02',turn=1,net=1000,order=False,receipt=False)
        rows += invoice_events('bob',supplier=1,org=1,day='2026-01-02',turn=1,net=2000,order=False,receipt=False)
    if time_step=='month' and scenario in ('S01','S02','S03','S05'):
        # Keep the financial acceptance progression, now across real months.
        for row in rows:
            if row['available_turn']<=1:
                continue
            old=date.fromisoformat(row['effective_at'])
            beginning=month_start(old,row['available_turn']-1)
            new=beginning.replace(day=old.day)
            row['effective_at']=new.isoformat()
            for field in ('ordered_at','received_at','invoice_date','posting_date','paid_at','allocated_at'):
                if field in row['payload']:
                    row['payload'][field]=new.isoformat()
            if row['entity_type']=='invoice':
                row['payload']['due_date']=(new+timedelta(days=30)).isoformat()
    return rows



def order_count(seed, turn, config):
    """Seeded discrete Normal arrivals, rejection-bounded symmetrically about the mean.

    Missing sigma means fixed volume for persisted simulations created before the
    Gaussian policy. New simulations receive their explicit sigma from DEFAULT_CONFIG.
    """
    mean = int(config.get('orders_per_turn', 1000))
    sigma = config.get('orders_stddev', 0)
    if not 0 <= sigma <= mean:
        raise ValueError('Écart-type attendu entre zéro et la moyenne')
    if mean == 0 or sigma == 0:
        return mean
    rng = random.Random(f'{seed}:{turn}:arrival-volume-v1')
    while True:
        count = round(rng.gauss(mean, sigma))
        if 0 <= count <= 2 * mean:
            return count


def generate_turn(seed, turn, start_date, config):
    """Schedule complete lifecycles with deterministic independent event delivery delays."""
    if config.get('time_step','day') not in ('day','month'):
        raise ValueError('Calendrier inconnu')
    if config.get('time_step','day')=='month':
        return generate_month(seed,turn,start_date,config)
    rng=random.Random(f'{seed}:{turn}:procurement-v1')
    day=date.fromisoformat(start_date)+timedelta(days=turn)
    rows=[]
    for currency,base_rate in [('USD',Decimal('.92')),('CHF',Decimal('1.06'))]:
        rate=base_rate+Decimal(rng.randrange(-20,21))/Decimal(10000)
        rows.append(event('finance','exchange_rate',f'fx_{currency}_{day.isoformat()}',{'rate_date':day.isoformat(),'from_currency':currency,'to_currency':'EUR','rate':str(rate),'rate_type':'daily','rate_source':'synthetic'},day.isoformat(),turn))
    for i in range(order_count(seed,turn,config)):
        supplier=rng.randrange(80); org=supplier%3; product=rng.randrange(500)
        quantity=rng.randint(10,100); price=rng.randint(10,500); received=max(1,quantity*rng.randint(50,100)//100)
        key=f't{turn:05}_{i:04}'; currency=rng.choices(['EUR','USD','CHF'],weights=[8,1,1])[0]
        rows += order_events(key,supplier,org,day.isoformat(),turn,quantity,price,rng.random()>.2 and currency=='EUR',product,currency)
        rows += receipt_events(key,org,(day+timedelta(days=1)).isoformat(),turn+1,received)
        rows += invoice_events(key,supplier,org,(day+timedelta(days=2)).isoformat(),turn+2,received*price,received,product=product,currency=currency)
        rows += payment_events(key,supplier,org,(day+timedelta(days=4)).isoformat(),turn+4,Decimal(received*price)*Decimal('1.2')*Decimal('.8'),currency=currency)
    for row in rows:
        if rng.random()<config.get('delay_rate',.1):
            row['available_turn']+=rng.randint(1,max(1,config.get('max_delay_turns',3)))
    return rows



def generate_month(seed, turn, start_date, config):
    """Generate daily business events for one real calendar month.

    Delays are delivery delays in monthly turns. Lifecycle durations and payment
    terms remain actual civil days; future documents stay unavailable until the
    month containing their business date (plus any configured delivery delay).
    """
    if turn<1: raise ValueError('La génération commence au premier mois')
    period=period_metadata(start_date,turn,'month')
    beginning=date.fromisoformat(period['period_start']);ending=date.fromisoformat(period['period_end'])
    days=(ending-beginning).days+1
    rows=[]
    for offset in range(days):
        rate_day=beginning+timedelta(days=offset)
        fx_rng=random.Random(f'{seed}:{rate_day.isoformat()}:fx-month-v1')
        for currency,base_rate in [('USD',Decimal('.92')),('CHF',Decimal('1.06'))]:
            rate=base_rate+Decimal(fx_rng.randrange(-20,21))/Decimal(10000)
            rows.append(event('finance','exchange_rate',f'fx_{currency}_{rate_day.isoformat()}',
                {'rate_date':rate_day.isoformat(),'from_currency':currency,'to_currency':'EUR','rate':str(rate),
                 'rate_type':'daily','rate_source':'synthetic'},rate_day.isoformat(),turn))
    rng=random.Random(f'{seed}:{turn}:procurement-month-v1')
    for i in range(order_count(seed,turn,config)):
        day=beginning+timedelta(days=rng.randrange(days))
        supplier=rng.randrange(80);org=supplier%3;product=rng.randrange(500)
        quantity=rng.randint(10,100);price=rng.randint(10,500);received=max(1,quantity*rng.randint(50,100)//100)
        key=f't{turn:05}_{i:04}';currency=rng.choices(['EUR','USD','CHF'],weights=[8,1,1])[0]
        receipt_day=day+timedelta(days=rng.randint(1,14))
        invoice_day=receipt_day+timedelta(days=rng.randint(0,10))
        payment_day=invoice_day+timedelta(days=rng.randint(15,45))
        contracted=rng.random()>.2 and currency=='EUR' and day<month_start(start_date,24)
        rows+=order_events(key,supplier,org,day.isoformat(),turn,quantity,price,contracted,product,currency)
        rows+=receipt_events(key,org,receipt_day.isoformat(),turn_for_date(start_date,receipt_day,'month'),received)
        rows+=invoice_events(key,supplier,org,invoice_day.isoformat(),turn_for_date(start_date,invoice_day,'month'),
                             received*price,received,product=product,currency=currency)
        rows+=payment_events(key,supplier,org,payment_day.isoformat(),turn_for_date(start_date,payment_day,'month'),
                             Decimal(received*price)*Decimal('1.2')*Decimal('.8'),currency=currency)
    delivery=random.Random(f'{seed}:{turn}:delivery-month-v1')
    maximum=config.get('max_delay_turns',3)
    for row in rows:
        if maximum>0 and delivery.random()<config.get('delay_rate',.1):
            row['available_turn']+=delivery.randint(1,maximum)
    return rows


def chance(seed,turn,source,tag,probability):
    value=int(hashlib.sha256(f'{seed}:{turn}:{source}:{tag}'.encode()).hexdigest()[:16],16)/2**64
    return value < probability
