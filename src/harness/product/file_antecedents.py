"""Explicit file anaphora anchored to one visible, completed conversation turn."""
from __future__ import annotations

from pathlib import PurePosixPath
import re


def reference_kind(text):
    """Recognize bounded references, without treating an inventory as a request."""
    from .methodology_intent import normalized

    text=normalized(text)
    plural=bool(re.search(r'\b(?:ces|these|those)\s+(?:fichiers|documents|files|documents)\b',text))
    singular=bool(re.search(r'\b(?:(?:ce|cet)\s+(?:fichier|document)|(?:this|that)\s+(?:file|document))\b',text))
    workbook=bool(re.search(r'\b(?:(?:ce|le|au|du)\s+classeur|(?:this|that|the)\s+workbook)\b',text))
    return {'plural':plural,'singular':singular,'workbook':workbook} if plural or singular or workbook else None


def previous_outputs(repository,session_id,actor,task_id,text,*,limit):
    """Pin paths before model execution, using server journal and artifact provenance.

    Only the immediately preceding completed visible final may supply this
    reference. A prior turn without outputs never selects an older batch.
    """
    kind=reference_kind(text)
    if kind is None:return None
    unresolved={'paths':[],'unresolved':['previous_file_context_unavailable']}
    if not task_id:return unresolved
    repository._access(session_id,actor,'document.read')
    with repository.store.read_db() as database:
        boundary=database.execute("SELECT sequence FROM events WHERE session_id=? AND task_id=? "
            "AND type='user.message' ORDER BY sequence LIMIT 1",(session_id,task_id)).fetchone()
        if boundary is None:return unresolved
        previous=database.execute("""SELECT e.task_id FROM events e JOIN tasks t ON t.id=e.task_id
            WHERE e.session_id=? AND t.session_id=e.session_id AND e.type='assistant.final'
            AND t.status='completed' AND e.sequence<?
            AND (NOT EXISTS(SELECT 1 FROM product_event_audiences a WHERE a.sequence=e.sequence)
                OR EXISTS(SELECT 1 FROM product_event_audiences a WHERE a.sequence=e.sequence AND a.actor_id=?))
            ORDER BY e.sequence DESC LIMIT 1""",(session_id,boundary['sequence'],actor)).fetchone()
        if previous is None:return unresolved
        rows=database.execute("""SELECT p.path FROM private_artifacts p
            WHERE p.session_id=? AND p.task_id=? AND p.status='ready' AND p.path IS NOT NULL
            AND NOT EXISTS(SELECT 1 FROM private_artifacts n WHERE n.session_id=p.session_id
                AND n.task_id=p.task_id AND n.path=p.path AND n.status='ready' AND n.path_version>p.path_version)
            ORDER BY p.path LIMIT ?""",(session_id,previous['task_id'],limit+1)).fetchall()
    repository._access(session_id,actor,'document.read')
    if len(rows)>limit:return {'paths':[],'unresolved':['previous_file_target_limit_exceeded']}
    paths=[row['path'] for row in rows]
    workbooks=[path for path in paths if PurePosixPath(path).suffix.lower()=='.xlsx']
    if kind['workbook'] and len(workbooks)!=1:
        return {'paths':[],'unresolved':['previous_workbook_ambiguous']}
    if not kind['plural']:
        paths=workbooks if kind['workbook'] else paths
        if len(paths)!=1:return {'paths':[],'unresolved':['previous_file_reference_ambiguous']}
    if not paths:return unresolved
    return {'paths':paths,'unresolved':[],'source_task_id':previous['task_id']}


def current_output_heads(database,session_id,paths):
    """Read exact selected paths inside the caller's existing transaction."""
    marks=','.join('?' for _ in paths)
    return [dict(row) for row in database.execute("""SELECT p.id,p.name,p.path,p.path_version,p.sha256
        FROM private_artifacts p WHERE p.session_id=? AND p.path IN ("""+marks+""") AND p.status='ready'
        AND NOT EXISTS(SELECT 1 FROM private_artifacts n WHERE n.session_id=p.session_id
            AND n.path=p.path AND n.status='ready' AND n.path_version>p.path_version)
        ORDER BY p.path""",(session_id,*paths)).fetchall()]
