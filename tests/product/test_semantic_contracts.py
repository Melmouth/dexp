"""Shared capability semantics and scoped analytical obligations, no model IO."""

from copy import deepcopy
from datetime import date
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from harness.core import Capability, Registry, Runtime
from harness.core.semantics import CapabilitySemantics, parse_semantics
from harness.compat.semantics import for_name
from harness.clients.proofs import substantive
from harness.product.analytical_contract import (
    period_matches,
    requested_period,
    result_observation,
    sql_periods,
)
from harness.product.methodology_intent import classify_intent
from harness.product.methodology_review import MethodologyReview
from harness.product.tool_methodology import wrap

from test_methodology_review import MemoryStore, ORDERS, TOOLS, record, statement


def review(question, records=(), candidate="", **binding):
    return MethodologyReview(
        MemoryStore(), {"session_id": "session", "task_id": "task", "user_id": "user", **binding}, question
    ).evaluate(list(records), available_tools=binding.pop("available_tools", TOOLS), candidate=candidate)


@pytest.mark.parametrize(
    "question",
    [
        "Y a-t-il des factures sans fournisseur ?",
        "Liste les factures impayées.",
        "Compare monthly spending by buyer",
        "Find suppliers with duplicate records",
        "Quels contrats sont manquants ?",
        "Are there invoices without a supplier?",
    ],
)
def test_analytical_questions_cannot_complete_without_scoped_observations(question):
    value = review(question, candidate="Aucune facture ne manque de fournisseur.")
    assert value["decision"] != "complete" and value["state"]["empirical_required"]
    assert classify_intent(question)["analytical_contract"]["obligations"]


@pytest.mark.parametrize(
    "question",
    [
        "Compare les métadonnées.",
        "Décris le schéma et le lignage uniquement.",
        "Exporte ces résultats en CSV.",
        "Mets ce rapport en PDF.",
        "Résume les conclusions déjà vérifiées.",
        "Bonjour !",
    ],
)
def test_documentation_existing_findings_and_formatting_do_not_impose_sql(question):
    assert review(question)["decision"] == "complete"


def test_unknown_request_does_not_approve_an_empirical_assertion_without_proof():
    assert classify_intent("Et du coup ?")["kind"] == "unknown"
    result = review("Et du coup ?", candidate="Aucune facture ne manque de fournisseur.")
    assert result["decision"] != "complete" and result["state"]["empirical_required"]
    assert review("Et du coup ?", candidate="Précisez la question à vérifier.")["decision"] == "complete"


def test_freshness_measure_has_the_same_meaning_for_tools_hooks_and_final_review():
    result = record(
        "check_freshness",
        phase="observation",
        data={"freshness_hours": 1},
        review={"focus_subjects": [ORDERS]},
    )
    assert for_name("check_freshness").supports == ("observation", "freshness")
    assert substantive("legacy.check_freshness", {}, result["result"])
    assert review("Vérifie la fraîcheur des données.", [result])["decision"] == "complete"
    unrelated = record(
        "profile_table", phase="observation", data={"row_count": 3}, review={"focus_subjects": [ORDERS]}
    )
    assert review("Vérifie la fraîcheur des données.", [unrelated])["decision"] != "complete"


def test_a_declared_discovery_capability_never_triggers_an_empirical_ritual():
    from harness.clients import empirical

    semantic = CapabilitySemantics(role="metadata", family="data", discovery_only=True)
    result = {
        "ok": True,
        "data": {"status": "ready"},
        "methodology": {"capability_semantics": semantic.describe()},
    }
    assert empirical.after("example.catalog_readiness", {}, result) == ""


def test_all_original_declarations_are_valid_and_no_public_tool_name_changes():
    names = [
        item["name"]
        for item in json.loads(
            (Path(__file__).resolve().parents[2] / "src/harness/compat/tool-manifest.json").read_text()
        )
    ]
    assert len(names) == 72
    assert all(parse_semantics(for_name(name).describe()) == for_name(name) for name in names)
    assert for_name("data_query") == for_name("data.query")


