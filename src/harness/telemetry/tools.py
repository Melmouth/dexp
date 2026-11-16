"""Cost and usage operations over explicitly scoped persistent registries."""
from __future__ import annotations

from . import usage_render as render
from .codeburn_bridge import CodeburnBridge, compare_models
from .cost_registry import CostRegistry
from .usage_tracker import UsageTracker
from harness.results.capture import record


TOOLS = frozenset({'cost_lookup', 'cost_set_price', 'cost_set_rse_factor',
    'cost_set_carbon_intensity', 'cost_rse_report', 'usage_session_cost',
    'usage_report', 'usage_top_sessions', 'usage_compare_codeburn', 'usage_refresh_cache'})


class UsageTools:
    def __init__(self, state, transcripts):
        self.state, self.transcripts = state, transcripts
        self._registry = None
        self._tracker = None
        self._codeburn = None

    @property
    def registry(self):
        if self._registry is None:
            self._registry = CostRegistry(str(self.state / 'costs.sqlite3'))
        return self._registry

    @property
    def tracker(self):
        if self.transcripts is None:
            raise ValueError('No authorized transcript directory is configured')
        if self._tracker is None:
            self._tracker = UsageTracker(self.registry, self.transcripts / 'projects')
        return self._tracker

    def call(self, name, arguments):
        args = dict(arguments)
        registry = self.registry
        if name == 'cost_lookup':
            model, platform = args.get('model', ''), args.get('platform', 'api')
            if not model.strip():
                prices, stats = registry.list_prices(), registry.stats()
                record('prices', prices)
                record('stats', stats)
                return render.render_price_table(prices, stats)
            price = registry.get_price(model, platform)
            record('price', {'requested_model': model, 'resolved_model': registry.resolve_model_key(model),
                'requested_platform': platform, 'available': price is not None, 'value': price})
            record('rse', registry.get_rse(model, platform))
            if price is None:
                record('limitations', ['Model pricing is unavailable; missing rates are never treated as zero.'])
                return 'Tarif absent du référentiel ; les tokens restent comptabilisés sans valorisation.'
            return f'Tarif {price.model_key} — {price.currency}, plateforme {price.platform}. Source : {price.source}'
        if name == 'cost_set_price':
            for key in ('cache_write_5m_per_mtok', 'cache_write_1h_per_mtok', 'cache_read_per_mtok'):
                if key in args and args[key] < 0:
                    args[key] = None
            result = registry.set_price(**args)
            record('mutation', {'operation': name, 'result': result})
            return 'Tarif enregistré.'
        if name == 'cost_set_rse_factor':
            for key in ('wh_per_mtok_input', 'wh_per_mtok_output', 'water_l_per_mtok', 'gco2e_per_mtok_fixed'):
                if key in args and args[key] < 0:
                    args[key] = None
            result = registry.set_rse(**args)
            record('mutation', {'operation': name, 'result': result})
            return 'Facteurs environnementaux enregistrés.'
        if name == 'cost_set_carbon_intensity':
            args['year'] = args.get('year') or None
            registry.set_carbon_intensity(**args)
            record('mutation', {'operation': name, **args})
            return 'Intensité carbone enregistrée.'
        if name == 'cost_rse_report':
            rse, carbon = registry.list_rse(), registry.list_carbon_intensity()
            record('rse', rse)
            record('carbon_intensities', carbon)
            return render.render_rse(rse, carbon)
        tracker = self.tracker
        days = args.get('days', 30)
        period = 'Tout l’historique' if days == 0 else f'{days} derniers jours'
        if name == 'usage_session_cost':
            aggregate, sid, method = tracker.session_usage(args.get('session_id', ''))
            for key, value in [('aggregate', aggregate), ('session_id', sid), ('selection_method', method), ('user', tracker.user)]:
                record(key, value)
            return render.render_session(aggregate, sid, method, tracker.user)
        if name == 'usage_report':
            mode = (args.get('group_by') or 'day').strip().lower()
            if mode not in {'day', 'project', 'both', 'none'}:
                raise ValueError('Unsupported grouping')
            aggregate = tracker.report(days=days)
            by_day = tracker.by_day(days=days) if mode in {'day', 'both'} else None
            by_project = tracker.by_project(days=days) if mode in {'project', 'both'} else None
            for key, value in [('aggregate', aggregate), ('user', tracker.user), ('period', period), ('by_day', by_day), ('by_project', by_project)]:
                if value is not None:
                    record(key, value)
            return render.render_report(aggregate, tracker.user, period, by_day=by_day, by_project=by_project)
        if name == 'usage_top_sessions':
            sessions = tracker.by_session(days=days)
            order, limit = args.get('sort_by', 'cost'), max(1, args.get('limit', 10))
            fields = {'cost': 'cost_usd', 'tokens': 'total_tokens', 'calls': 'api_calls'}
            if order not in fields:
                raise ValueError('Unsupported ranking')
            ranked = sorted(sessions.items(), key=lambda value: (-getattr(value[1], fields[order]), value[0]))
            record('sessions', [{'session_id': key, 'aggregate': value} for key, value in ranked[:limit]])
            record('selection', {'user': tracker.user, 'period': period, 'limit': limit, 'sort_by': order,
                                 'total_sessions': len(sessions), 'truncated': len(sessions) > limit})
            return render.render_top_sessions(sessions, tracker.user, period, limit, order)
        if name == 'usage_compare_codeburn':
            if self._codeburn is None:
                self._codeburn = CodeburnBridge(claude_dir=self.transcripts)
            aggregate = tracker.report(days=days)
            external = self._codeburn.export(days=days)
            rows = compare_models(aggregate.models, external) if external.available else []
            record('comparison', {'rows': rows, 'internal_total': aggregate.cost_usd, 'external': external, 'period': period})
            return render.render_comparison(rows, aggregate.cost_usd, external, period)
        if name == 'usage_refresh_cache':
            forgotten = tracker.invalidate_cache()
            self._codeburn = None
            record('cache', {'forgotten_files': forgotten, 'codeburn_cache_cleared': True, 'scan': tracker.scan_stats()})
            return 'Cache de consommation actualisé.'
        raise ValueError('Unknown usage operation')
