"""Seeded source producers and operational cases, confined to the ETL operator."""
from copy import deepcopy
from datetime import date, timedelta
from decimal import Decimal
import hashlib
import re

from ..calendar import month_start
from ..settings import CYCLES, START_DATE, canonical, fingerprint
from . import producer

SOURCES = producer.SOURCES
_PREFIXES = frozenset(("group", "company", "est", "supplier", "org", "cc", "user", "cat", "product",
    "contract", "cv", "coauth", "csauth", "ci", "po", "poi", "poaa", "gr", "gri", "inv", "ii",
    "iaa", "ioa", "ira", "pay", "pia", "access", "credit", "fx"))
_COMPANIES = ("Asteria Industrie", "Boréal Composants", "Cèdre Équipements", "Delta Maintenance",
    "Équinoxe Services", "Forges du Val", "Granite Distribution", "Horizon Technique",
    "Iris Solutions", "Jade Logistique")


def identifier(seed, value):
    prefix = value.split("_",1)[0]
    if prefix not in _PREFIXES or "_" not in value:
        return value
    return prefix.upper()+"-"+hashlib.sha256(f"{seed}:{value}".encode()).hexdigest()[:12].upper()


def _public(settings, original):
    row = deepcopy(original)
    row["entity_id"] = identifier(settings.seed, row["entity_id"])
    row["event_id"] = hashlib.sha256(f'{settings.seed}:{original["event_id"]}'.encode()).hexdigest()
    payload = {}
    for key, value in row["payload"].items():
        if isinstance(value,str):
            value = identifier(settings.seed,value)
            value = re.sub(r't\d{5}_\d{4}', lambda m: hashlib.sha256(f'{settings.seed}:{m[0]}'.encode()).hexdigest()[:10].upper(), value)
            value = value.replace("Société synthétique", "Société")
        payload[key] = value
    if row["entity_type"] == "company" and original["entity_id"].startswith("company_"):
        index = int(original["entity_id"].split("_")[1])
        payload["name"] = _COMPANIES[index % len(_COMPANIES)] + (" " + str(index//10+1) if index>=10 else "")
    if row["entity_type"] == "exchange_rate":
        payload["rate_source"] = "Trésorerie groupe"
    if row["entity_type"] in ("user", "security_organisation_access"):
        people = {"alice@example.test":("Alice Martin","alice.martin@asteria-industrie.fr"),
                  "bob@example.test":("Thomas Leroy","thomas.leroy@boreal-composants.fr"),
                  "camille@example.test":("Camille Bernard","camille.bernard@cedre-equipements.fr")}
        person = people.get(payload.get("upn"))
        if person:
            payload["upn"] = person[1]
            if row["entity_type"] == "user": payload["name"] = person[0]
    row["payload"] = payload
    row.pop("available_turn")
    row["published_at"] = settings.clock(min(CYCLES,max(1,original["available_turn"])))
    return row


def _cases(cycle):
    """Business changes travel through the same source APIs as normal records."""
    rows=[]
    start=date.fromisoformat(START_DATE)
    if cycle==7:
        effective=month_start(start,4).isoformat()
        rows.append(producer.event("reference","supplier","supplier_0",{
            "name":"Compte fournisseur 01","company_id":"company_0","organisation_id":"org_0",
            "establishment_id":"est_0_0","risk":"Élevé"},effective,cycle,"risk-revision"))
    if cycle==10:
        effective=month_start(start,7).isoformat()
        rows.append(producer.event("reference","company","company_0",{
            "name":"Asteria Industrie","supplier_group_id":"group_1","country_code":"FR"},effective,cycle,"ownership-revision"))
    if cycle==12:
        day=month_start(start,cycle-1).replace(day=10).isoformat()
        rows+=producer.invoice_events("adjustment",day=day,turn=cycle,net=-1000,quantity=-10,order=False,receipt=False,credit=True)
        # The credit is deliberately unallocated: a valid business credit balance.
    if cycle==13:
        day=month_start(start,cycle-1).replace(day=12).isoformat()
        rows+=producer.order_events("bundle_a",quantity=30,day=day,turn=cycle)
        rows+=producer.order_events("bundle_b",quantity=30,day=day,turn=cycle)
        rows+=producer.invoice_events("bundle",day=day,turn=cycle,net=4000,quantity=40,order=False,receipt=False)
        rows+=producer.invoice_events("bundle_a",day=day,turn=cycle,net=1000,quantity=10,order=True,receipt=False)
        for suffix in ("a","b"):
            rows.append(producer.event("erp_a","invoice_order_allocation","ioa_bundle_partition_"+suffix,{
                "invoice_item_id":"ii_bundle","purchase_order_item_id":"poi_bundle_"+suffix,
                "quantity":"20","invoice_amount":"2000.00","order_amount":"2000.00"},day,cycle))
    return rows


def ensure_schedule(settings, control, target):
    progress=control.progress()
    if progress["generated_cycle"] == 0:
        baseline=producer.reference_events(full=True,start_date=START_DATE)
        _schedule(settings,control,baseline)
    config={"time_step":"month","orders_per_turn":settings.orders_per_cycle,
            "orders_stddev":settings.orders_stddev,"delay_rate":0.10,"max_delay_turns":3}
    for cycle in range(progress["generated_cycle"]+1,target+1):
        rows=producer.generate_month(settings.seed,cycle,START_DATE,config)+_cases(cycle)
        # One treasury publication is absent; a later genuine correction closes it.
        rows=[r for r in rows if not (r["entity_type"]=="exchange_rate" and
            r["payload"]["from_currency"]=="USD" and r["payload"]["rate_date"]=="2026-02-28")]
        if cycle==15:
            rows.append(producer.event("finance","exchange_rate","fx_USD_2026-02-28",{
                "rate_date":"2026-02-28","from_currency":"USD","to_currency":"EUR","rate":"0.9215",
                "rate_type":"daily","rate_source":"Trésorerie groupe"},"2026-02-28",cycle,"corrected"))
        _schedule(settings,control,rows)
        with control.connect() as db:
            db.execute("UPDATE progress SET generated_cycle=? WHERE singleton=1",(cycle,))


def _schedule(settings,control,events):
    rows=[]
    for original in sorted(events,key=lambda x:(x["available_turn"],x["source"],x["event_id"])):
        visible=_public(settings,original)
        rows.append((original["source"],original["available_turn"],visible["event_id"],visible["event_id"],canonical(visible)))
        if producer.chance(settings.seed,original["available_turn"],original["event_id"],"duplicate",0.05):
            rows.append((original["source"],original["available_turn"],visible["event_id"],visible["event_id"]+":delivery-copy",canonical(visible)))
    control.schedule(rows)