@pytest.mark.parametrize(
    "values",
    [
        {"schema_version": True},
        {"role": "made_up"},
        {"family": "supplier"},
        {"supports": ["observation"]},
        {"supports": ("observation", "observation")},
        {"output_contract": "unversioned"},
        {"discovery_only": 1},
    ],
)
def test_invalid_semantic_declarations_fail_closed(values):
    with pytest.raises((TypeError, ValueError)):
        CapabilitySemantics(**values)


@pytest.mark.parametrize("payload_size", [0, 1_100_000])
def test_new_declared_capability_integrates_without_another_tool_name_map(payload_size):
    semantic = CapabilitySemantics(
        role="measurement",
        family="data",
        supports=("observation", "count"),
        output_contract="example.measured-count@1",
        observation_adapter="structured",
    )
    binding = {"session_id": "session", "task_id": "task", "user_id": "user", "workspace_id": "space"}
    registry = Registry()
    runtime = Runtime(registry)
    authority = SimpleNamespace(
        context=lambda *_args: SimpleNamespace(permissions=frozenset()),
        config=SimpleNamespace(workspace=lambda _value: None),
        bridge=SimpleNamespace(runtime=lambda _value: runtime),
    )
    data = {
        "observation": {
            "schema_version": 1,
            "measured": True,
            "subjects": [ORDERS],
            "measures": [{"kind": "count", "operation": "count", "value": 3, "population_complete": True}],
            "periods": [],
        }
    }
    if payload_size:
        data["payload"] = "x" * payload_size
    registry.register(
        Capability(
            "example.count",
            "Count the authorized population",
            wrap(authority, binding, "example.count", lambda _args, _ctx: deepcopy(data)),
            semantics=semantic,
            output_schema={
                "type": "object",
                "properties": {"observation": {"type": "object"}, "payload": {"type": "string"}},
                "required": ["observation"],
                "additionalProperties": False,
            },
        )
    )
    try:
        names = ["example_count"]
        request = MethodologyReview(
            MemoryStore(),
            dict(binding, methodology_capabilities={"example_count": semantic.describe()}),
            "Combien de commandes ?",
        )
        missing = request.evaluate([], available_tools=names)
        assert missing["decision"] == "continue"
        assert missing["pending"][0]["available_tools"] == names
        result = runtime.call("example.count", {})
        assert result.ok, result.to_dict()
        canonical = runtime.store.get_call(result.call_id)["result"]
        assert canonical["methodology"]["phase"] == "observation"
        assert canonical["methodology"]["capability_semantics"] == semantic.describe()
        assert canonical["data"] == data
        assert substantive("example.count", {}, canonical)
        if payload_size:
            assert result.delivery["complete"] is False
        completed = request.evaluate(
            [
                {
                    "name": "example.count",
                    "call_id": result.call_id,
                    "arguments": {},
                    "result": canonical,
                }
            ],
            available_tools=names,
        )
        assert completed["decision"] == "complete"
        assert completed["state"]["coverage_support"]["count"][0]["call_id"] == result.call_id
    finally:
        runtime.store.close()


@pytest.mark.parametrize(
    "condition",
    [
        "1=1",
        "order_date>='2026-06-01'",
        "order_date>='2026-05-01' AND order_date<'2026-06-01'",
        "order_date>='2026-06-01' AND other_date<'2026-07-01'",
        "(order_date>='2026-06-01' AND order_date<'2026-07-01') OR 1=1",
        "EXISTS(SELECT 1 FROM main.suppliers WHERE created_at>='2026-06-01' AND created_at<'2026-07-01')",
        "order_date>='2026-06-01T12:00:00' AND order_date<'2026-07-01'",
    ],
)
def test_decorative_wrong_or_incomplete_period_filters_do_not_discharge_the_obligation(condition):
    observed = statement("SELECT SUM(amount) FROM main.orders WHERE " + condition)
    assert review("Quel montant total en juin 2026 ?", [observed])["decision"] != "complete"


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM(amount) FROM main.orders WHERE order_date>='2026-06-01' AND order_date<'2026-07-01'",
        "SELECT SUM(amount) FROM main.orders WHERE order_date BETWEEN '2026-06-01' AND '2026-06-30'",
        "WITH june AS (SELECT * FROM main.orders WHERE order_date>='2026-06-01' AND order_date<'2026-07-01') SELECT SUM(amount) FROM june",
    ],
)
def test_actual_period_on_the_measured_population_is_bound_to_the_receipt(sql):
    value = review("Quel montant total en juin 2026 ?", [statement(sql)])
    assert value["decision"] == "complete", value
    assert (
        value["state"]["coverage_support"]["amount"][0]["statement_sha256"]
        == hashlib.sha256(sql.encode()).hexdigest()
    )


