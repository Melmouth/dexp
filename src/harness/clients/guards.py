"""Shell guidance shared by client adapters, without granting or denying tools.

This preserves the original three warning levels. It is a routing reminder,
not a shell sandbox or proof that a command is safe. No command text is echoed.
"""
from __future__ import annotations

import re
import shlex

SHELL_TOOLS = frozenset({'Bash', 'bash', 'exec_command', 'shell_command', 'shell',
                         'functions.exec_command', 'functions.shell_command',
                         'functions.shell', 'execute', 'exec'})
MAX_COMMAND_CHARACTERS = 65536
_DIRECT_DATA = re.compile(
    r'\b(?:psql|pg_dump|pg_restore|mysql|mysqldump|sqlite3|duckdb|sqlcmd|cqlsh)\b'
    r'|\b(?:psycopg2?|asyncpg|sqlalchemy|pg8000|pymysql|pyodbc|mysql\.connector)\b'
    r'|\b(?:require\s*\(\s*[\'"](?:pg|mysql2?|better-sqlite3)|from\s+[\'"](?:pg|mysql2?))'
    r'|\$\{?(?:[A-Z][A-Z0-9_]*_)?(?:DSN|DATABASE_URL|DB_URL|DATABASE_URI|DB_URI)\b'
    r'|\$\{?(?:PGHOST|PGPORT|PGUSER|PGPASSWORD|PGDATABASE)\b', re.IGNORECASE)
_READ_COMMANDS = frozenset({'cat', 'head', 'tail', 'less', 'wc', 'ls', 'pwd', 'find',
                            'tree', 'grep', 'rg', 'ag', 'date', 'uname', 'which',
                            'type', 'stat', 'jq'})
_READ_GIT = frozenset({'status', 'diff', 'show', 'log', 'rev-parse', 'ls-files'})


def _maintenance(command):
    # Compound commands remain general guidance. A prefix such as `git status;`
    # must never hide the subsequent action or command substitution.
    if any(mark in command for mark in (';', '&', '|', '<', '>', '`', '$(', '\n')):
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    if not words:
        return False
    executable = words[0].rsplit('/', 1)[-1].rsplit('\\', 1)[-1]
    if executable in _READ_COMMANDS:
        # find can run an arbitrary program even without a shell separator.
        return executable != 'find' or not any(x in words for x in ('-exec', '-execdir', '-ok', '-okdir', '-delete'))
    if executable == 'git' and len(words) > 1:
        return words[1] in _READ_GIT
    return executable in ('python', 'python3') and words[1:3] == ['-m', 'json.tool']


def shell_guidance(payload):
    """Return ``(hook_output, status)`` for shell calls, otherwise ``None``.

    Codex's canonical Bash alias and command/cmd/argv adapters are accepted.
    These messages never set permissionDecision, including for direct SQL.
    Runtime permissions and deployment isolation remain the enforcement layer.
    """
    if not isinstance(payload, dict) or payload.get('tool_name') not in SHELL_TOOLS:
        return None
    inputs = payload.get('tool_input')
    inputs = inputs if isinstance(inputs, dict) else {}
    command = inputs.get('command', inputs.get('cmd', ''))
    if isinstance(command, list) and all(isinstance(item, str) for item in command):
        command = ' '.join(command)
    if not isinstance(command, str) or not command.strip():
        return {}, 'shell_empty'
    bounded = command[:MAX_COMMAND_CHARACTERS]
    if _DIRECT_DATA.search(bounded):
        status = 'shell_direct_data_warning'
        message = ('ACCÈS DIRECT AUX DONNÉES DÉTECTÉ DANS LA COMMANDE. '
                   'Tout accès aux sources configurées doit passer par le MCP de Data Explorer, avec ses '
                   'permissions et ses preuves. Annule ce contournement et utilise les capacités '
                   'métier nommées annoncées par harness_capabilities. Si le MCP est indisponible, '
                   'signale la panne ; ne remplace pas le connecteur par un client SQL ou un driver local. '
                   'Ce signal textuel peut aussi provenir d’une recherche dans du code ; vérifie le contexte.')
    elif len(command) <= MAX_COMMAND_CHARACTERS and _maintenance(bounded):
        status = 'shell_maintenance_notice'
        message = ('Commande de lecture ou de maintenance : vérifie si une capacité de Data Explorer '
                   'couvre le besoin. Les données et métadonnées des sources passent par MCP. '
                   'Ce rappel ne vaut pas autorisation supplémentaire ni validation de la commande.')
    else:
        status = 'shell_arbitrary_warning'
        message = ('CODE SHELL ARBITRAIRE : vérifie d’abord les capacités de Data Explorer. '
                   'Utilise une capacité MCP adaptée lorsqu’elle existe. Le profil métier interdit '
                   'les écritures natives et la fabrication de livrables par code. Un développement '
                   'local demande le profil engineering et le mandat correspondant ; il ne doit pas '
                   'servir à contourner un connecteur, les preuves ou une erreur MCP. '
                   'Cette détection est indicative et ne certifie pas l’innocuité du code.')
    return {'hookSpecificOutput': {'hookEventName': 'PreToolUse',
                                   'additionalContext': message}}, status
