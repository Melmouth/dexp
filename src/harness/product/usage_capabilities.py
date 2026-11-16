"""The historical usage tools read authenticated product telemetry only.

No transcript discovery, operator home, codeburn execution or implicit provider
billing probe is part of the product path. Native and API measurements share
the same persisted actor/session ownership and unknown costs remain unknown.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
import json

from harness.core import Failure, Result

from .frontend_usage import usage_summary
from .store import ProductError


TOOLS = frozenset({'usage_session_cost', 'usage_report', 'usage_top_sessions',
                   'usage_compare_codeburn', 'usage_refresh_cache'})


def usage_capability_overrides(runtime, store, binding):
    user_id, workspace_id, session_id = (binding[key] for key in ('user_id', 'workspace_id', 'session_id'))

    def authorize():
        return store.authorize_session(session_id, user_id)

    def period(arguments):
        days = arguments.get('days', 30)
        if type(days) is not int or not 0 <= days <= 36600:
            raise ValueError('days must be between zero and 36600')
        return days, store.clock() - days * 86400 if days else None

    def personal_scope_allowed():
        root_id = store.file_session_scope(session_id, user_id)
        root = store.session(root_id, user_id)
        with store.read_db() as db:
            shared = db.execute("SELECT 1 FROM collab_session_shares WHERE session_id=? AND status='active' LIMIT 1",
                                (root_id,)).fetchone()
        return root['user_id'] == user_id and shared is None

    def summary(since=None, until=None, *, target_session=session_id, personal=False):
        authorize()
        if personal and not personal_scope_allowed():
            raise ProductError('usage_scope_changed', 'La conversation a été partagée ; recommencez avec son périmètre limité.', 409)
        value = usage_summary(store, user_id, workspace_id, session_id=target_session,
                              observed_after=since, observed_before=until)
        authorize()
        if personal and not personal_scope_allowed():
            raise ProductError('usage_scope_changed', 'La portée de partage a changé pendant la lecture.', 409)
        return value

    def observed_sessions(since, *, target_session=None):
        conditions, parameters = ['user_id=?', 'workspace_id=?', "kind='usage'"], [user_id, workspace_id]
        if target_session is not None:
            conditions.append('session_id=?')
            parameters.append(target_session)
        if since is not None:
            conditions.append('observed_at>=?')
            parameters.append(since)
        with store.read_db() as db:
            rows = db.execute('SELECT session_id,observed_at,content FROM frontend_usage_samples WHERE '
                              + ' AND '.join(conditions) + ' ORDER BY id LIMIT 10001', parameters).fetchall()
        return rows, len(rows) > 10000

    def handler(name, arguments, context):
        authorize()
        personal = personal_scope_allowed()
        scope = 'current_actor_workspace_personal_activity' if personal else 'current_actor_current_conversation'
        if name == 'usage_compare_codeburn':
            return Result(ok=False, error=Failure('independent_usage_collector_unavailable',
                'Aucun collecteur indépendant de consommation n’est configuré pour ce parcours. '
                'Les mesures serveur restent disponibles ; aucun transcript de l’opérateur n’a été consulté.'))
        if name == 'usage_session_cost':
            requested = arguments.get('session_id') or session_id
            if requested != session_id:
                if not personal:
                    return Result(ok=False, error=Failure('usage_session_scope_denied',
                        'Depuis une conversation partagée, cette analyse porte uniquement sur la conversation courante.'))
                other = store.session(requested, user_id)
                if other['user_id'] != user_id or other['workspace_id'] != workspace_id:
                    return Result(ok=False, error=Failure('usage_session_scope_denied',
                        'Cette session n’appartient pas à votre activité privée dans cet espace.'))
            return Result(data={'format': 'product_usage', 'schema_version': 1, 'tool': name, 'scope_policy': scope,
                                **summary(target_session=requested, personal=personal)})
        days, since = period(arguments) if name != 'usage_refresh_cache' else (0, None)
        target = None if personal else session_id
        value = summary(since, target_session=target, personal=personal)
        data = {'format': 'product_usage', 'schema_version': 1, 'tool': name, 'scope_policy': scope,
                'period': {'days': days, 'since': since, 'until': store.clock()}, **value}
        limitations = [] if personal else [
            'Cette conversation est partagée : les rapports restent limités à votre utilisation de cette conversation. '
            'Ouvrez une conversation privée pour consulter votre activité personnelle complète.']
        if name == 'usage_refresh_cache':
            data.update(status='current', cache='authoritative_server_measurements_no_transcript_cache',
                        invalidated_transcript_entries=0)
        elif name == 'usage_top_sessions':
            limit, sort_by = arguments.get('limit', 10), arguments.get('sort_by', 'cost')
            if type(limit) is not int or not 1 <= limit <= 1000 or sort_by not in ('cost', 'tokens', 'calls'):
                raise ValueError('Unsupported usage ranking')
            rows, partial = observed_sessions(since, target_session=target)
            rows = [row for row in rows[:10000] if (personal or row['session_id'] == session_id)
                    and (since is None or row['observed_at'] >= since)]
            ids = sorted({row['session_id'] for row in rows})
            sessions = []
            for identifier in ids:
                report = summary(since, target_session=identifier, personal=personal)
                receipts = [json.loads(row['content']) for row in rows if row['session_id'] == identifier]
                api_only = receipts and all(receipt.get('source') in {
                    'openai_responses.api', 'anthropic_messages.api', 'litellm.api'}
                    and receipt.get('mode') == 'delta' for receipt in receipts)
                try:
                    visible = store.session(identifier, user_id)
                    title = visible['title']
                except ProductError:
                    title = None
                sessions.append({'session_id': identifier, 'title': title, 'usage': report['usage'],
                    'cost': report['cost'], 'inference_calls': len(receipts) if api_only else None,
                    'calls_coverage': 'api_requests_with_usage_receipts' if api_only else 'unavailable'})
            currencies = {item['cost']['currency'] for item in sessions if item['cost'].get('amount') is not None}
            def rank(item):
                if sort_by == 'cost':
                    return item['cost'].get('amount') if len(currencies) <= 1 else None
                if sort_by == 'calls':
                    return item['inference_calls']
                counters = item['usage']
                return (counters['input_tokens'] + counters['output_tokens']
                        if counters.get('input_tokens') is not None and counters.get('output_tokens') is not None else None)
            sessions.sort(key=lambda item: (rank(item) is not None, rank(item) or 0), reverse=True)
            data.update(sessions=sessions[:limit], sort_by=sort_by, truncated=partial or len(sessions) > limit,
                        ranking_status='partial' if partial or any(rank(item) is None for item in sessions) else 'observed',
                        ranking_basis='observed_measures_not_provider_invoice')
            if len(currencies) > 1 and sort_by == 'cost':
                data['by_currency'] = {currency: sorted([item for item in sessions if item['cost']['currency'] == currency],
                    key=lambda item: item['cost'].get('amount') or 0, reverse=True)[:limit] for currency in sorted(currencies)}
                limitations.append('Les coûts de devises différentes ne sont pas classés entre eux.')
            limitations.append('Les appels sont comptés uniquement pour les requêtes API possédant une mesure de consommation ; '
                               'ils restent inconnus pour les compteurs natifs cumulés.')
        elif name == 'usage_report':
            group = arguments.get('group_by', 'day') or 'day'
            if group not in ('day', 'project', 'both', 'none'):
                raise ValueError('Unsupported usage grouping')
            data['group_by'] = group
            if group in ('project', 'both'):
                data['by_project'] = [{'workspace_id': workspace_id, 'usage': value['usage'], 'cost': value['cost']}]
            if group in ('day', 'both'):
                rows, partial = observed_sessions(since, target_session=target)
                dates = sorted({datetime.fromtimestamp(row['observed_at'], timezone.utc).date()
                    for row in rows[:10000] if (personal or row['session_id'] == session_id)
                    and (since is None or row['observed_at'] >= since)})
                data['by_day'] = []
                for day in dates:
                    start = datetime.combine(day, datetime.min.time(), timezone.utc).timestamp()
                    report = summary(max(start, since) if since is not None else start, start + 86400,
                                     target_session=target, personal=personal)
                    data['by_day'].append({'day': day.isoformat(), 'usage': report['usage'], 'cost': report['cost'],
                                           'limits': report['limits']})
                data['day_timezone'] = 'UTC'
                if partial:
                    limitations.append('La ventilation quotidienne dépasse la fenêtre de lecture disponible ; elle est partielle.')
        if limitations:
            data['limitations'] = limitations
        authorize()
        if personal and not personal_scope_allowed():
            return Result(ok=False, error=Failure('usage_scope_changed', 'La portée de partage a changé pendant la lecture.'))
        return Result(data=data)

    overrides = {}
    descriptions = {
        'usage_session_cost': 'Consulter vos tokens et coûts d’une conversation ; les autres sessions personnelles ne sont accessibles que depuis une conversation privée dans le même espace.',
        'usage_report': 'Agréger votre activité personnelle de cet espace par période ; une conversation partagée reste limitée à sa propre activité.',
        'usage_top_sessions': 'Classer vos sessions personnelles de cet espace selon les mesures disponibles, depuis une conversation privée ; les devises et mesures inconnues restent distinctes.',
        'usage_compare_codeburn': 'Comparer les mesures à un collecteur indépendant qualifié ; signaler son absence sans lire de transcripts globaux.',
        'usage_refresh_cache': 'Relire les mesures serveur actuelles de cette conversation ; aucun cache de transcripts global n’est consulté ni purgé.',
    }
    for short in TOOLS:
        name = 'legacy.' + short
        try:
            capability = runtime.registry.get(name)
        except (KeyError, ValueError):
            continue
        schema = deepcopy(capability.input_schema)
        properties = schema.get('properties', {})
        if 'days' in properties:
            properties['days'].update(minimum=0, maximum=36600)
        if 'group_by' in properties:
            properties['group_by']['enum'] = ['day', 'project', 'both', 'none']
        if 'limit' in properties:
            properties['limit'].update(minimum=1, maximum=1000)
        if 'sort_by' in properties:
            properties['sort_by']['enum'] = ['cost', 'tokens', 'calls']
        from harness.results.product_usage import product_usage_schema
        overrides[name] = replace(capability, handler=lambda arguments, context, short=short:
                                   handler(short, arguments, context),
            input_schema=schema, description=descriptions[short],
            output_schema=product_usage_schema(short) or capability.output_schema)
    return overrides
