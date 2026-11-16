"""Model/effort receipts must cover the current MCP catalogue, not just the base profile.

These are synthetic local receipts exercising real admission. No native process,
account, source or inference is contacted.
"""
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path

import pytest

from harness.product.frontend_catalog import model_catalog, selected_profile
from harness.product.native_policy import ProviderAdmissionError, file_sha256, sanitize_codex_catalog
from harness.product.providers import ProviderManager

from test_native_private_demo import candidate


MODELS=('gpt-6.1-sol','gpt-6-astra')
EFFORTS=('low','medium','high','xhigh','max')


def manager(tmp_path, selection_tool_count):
    profile=candidate(tmp_path,'codex-cli 0.167.0',tool_count=79)
    profile.catalog.write_text(json.dumps(sanitize_codex_catalog({'models':[{'slug':name} for name in MODELS]})))
    base=json.loads(profile.qualification.read_text())
    base.update(model='gpt-6-astra',catalog_sha256=file_sha256(profile.catalog))
    profile.qualification.write_text(json.dumps(base))
    profile=replace(profile,model='gpt-6-astra',catalog_sha256=file_sha256(profile.catalog),
                    qualification_sha256=file_sha256(profile.qualification))
    descriptors=[]
    for model_id in MODELS:
        receipts=[]
        for effort in EFFORTS:
            proof=deepcopy(base)
            names=profile.settings['mcp_tool_names']
            if selection_tool_count==78:
                names=[name for name in names if name!='harness_read_result']
            proof.update(model=model_id,model_options={'reasoning_effort':effort},
                tool_count=selection_tool_count,tool_names=['mcp__harness.'+name for name in names])
            proof['checks'].update(model_applied=True,model_options_applied=True)
            path=tmp_path/f'{model_id}-{effort}.json'
            path.write_text(json.dumps(proof))
            receipts.append({'model_options':{'reasoning_effort':effort},
                'qualification':str(path),'qualification_sha256':file_sha256(path)})
        descriptors.append({'id':model_id,'label':model_id,'is_default':model_id=='gpt-6-astra',
            'options':[{'id':'reasoning_effort','label':'Raisonnement','role':'reasoning','type':'select',
                'default':'high','options':[{'value':effort,'label':effort} for effort in EFFORTS]}],
            'qualified_selections':receipts})
    configuration={'instances':[{'id':'codex-demo','driver_kind':'codex','label':'Codex',
        'connection_mode':'native_subscription','billing_mode':'subscription','models':descriptors}]}
    return ProviderManager(profiles={'codex':profile},private_local_demo=True,frontend_catalog=configuration)


@pytest.mark.parametrize('selection_tool_count',[78,79])
@pytest.mark.parametrize('model_id',MODELS)
@pytest.mark.parametrize('effort',EFFORTS)
def test_current_base_profile_does_not_admit_stale_model_or_effort_receipts(tmp_path,selection_tool_count,model_id,effort):
    providers=manager(tmp_path,selection_tool_count)
    assert providers.status()['providers']['codex']['status']=='private_local_demo'
    instance=providers.frontend_catalog['instances'][0]
    model=next(item for item in instance['models'] if item['id']==model_id)
    receipt=next(item for item in model['qualified_selections'] if item['model_options']=={'reasoning_effort':effort})
    before=Path(receipt['qualification']).read_bytes()
    if selection_tool_count==78:
        with pytest.raises(ProviderAdmissionError) as error:
            selected_profile(providers,instance,model,{'reasoning_effort':effort})
        assert error.value.code=='private_demo_qualification_incomplete'
    else:
        selected=selected_profile(providers,instance,model,{'reasoning_effort':effort})
        assert selected.model==model_id and selected.model_options=={'reasoning_effort':effort}
        assert selected.verify(private_local_demo=True)['tool_count']==79
    assert Path(receipt['qualification']).read_bytes()==before


@pytest.mark.parametrize('selection_tool_count',[78,79])
def test_frontend_catalogue_reports_both_models_default_selection_from_its_own_receipt(tmp_path,selection_tool_count):
    providers=manager(tmp_path,selection_tool_count)
    public=model_catalog(providers,'local-user','workspace')
    instance=public['instances'][0]
    assert instance['status']==('ready' if selection_tool_count==79 else 'unavailable')
    assert {item['id'] for item in instance['models']}==set(MODELS)
    assert all(item['qualified']==(selection_tool_count==79) for item in instance['models'])
    if selection_tool_count==78:
        assert {item['disabled_reason'] for item in instance['models']}=={'private_demo_qualification_incomplete'}
    else:
        assert all('disabled_reason' not in item for item in instance['models'])