def test_union_all_amounts_retain_the_common_period_of_every_contributing_branch():
    branch = "SELECT 'base' AS method, SUM(amount) FROM main.orders WHERE order_date>='2026-06-01' AND order_date<'2026-07-01'"
    sql = branch + " UNION ALL " + branch.replace("'base'", "'enriched'")
    periods = sql_periods(sql)
    assert periods and periods[0]["contributing_branches"] == 2
    value = review("Quel montant total en juin 2026 ?", [statement(sql)])
    assert value["decision"] == "complete", value
    assert (
        value["state"]["coverage_support"]["amount"][0]["statement_sha256"]
        == hashlib.sha256(sql.encode()).hexdigest()
    )


def test_union_branches_keep_their_shared_reachable_cte_population():
    sql = "WITH june AS (SELECT * FROM main.orders WHERE order_date>='2026-06-01' AND order_date<'2026-07-01') SELECT 'a',SUM(amount) FROM june UNION ALL SELECT 'b',SUM(amount) FROM june"
    assert review("Quel montant total en juin 2026 ?", [statement(sql)])["decision"] == "complete"


@pytest.mark.parametrize(
    "condition",
    [
        "1=1",
        "order_date>='2026-06-01'",
        "order_date>='2026-05-01' AND order_date<'2026-06-01'",
        "(order_date>='2026-06-01' AND order_date<'2026-07-01') OR 1=1",
    ],
)
def test_union_branch_cannot_borrow_the_other_branch_period(condition):
    sql = (
        "SELECT SUM(amount) FROM main.orders WHERE order_date>='2026-06-01' AND order_date<'2026-07-01' UNION ALL SELECT SUM(amount) FROM main.orders WHERE "
        + condition
    )
    assert review("Quel montant total en juin 2026 ?", [statement(sql)])["decision"] != "complete"


@pytest.mark.parametrize(
    "question",
    [
        "Compare les revenus de mars et avril 2026.",
        "Compare revenues in March and April 2026.",
        "Compare les revenus de mars 2025 et mars 2026.",
        "Compare les revenus de mars 2026 et 2025.",
    ],
)
def test_multiwindow_request_cannot_be_discharged_by_only_its_last_month(question):
    sql = "SELECT SUM(amount) FROM main.orders WHERE order_date>='2026-04-01' AND order_date<'2026-05-01'"
    value = review(question, [statement(sql)], candidate="Les revenus d’avril sont de 125 euros.")
    assert value["decision"] != "complete", value
    assert value["state"]["empirical_required"] is True
    assert not value["state"]["coverage_support"].get("amount"), value


@pytest.mark.parametrize(
    "question",
    [
        "Compare les montants de mars et avril 2026.",
        "Compare amounts in March and April 2026.",
        "Compare les montants de mars 2025 et avril 2026.",
    ],
)
def test_each_requested_window_can_be_measured_without_repeating_other_work(question):
    contract = classify_intent(question)["analytical_contract"]["period"]
    assert contract["schema_version"] == 2 and contract["quantifier"] == "all"
    assert len(contract["windows"]) == 2
    receipts = []
    for index, window in enumerate(contract["windows"]):
        sql = f"SELECT SUM(amount) FROM main.orders WHERE order_date>='{window['start']}' AND order_date<'{window['end']}'"
        receipt = statement(sql)
        receipt["call_id"] = str(index + 1) * 32
        receipts.append(receipt)
    value = review(question, receipts)
    assert value["decision"] == "complete", value
    assert all(unit["coverage"]["amount"] for unit in value["state"]["period_coverage"])


