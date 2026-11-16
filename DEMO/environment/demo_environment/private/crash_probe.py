"""Explicit disposable qualification worker: abrupt process termination at real boundaries."""
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

from ..settings import Settings
from .. import pipeline


def main():
    value=json.loads(Path(sys.argv[1]).read_text())
    value['state']=Path(value['state']);value['exports']=Path(value['exports'])
    settings=Settings(**value);phase=sys.argv[2]
    original_publish=pipeline._publish
    original_activate=pipeline.delivery.activate
    def publication(*args,**kwargs):
        if phase=='before_commit':os._exit(72)
        result=original_publish(*args,**kwargs)
        if phase=='after_commit':os._exit(73)
        return result
    def activation(settings,staging):
        if phase=='partial_delivery':
            (staging/'metadata.bundle.json').replace(settings.exports/'metadata.bundle.json')
            os._exit(74)
        original_activate(settings,staging)
        if phase=='after_delivery':os._exit(75)
    with patch('demo_environment.pipeline._publish',side_effect=publication),patch('demo_environment.pipeline.delivery.activate',side_effect=activation):
        with pipeline.operation_lock(settings):pipeline.execute_cycle(settings)
    raise RuntimeError('The requested abrupt process termination was not reached')


if __name__=='__main__':main()
