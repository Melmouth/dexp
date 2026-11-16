"""A public file view must never change where connector configuration resolves."""
from pathlib import Path

from harness.app import create_app
from harness.config import Config
from harness.connectors import ConnectorRegistry
from harness.graph import GraphSnapshot


def test_public_file_root_preserves_arbitrary_connector_resolution_root(tmp_path):
    configuration = tmp_path/'operator'; configuration.mkdir()
    public = tmp_path/'public'; public.mkdir()
    (configuration/'metadata.txt').write_text('configuration-origin')
    (configuration/'private.csv').write_text('code,label\n7,private-operator-value\n')
    (public/'visible.txt').write_text('business document')
    observed = []
    class Connector:
        capabilities = frozenset({'discover'})
        name = 'metadata'
        def __init__(self, path): self.path=path
        def discover(self):
            return GraphSnapshot(self.name,self.path.read_text(),'2026-11-06T00:00:00Z',(),())
    def factory(name, settings, workspace):
        observed.append(Path(workspace))
        connector = Connector(workspace/settings['location'])
        observed.append(connector)
        return connector
    registry=ConnectorRegistry(); registry.register('custom_metadata',factory)
    config=Config(configuration,tmp_path/'state',grants=('read','legacy'),compatibility=True,
                  sources={'metadata':{'driver':'custom_metadata','location':'metadata.txt'}})
    runtime=create_app(config,connector_registry=registry,public_workspace=public)
    try:
        assert observed[0]==configuration
        assert observed[1].discover().snapshot_id=='configuration-origin'
        assert runtime.call('repository.read',{'path':'visible.txt'}).data['text']=='business document'
        denied=runtime.call('legacy.file_read',{'path':'private.csv'})
        assert not denied.ok
        assert 'private-operator-value' not in str(denied.to_dict())
        assert not runtime.call('repository.read',{'path':'../operator/private.csv'}).ok
    finally:
        runtime.store.close()