@pytest.mark.parametrize(
    "projection,group",
    [
        ("DATE_TRUNC('month',order_date) AS month", "month"),
        ("DATE_TRUNC('month',order_date) AS month", "1"),
        ("DATE_TRUNC('month',order_date)", "DATE_TRUNC('month',order_date)"),
        ("strftime('%Y-%m',order_date) AS month", "month"),
        ("strftime('%Y-%m',order_date) AS month", "1"),
    ],
)
def test_one_scoped_query_can_preserve_all_requested_months(projection, group):
    sql = f"SELECT {projection}, SUM(amount) FROM main.orders WHERE order_date>='2026-03-01' AND order_date<'2026-05-01' GROUP BY {group}"
    value = review("Compare les montants de mars et avril 2026.", [statement(sql)])
    assert value["decision"] == "complete", value
    assert all(unit["coverage"]["amount"] for unit in value["state"]["period_coverage"])
    assert {item["statement_sha256"] for item in value["state"]["coverage_support"]["amount"]} == {
        hashlib.sha256(sql.encode()).hexdigest()
    }


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT SUM(amount) FROM main.orders WHERE order_date>='2026-03-01' AND order_date<'2026-05-01'",
        "SELECT buyer_id,SUM(amount) FROM main.orders WHERE order_date>='2026-03-01' AND order_date<'2026-05-01' GROUP BY buyer_id",
        "SELECT DATE_TRUNC('month',other_date) AS month,SUM(amount) FROM main.orders WHERE order_date>='2026-03-01' AND order_date<'2026-05-01' GROUP BY month",
        "SELECT SUM(amount) FROM main.orders WHERE order_date>='2026-03-01' AND order_date<'2026-05-01' GROUP BY DATE_TRUNC('month',order_date)",
    ],
)
def test_enclosing_scope_requires_a_projected_partition_of_the_actual_date(sql):
    assert review("Compare les montants de mars et avril 2026.", [statement(sql)])["decision"] != "complete"


def test_each_window_must_support_the_same_claim_instead_of_mixing_count_and_amount():
    march = statement(
        "SELECT SUM(amount) FROM main.orders WHERE order_date>='2026-03-01' AND order_date<'2026-04-01'"
    )
    april = statement(
        "SELECT COUNT(*) FROM main.orders WHERE order_date>='2026-04-01' AND order_date<'2026-05-01'"
    )
    value = review("Compare les montants de mars et avril 2026.", [march, april])
    assert value["decision"] != "complete"
    assert [unit["coverage"]["amount"] for unit in value["state"]["period_coverage"]] == [True, False]


def test_measuring_another_requested_window_is_real_progress_until_all_are_covered():
    question = "Compare les montants de mars, avril et mai 2026."
    controller = MethodologyReview(
        MemoryStore(), {"session_id": "session", "task_id": "task", "user_id": "user"}, question
    )
    windows = classify_intent(question)["analytical_contract"]["period"]["windows"]
    assert len(windows) == 3
    receipts = []
    for index, window in enumerate(windows):
        sql = f"SELECT SUM(amount) FROM main.orders WHERE order_date>='{window['start']}' AND order_date<'{window['end']}'"
        receipt = statement(sql)
        receipt["call_id"] = str(index + 1) * 32
        receipts.append(receipt)
        verdict = controller.evaluate(receipts, available_tools=TOOLS)
        assert verdict["decision"] == ("complete" if index == 2 else "continue"), verdict


@pytest.mark.parametrize(
    "text",
    [
        "compare mars ou avril 2026",
        "compare march or april 2026",
        "compare mars 2026 et 2025",
        "mars est absent, avril 2026 est present",
    ],
)
def test_unresolved_month_coordination_does_not_invent_windows(text):
    assert requested_period(text, True).status == "unresolved"


