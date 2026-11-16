"""Persisted completion progress survives reconstruction on each state backend."""
from harness.product.methodology_review import MethodologyReview
from test_knowledge_authority import system  # noqa: F401


def test_reconstructed_review_detects_no_progress_using_real_private_events(system):
    _, store, _, binding = system
    tools = ('execute_sql',)
    first = MethodologyReview(store, binding, 'Analyse les données.').evaluate([], available_tools=tools)
    assert first['decision'] == 'continue'
    again = MethodologyReview(store, binding, 'Analyse les données.').evaluate([], available_tools=tools)
    assert again['decision'] == 'partial'
    assert again['state']['reviews'] == 2
    with store.read_db() as database:
        rows = database.execute("SELECT e.sequence,a.actor_id FROM events e JOIN product_event_audiences a "
            "ON a.sequence=e.sequence WHERE e.task_id=? AND e.type='internal.methodology.review'",
            (binding['task_id'],)).fetchall()
    assert len(rows) == 2 and all(row['actor_id'] == binding['user_id'] for row in rows)
