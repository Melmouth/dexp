"""Explicit codeburn adapter and independently observed usage comparison."""
from __future__ import annotations
import json
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Optional
from harness.telemetry.usage_tracker import resolve_claude_dir
from harness.telemetry.cost_registry import normalize_model
_BINARY_CANDIDATES = ('codeburn',)
EXPORT_TIMEOUT_SECONDS = 180

def codeburn_model_to_key(label: str) -> str:
    """Traduit un libellé codeburn en clé de modèle du référentiel.

    Codeburn affiche des libellés lisibles (« Opus 4.6 ») là où le référentiel
    indexe des identifiants techniques (« claude-opus-4-6 »).
    """
    text = (label or '').strip().lower()
    if not text:
        return ''
    if text.startswith('claude'):
        return normalize_model(text)
    return normalize_model('claude-' + text.replace(' ', '-'))

@dataclass
class CodeburnResult:
    """Sortie du pont : soit des données, soit un motif d'indisponibilité."""
    available: bool
    reason: str = ''
    binary: str = ''
    version: str = ''
    data: Optional[dict[str, Any]] = None

    @property
    def models(self) -> list[dict[str, Any]]:
        """Ventilation par modèle, toutes périodes confondues."""
        if not self.data:
            return []
        rows: list[dict[str, Any]] = []
        for period in self.data.get('periods') or []:
            rows.extend(period.get('models') or [])
        return rows

    @property
    def summary(self) -> dict[str, Any]:
        rows = (self.data or {}).get('summary') or []
        return rows[0] if rows else {}

    @property
    def sessions(self) -> list[dict[str, Any]]:
        return (self.data or {}).get('sessions') or []

class CodeburnBridge:
    """Invoque ``codeburn export`` pour le compte courant et met en cache.

    Le cache est fourni par l'appelant (``SessionCache``) pour partager la
    politique de TTL du reste du serveur MCP. Sans cache, chaque appel relance
    l'export.
    """

    def __init__(self, cache: Any=None, claude_dir: Optional[str | Path]=None, binary: str='') -> None:
        self._cache = cache
        self._claude_dir = Path(claude_dir) if claude_dir else resolve_claude_dir()
        self._binary = binary or self._find_binary()

    @staticmethod
    def _find_binary() -> str:
        for candidate in _BINARY_CANDIDATES:
            found = shutil.which(candidate)
            if found:
                return found
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate
        return ''

    @property
    def binary(self) -> str:
        return self._binary

    def version(self) -> str:
        """Version de l'exécutable, ou chaîne vide s'il est injoignable."""
        if not self._binary:
            return ''
        try:
            proc = subprocess.run([self._binary, '--version'], capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.SubprocessError):
            return ''
        return (proc.stdout or proc.stderr or '').strip().splitlines()[0] if proc.stdout or proc.stderr else ''

    def export(self, days: int=30, date_from: str='', date_to: str='') -> CodeburnResult:
        """Lance un export JSON sur la période demandée.

        Ne lève jamais : toute défaillance (binaire absent, délai dépassé, JSON
        illisible) ressort en ``available=False`` avec un motif lisible. La
        mesure interne reste utilisable sans ce second avis.
        """
        if not self._binary:
            return CodeburnResult(available=False, reason='exécutable codeburn introuvable — cherché : ' + ', '.join(_BINARY_CANDIDATES))
        if not self._claude_dir.is_dir():
            return CodeburnResult(available=False, binary=self._binary, reason=f'répertoire de transcripts absent : {self._claude_dir}')
        today = date.today()
        start = date_from or (today - timedelta(days=max(days, 0))).isoformat()
        end = date_to or today.isoformat()
        cache_key = ('codeburn_export', str(self._claude_dir), start, end)
        if self._cache is not None:
            cached = self._cache.get(cache_key)
            if cached is not None:
                return cached
        env = dict(os.environ)
        env['CLAUDE_CONFIG_DIR'] = str(self._claude_dir)
        with tempfile.TemporaryDirectory(prefix='codeburn_') as tmp:
            target = Path(tmp) / 'export'
            try:
                proc = subprocess.run([self._binary, 'export', '--format', 'json', '--from', start, '--to', end, '-o', str(target)], capture_output=True, text=True, env=env, timeout=EXPORT_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                return CodeburnResult(available=False, binary=self._binary, reason=f'export interrompu après {EXPORT_TIMEOUT_SECONDS} s')
            except OSError as exc:
                return CodeburnResult(available=False, binary=self._binary, reason=f'lancement impossible : {exc}')
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or '').strip()[:400]
                return CodeburnResult(available=False, binary=self._binary, reason=f'codeburn a échoué (code {proc.returncode}) : {detail}')
            produced = target.with_suffix('.json')
            if not produced.is_file():
                candidates = sorted(Path(tmp).glob('*.json'))
                if not candidates:
                    return CodeburnResult(available=False, binary=self._binary, reason="aucun fichier JSON produit par l'export")
                produced = candidates[0]
            try:
                data = json.loads(produced.read_text(encoding='utf-8'))
            except (OSError, ValueError) as exc:
                return CodeburnResult(available=False, binary=self._binary, reason=f'export illisible : {exc}')
        result = CodeburnResult(available=True, binary=self._binary, data=data)
        if self._cache is not None:
            self._cache.put(cache_key, result)
        return result

def compare_models(internal_models: dict[str, Any], codeburn: CodeburnResult) -> list[dict[str, Any]]:
    """Aligne la ventilation par modèle des deux mesures.

    ``internal_models`` est le dictionnaire ``UsageAggregate.models``. Le
    résultat liste tous les modèles vus d'un côté ou de l'autre, avec l'écart
    de coût et d'appels. Un modèle présent en interne et absent chez codeburn
    est un angle mort de ce dernier — c'est le cas d'Opus 5.
    """
    rows: dict[str, dict[str, Any]] = {}
    for key, agg in internal_models.items():
        rows[key] = {'model_key': key, 'interne_appels': agg.api_calls, 'interne_cout': agg.cost_usd, 'interne_tokens': agg.total_tokens, 'codeburn_appels': None, 'codeburn_cout': None, 'codeburn_tokens': None}
    for row in codeburn.models:
        key = codeburn_model_to_key(str(row.get('Model', '')))
        entry = rows.setdefault(key, {'model_key': key, 'interne_appels': None, 'interne_cout': None, 'interne_tokens': None})
        tokens = sum((int(row.get(name) or 0) for name in ('Input Tokens', 'Output Tokens', 'Cache Read Tokens', 'Cache Write Tokens')))
        entry['codeburn_appels'] = int(row.get('API Calls') or 0)
        entry['codeburn_cout'] = float(row.get('Cost (USD)') or 0.0)
        entry['codeburn_tokens'] = tokens
    for entry in rows.values():
        interne = entry.get('interne_cout')
        externe = entry.get('codeburn_cout')
        if interne is not None and externe is not None:
            entry['ecart_usd'] = interne - externe
            entry['ecart_pct'] = (interne - externe) / externe * 100.0 if externe else None
        else:
            entry['ecart_usd'] = None
            entry['ecart_pct'] = None
    return sorted(rows.values(), key=lambda e: -(e.get('interne_cout') or e.get('codeburn_cout') or 0.0))