def test_active_interval_uses_both_endpoints_in_the_same_measured_source():
    sql = "SELECT COUNT(*) FROM main.orders WHERE valid_from < '2026-07-01' AND (valid_to >= '2026-06-01' OR valid_to IS NULL)"
    assert review("Combien de commandes actives en juin 2026 ?", [statement(sql)])["decision"] == "complete"
    assert review("Combien de commandes en juin 2026 ?", [statement(sql)])["decision"] != "complete"
    wrong = "SELECT COUNT(*) FROM main.orders WHERE valid_from < '2026-07-01' AND 1=1"
    assert review("Combien de commandes actives en juin 2026 ?", [statement(wrong)])["decision"] != "complete"


ACTIVE_BUYER_QUESTION = (
    "Quel acheteur avait le plus de contrats en cours en février 2026 ? "
    "Considère un contrat comme en cours s'il était valable au moins un jour du mois "
    "et attribue-le aux acheteurs des commandes émises au plus tard le 28 février 2026 "
    "qui lui sont rattachées. Compte chaque contrat une seule fois par acheteur."
)
ACTIVE_BUYER_SQL = """WITH active AS (
 SELECT DISTINCT contract_id FROM main.orders
 WHERE valid_from<'2026-03-01' AND valid_to>='2026-02-01'
), linked AS (
 SELECT c.contract_id,o.buyer_id FROM main.suppliers o
 JOIN main.orders c ON c.contract_id=o.contract_id
 JOIN active a ON a.contract_id=c.contract_id
 WHERE o.ordered_at<'2026-03-01'
), counts AS (
 SELECT buyer_id,COUNT(DISTINCT contract_id) AS contracts FROM linked GROUP BY buyer_id
) SELECT buyer_id,contracts FROM counts ORDER BY contracts DESC,buyer_id"""


@pytest.mark.parametrize('text',[
    'contrats en cours en fevrier 2026 ; commandes au plus tard le 28 fevrier 2026',
    'active contracts in february 2026; orders on or before 28 february 2026',
    'active contracts in february 2026; orders by 28 february 2026',
])
def test_repeated_month_with_explicit_event_deadline_retains_its_primary_window(text):
    period=requested_period(text,True)
    assert (period.status,period.start,period.end)==('resolved','2026-02-01','2026-03-01')


@pytest.mark.parametrize('text',[
    'fevrier 2026 du 5 fevrier 2026 au 9 fevrier 2026',
    'fevrier 2026 ; au plus tard le 30 fevrier 2026',
    'fevrier 2026 ; au plus tard le 28 fevrier 2025',
    'fevrier 2026 ; au plus tard le 1 mars 2026',
    'fevrier ; au plus tard le 28 fevrier 2026',
])
def test_conflicting_or_narrower_repeated_month_does_not_invent_a_window(text):
    assert requested_period(text,True).status=='unresolved'


def test_grouped_distinct_count_reaches_key_filter_cte_with_cumulative_orders():
    import sqlite3
    # A January order belongs to an active February contract. Restricting the
    # event to February would lose it: validity overlap and event date differ.
    with sqlite3.connect(':memory:') as db:
        db.executescript("""CREATE TABLE orders(contract_id TEXT,valid_from TEXT,valid_to TEXT);
          CREATE TABLE suppliers(contract_id TEXT,buyer_id TEXT,ordered_at TEXT);
          INSERT INTO orders VALUES('c1','2025-01-01','2027-01-01'),
            ('c2','2026-02-28','2026-02-28'),('c3','2026-03-01','2026-12-31');
          INSERT INTO suppliers VALUES('c1','alice','2026-01-10'),('c1','alice','2026-02-05'),
            ('c2','alice','2026-02-28'),('c1','bob','2026-02-10'),
            ('c3','bob','2026-02-10'),('c2','bob','2026-03-01');""")
        assert db.execute(ACTIVE_BUYER_SQL).fetchall()==[('alice',2),('bob',1)]
    result=review(ACTIVE_BUYER_QUESTION,[statement(ACTIVE_BUYER_SQL)])
    assert result['decision']=='complete',result
    assert result['state']['coverage']['count'] is True
    assert result['state']['coverage_support']['count'][0]['statement_sha256']==hashlib.sha256(ACTIVE_BUYER_SQL.encode()).hexdigest()
    observed=sql_periods(ACTIVE_BUYER_SQL)
    assert period_matches({'status':'resolved','mode':'overlap','start':'2026-02-01','end':'2026-03-01'},observed)
    assert not period_matches({'status':'resolved','mode':'window','start':'2026-02-01','end':'2026-03-01'},observed)


