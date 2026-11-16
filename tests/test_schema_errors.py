"""Invalid finite choices are actionable without reflecting private input."""
import pytest

from harness.core.registry import ValidationError, validate


def test_invalid_choice_lists_public_options_but_never_the_supplied_value():
    with pytest.raises(ValidationError) as error:
        validate('PRIVATE USER VALUE', {'type': 'string', 'enum': ['rule', 'warning', 'tip']}, '$.category')
    text = str(error.value)
    assert '$.category' in text and '"rule"' in text and '"warning"' in text and '"tip"' in text
    assert 'PRIVATE USER VALUE' not in text


@pytest.mark.parametrize('choices', [['x' * 10_000], list(range(1000)), [{'private': 'value'}]])
def test_complex_or_large_choices_keep_errors_bounded(choices):
    with pytest.raises(ValidationError) as error:
        validate('PRIVATE USER VALUE', {'enum': choices})
    text = str(error.value)
    assert len(text) < 200 and 'capability schema' in text
    assert 'PRIVATE USER VALUE' not in text and 'private' not in text
