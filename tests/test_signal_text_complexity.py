"""Public-text validation rejects secrets without quadratic scheme scanning."""
import json
import subprocess
import sys

import pytest

from harness.graph.signals import validate_public_text


@pytest.mark.parametrize('prefix',['','--','1','+.-','(prefix:','é'])
@pytest.mark.parametrize('url',['https://user:sample-password@catalog.example/object',
    'https://catalog.example/object?api_key=sample-value',
    'https://catalog.example/object?access_token=sample-value'])
def test_punctuation_and_invalid_scheme_prefixes_do_not_hide_credential_material(prefix,url):
    with pytest.raises(ValueError,match='credential'):
        validate_public_text(prefix+url,'fixture SQL')


def test_large_scheme_like_sql_and_long_credential_urls_are_bounded_in_an_isolated_process():
    # A process deadline makes the original quadratic regression fail safely;
    # both a 200k and the maximum 1M source-text contract are exercised. No
    # source/model call or machine-dependent throughput ratio is asserted.
    script='''import json
from harness.graph.signals import validate_public_text
accepted=[]
for size in (200000,1000000):
    text=('a.'*((size+1)//2))[:size]
    accepted.append(validate_public_text(text,'SQL',maximum=1000000)==text)
rejected=[]
for ending in ('://user:sample-pass@host','://host?api_key=sample'):
    try:
        validate_public_text('x'*200000+ending,'SQL',maximum=1000000)
    except ValueError:
        rejected.append(True)
    else:
        rejected.append(False)
print(json.dumps({'accepted':accepted,'rejected':rejected}))
'''
    completed=subprocess.run([sys.executable,'-c',script],capture_output=True,text=True,timeout=5,check=True)
    assert json.loads(completed.stdout)=={'accepted':[True,True],'rejected':[True,True]}
    assert not completed.stderr