@pytest.mark.parametrize('change',['optional','cross','decorative','unused','wrong_month','only_event_month','ungrouped','other_projected_key'])
def test_count_cannot_borrow_an_unrelated_cte_or_monthly_event_population(change):
    sql=ACTIVE_BUYER_SQL
    if change=='optional':sql=sql.replace('JOIN active a','LEFT JOIN active a')
    if change=='cross':sql=sql.replace('JOIN active a ON a.contract_id=c.contract_id','CROSS JOIN active a')
    if change=='decorative':sql=sql.replace('ON a.contract_id=c.contract_id','ON 1=1')
    if change=='other_projected_key':sql=sql.replace('ON a.contract_id=c.contract_id','ON a.contract_id=o.buyer_id')
    if change=='unused':sql=sql.replace('JOIN active a ON a.contract_id=c.contract_id','')
    if change=='wrong_month':sql=sql.replace("valid_from<'2026-03-01' AND valid_to>='2026-02-01'",
        "valid_from<'2026-02-01' AND valid_to>='2026-01-01'")
    if change=='only_event_month':
        sql=sql.replace('JOIN active a ON a.contract_id=c.contract_id','').replace(
            "WHERE o.ordered_at<'2026-03-01'","WHERE o.ordered_at>='2026-02-01' AND o.ordered_at<'2026-03-01'")
    if change=='ungrouped':sql=sql.replace(' GROUP BY buyer_id','')
    assert review(ACTIVE_BUYER_QUESTION,[statement(sql)])['decision']!='complete'


def test_key_join_does_not_promote_an_auxiliary_event_window_to_the_measured_event():
    sql=ACTIVE_BUYER_SQL.replace("valid_from<'2026-03-01' AND valid_to>='2026-02-01'",
        "created_at>='2026-02-01' AND created_at<'2026-03-01'")
    assert sql_periods(sql)==[]


def test_interval_filter_must_follow_the_counted_contract_instead_of_another_projected_key():
    import sqlite3
    wrong=ACTIVE_BUYER_SQL.replace('ON a.contract_id=c.contract_id','ON a.contract_id=o.buyer_id')
    with sqlite3.connect(':memory:') as db:
        db.executescript("""CREATE TABLE orders(contract_id TEXT,valid_from TEXT,valid_to TEXT);
          CREATE TABLE suppliers(contract_id TEXT,buyer_id TEXT,ordered_at TEXT);
          INSERT INTO orders VALUES('c1','2025-01-01','2027-01-01'),('c3','2026-03-01','2026-12-31');
          INSERT INTO suppliers VALUES('c1','c1','2026-01-10'),('c3','c1','2026-01-10');""")
        assert db.execute(ACTIVE_BUYER_SQL).fetchall()==[('c1',1)]
        assert db.execute(wrong).fetchall()==[('c1',2)]
    assert review(ACTIVE_BUYER_QUESTION,[statement(wrong)])['decision']!='complete'


def test_distinct_grain_is_preserved_through_a_projection_alias():
    renamed=ACTIVE_BUYER_SQL.replace('SELECT c.contract_id,o.buyer_id','SELECT c.contract_id AS counted_key,o.buyer_id').replace(
        'COUNT(DISTINCT contract_id)','COUNT(DISTINCT counted_key)')
    assert review(ACTIVE_BUYER_QUESTION,[statement(renamed)])['decision']=='complete'
    wrong=renamed.replace('ON a.contract_id=c.contract_id','ON a.contract_id=o.buyer_id')
    assert review(ACTIVE_BUYER_QUESTION,[statement(wrong)])['decision']!='complete'


