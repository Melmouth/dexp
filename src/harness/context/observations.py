"""Reassemble only public connector signals already captured by this receipt."""
from __future__ import annotations

import base64
import hashlib
import json

from harness.core import StoreError
from harness.core.store import digest
from harness.graph import observation_from_dict
from harness.graph.generations import MAX_GENERATION_BYTES
from harness.graph.models import MAX_SNAPSHOT_BYTES


def read_observation(store, result, evidence_id):
    if evidence_id not in result.evidence_ids:
        raise StoreError('evidence_scope_denied','Cette preuve n’appartient pas au résultat accessible.')
    first=store.get_evidence(evidence_id)
    if digest(first['data'])!=first['sha256']:
        raise StoreError('observation_integrity_failed','La preuve enregistrée a été altérée.')
    payload=first['data']
    collection=payload.get('collection') if isinstance(payload,dict) else None
    if not isinstance(collection,dict):
        raise StoreError('observation_unavailable','Cette preuve ne contient pas de signal connecteur public.')
    try:
        if first['source']=='connector.observation':
            observation=payload['observation']
            snapshot=observation_from_dict(observation)
            checksum=snapshot.digest
        elif first['source']=='connector.observation.fragment':
            count=payload.get('parts')
            if type(count) is not int or not 1<=count<=20000:
                raise ValueError('Invalid fragment count')
            parts={}
            total=0
            for identifier in result.evidence_ids:
                entry=store.get_evidence(identifier)
                if digest(entry['data'])!=entry['sha256']:
                    raise ValueError('Evidence checksum mismatch')
                data=entry['data']
                if (entry['source']!='connector.observation.fragment' or not isinstance(data,dict)
                        or data.get('collection')!=collection):
                    continue
                index=data.get('part')
                if (data.get('encoding')!='base64-utf8' or data.get('parts')!=count
                        or type(index) is not int or not 0<=index<count or index in parts):
                    raise ValueError('Invalid fragment membership')
                raw=base64.b64decode(data['content'],validate=True)
                total+=len(raw)
                if total>(MAX_GENERATION_BYTES if collection.get('format')=='graph-generation-v1' else MAX_SNAPSHOT_BYTES):
                    raise ValueError('Observation exceeds storage contract')
                parts[index]=raw
            if len(parts)!=count:
                raise ValueError('Incomplete observation')
            raw=b''.join(parts[index] for index in range(count))
            checksum=hashlib.sha256(raw).hexdigest()
            observation=json.loads(raw)
            if observation_from_dict(observation).digest!=checksum:
                raise ValueError('Noncanonical observation')
        else:
            raise ValueError('Unsupported evidence source')
        if checksum!=collection.get('sha256'):
            raise ValueError('Observation hash mismatch')
    except (ValueError,KeyError,TypeError,UnicodeError):
        raise StoreError('observation_integrity_failed',
                         'L’intégrité du signal enregistré ne peut pas être confirmée.') from None
    return {'observation':observation,'collection':collection},checksum
