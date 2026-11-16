"""Keep the externally authorized demo recipe complete and operator-only."""
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]


def test_demo_questions_cover_the_public_contract_without_sending_the_oracle():
    contract=json.loads((ROOT/'DEMO/acceptance/capabilities.json').read_text())
    assert contract['model_id']=='gpt-6.1-sol'
    assert contract['reasoning_effort']=='medium'
    personas=contract['personas']
    assert len(personas)==5 and all(len(person['questions'])==3 for person in personas)
    questions=[question for person in personas for question in person['questions']]
    assert len({question['id'] for question in questions})==15
    inventory=json.loads((ROOT/'product/schemas/permission-inventory.json').read_text())
    public={tool['mcp_tool_name'] for tool in inventory['model_tools']}
    planned={tool for question in questions for tool in question['expected_tools']}
    assert planned==public
    assert all(question['prompt'].strip() and question['checks'] for question in questions)
    # Operator-only expected results never become a second system/user message.
    assert not any(word in question['prompt'].lower() for question in questions
                   for word in ('oracle', 'demo_environment', 'seed42', 'simulation_id'))


def test_primary_recipe_uses_fifteen_simple_intentions_without_tool_or_method_instructions():
    contract=json.loads((ROOT/'DEMO/acceptance/scenarios.json').read_text())
    assert contract['model_id']=='gpt-6.1-sol' and contract['reasoning_effort']=='medium'
    assert len(contract['personas'])==5
    questions=[question for person in contract['personas'] for question in person['questions']]
    assert all(len(person['questions'])==3 for person in contract['personas'])
    assert len({question['id'] for question in questions})==15
    assert all(question['id'].startswith('S-') and question['expected_tools']==[] for question in questions)
    assert all(question['checks'] and len(question['prompt'])<320 for question in questions)
    forbidden=('novelty_reason','validate_join','capitalise','après vérification des connaissances',
               'seed42','oracle','simulation_id')
    assert not any(word in question['prompt'].lower() for question in questions for word in forbidden)
    demo=(ROOT/'DEMO/DEMO.md').read_text()
    assert all(question['prompt'] in demo for question in questions)