@pytest.mark.parametrize('projection',["'c3'",'buyer_id','contract_id || contract_id'])
def test_interval_key_requires_the_same_physical_column_on_both_sides(projection):
    sql=ACTIVE_BUYER_SQL.replace('SELECT DISTINCT contract_id FROM main.orders',
        'SELECT DISTINCT '+projection+' AS contract_id FROM main.orders')
    assert review(ACTIVE_BUYER_QUESTION,[statement(sql)])['decision']!='complete'


def test_interval_predicate_cannot_borrow_another_alias_of_the_same_dataset():
    import sqlite3
    wrong=ACTIVE_BUYER_SQL.replace('SELECT DISTINCT contract_id FROM main.orders\n WHERE valid_from<',
        'SELECT DISTINCT c.contract_id FROM main.orders gate JOIN main.orders c ON 1=1\n WHERE gate.valid_from<').replace(
            'AND valid_to>=','AND gate.valid_to>=')
    with sqlite3.connect(':memory:') as db:
        db.executescript("""CREATE TABLE orders(contract_id TEXT,valid_from TEXT,valid_to TEXT);
          CREATE TABLE suppliers(contract_id TEXT,buyer_id TEXT,ordered_at TEXT);
          INSERT INTO orders VALUES('c1','2025-01-01','2027-01-01'),('c3','2026-03-01','2026-12-31');
          INSERT INTO suppliers VALUES('c1','alice','2026-01-10'),('c3','alice','2026-01-10');""")
        assert db.execute(ACTIVE_BUYER_SQL).fetchall()==[('alice',1)]
        assert db.execute(wrong).fetchall()==[('alice',2)]
    assert review(ACTIVE_BUYER_QUESTION,[statement(wrong)])['decision']!='complete'


@pytest.mark.parametrize('question',[
    'Quel montant reste ouvert au 31 octobre 2026 ?',
    'Quel montant reste ouvert a la date du 31 octobre 2026 ?',
    'What amount remains open as of 31 October 2026?',
    'What amount remains open as of 2026-10-31?',
])
def test_literal_situation_date_requires_the_actual_day_instead_of_the_whole_month(question):
    intent=classify_intent(question)
    period=intent['analytical_contract']['period']
    assert (period['start'],period['end'])==('2026-10-31','2026-11-01')
    exact=statement("SELECT SUM(amount) FROM main.orders WHERE snapshot_date='2026-10-31'")
    assert review(question,[exact])['decision']=='complete'
    for predicate in ("snapshot_date='2026-10-30'", "snapshot_date>='2026-10-01' AND snapshot_date<'2026-11-01'", '1=1'):
        assert review(question,[statement('SELECT SUM(amount) FROM main.orders WHERE '+predicate)])['decision']!='complete'


@pytest.mark.parametrize('text',[
    'montants au 31 novembre 2026', 'montants as of 2026-02-30',
    'montants au 31 octobre 2026 et au 30 novembre 2026',
    'montants au 31 novembre 2026 et novembre 2026',
    'montants au 31 octobre 2026 et octobre 2026',
])
def test_invalid_or_multiple_situation_dates_are_not_guessed(text):
    assert requested_period(text,True).status=='unresolved'


def test_file_receipt_counts_its_actual_source_without_promoting_formatting_to_a_measure():
    base = {
        "format": "file_result",
        "source_files": [
            {
                "path": "input/source.xlsx",
                "sha256": "a" * 64,
                "resource": "urn:harness:file:sha256:" + "a" * 64,
            }
        ],
        "data": {},
        "meta": {"rows_total": 12},
        "command": "inspect",
    }
    actual = result_observation(for_name("file_inspect"), base)
    assert actual["measured"] and actual["measures"][0]["value"] == 12
    formatted = dict(base, command="write", meta={"operations": [{"op": "format_cells"}]})
    assert result_observation(for_name("file_write"), formatted)["measured"] is False
    assert result_observation(for_name("file_read"), dict(base, source_files=[]))["measured"] is False
