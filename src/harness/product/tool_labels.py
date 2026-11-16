"""One functional label per tool, shared by live projection and history.

Names remain unchanged in receipts and details. This presentation vocabulary does
not grant a capability or declare that an unconfigured source is available.
"""
from __future__ import annotations

import re


TOOL_LABELS = {
    'profile_table': 'Profiler la table',
    'profile_column': 'Profiler la colonne',
    'value_distribution': 'Mesurer la répartition des valeurs',
    'check_freshness': 'Vérifier la fraîcheur des données',
    'check_duplicates': 'Détecter les doublons',
    'check_nulls': 'Mesurer les valeurs manquantes',
    'check_scd2_consistency': 'Contrôler les périodes d’historisation',
    'check_cardinality': 'Mesurer la cardinalité de la jointure',
    'check_orphans': 'Détecter les lignes sans correspondance',
    'find_join_columns': 'Rechercher les clés de rapprochement possibles',
    'km_lookup': 'Consulter la définition des relations métier',
    'km_add': 'Enregistrer une relation métier versionnée',
    'km_delete': 'Supprimer une relation métier',
    'km_list': 'Lister les relations métier enregistrées',
    'km_stats': 'Mesurer la couverture des relations métier',
    'km_find_path': 'Rechercher un chemin entre les tables',
    'km_healthcheck': 'Contrôler la santé des relations métier',
    'km_health_report': 'Lire le bilan de santé des relations métier',
    'search_columns': 'Rechercher des colonnes dans le catalogue',
    'column_index_stats': 'Vérifier la couverture de l’index de colonnes',
    'doc_add': 'Enregistrer une annotation métier',
    'doc_confirm': 'Confirmer une annotation métier',
    'doc_delete': 'Supprimer une annotation métier',
    'doc_lookup': 'Lire les annotations de l’objet',
    'doc_search': 'Rechercher une annotation métier',
    'execute_sql': 'Interroger les données',
    'describe_schema': 'Décrire les tables et les colonnes du schéma',
    'find_columns': 'Trouver les colonnes de l’objet',
    'smart_sample': 'Prélever un échantillon de données',
    'search_columns_batch': 'Exécuter les recherches de colonnes groupées',
    'doc_search_batch': 'Exécuter les recherches d’annotations groupées',
    'execute_sql_batch': 'Exécuter les requêtes SQL groupées',
    'audit_table': 'Auditer la qualité de la table',
    'validate_join': 'Valider les conditions de la relation',
    'etl_lineage': 'Retracer les dépendances amont et aval',
    'etl_impact': 'Évaluer les dépendances affectées par un changement',
    'etl_search': 'Rechercher des flux et des opérations d’intégration',
    'etl_inspect_flow': 'Décrire les étapes du flux d’intégration',
    'etl_flow_status': 'Vérifier le dernier état du flux d’intégration',
    'etl_get_sql': 'Récupérer le SQL de construction',
    'etl_inspect_processor': 'Inspecter l’opération de transformation',
    'etl_search_sql': 'Rechercher dans le SQL des transformations',
    'etl_trace_column': 'Retracer l’origine de la colonne',
    'etl_trace_data': 'Reconstituer le parcours des données',
    'etl_snapshot_info': 'Vérifier la couverture du lignage enregistré',
    'etl_refresh_snapshot': 'Actualiser les schémas et le lignage observés',
    'infra_check': 'Contrôler les indicateurs d’infrastructure',
    'demonstrability_score': 'Consulter le diagnostic historique des vérifications',
    'quality_score': 'Calculer le score de qualité de l’objet',
    'quality_overview': 'Consulter la synthèse de qualité des objets',
    'quality_set_threshold': 'Définir un seuil de qualité',
    'quality_set_spof': 'Documenter la criticité de l’objet',
    'preprod_activate': 'Activer le contexte protégé',
    'preprod_deactivate': 'Quitter le contexte protégé',
    'preprod_status': 'Vérifier le contexte protégé de la session',
    'usage_session_cost': 'Consulter la consommation de la session',
    'usage_report': 'Établir le rapport de consommation',
    'usage_top_sessions': 'Classer les sessions par consommation',
    'usage_compare_codeburn': 'Comparer les modes d’intervention',
    'usage_refresh_cache': 'Actualiser les mesures de consommation',
    'cost_lookup': 'Consulter les tarifs et les facteurs d’impact',
    'cost_set_price': 'Enregistrer un tarif',
    'cost_set_rse_factor': 'Enregistrer un facteur d’impact environnemental',
    'cost_set_carbon_intensity': 'Enregistrer une intensité carbone',
    'cost_rse_report': 'Établir le bilan de coûts et d’impact',
    'perf_report': 'Consulter les performances des outils',
    'file_inspect': 'Inspecter la structure du fichier',
    'file_read': 'Lire le contenu du fichier',
    'file_search': 'Rechercher dans le fichier',
    'file_write': 'Enregistrer les modifications du fichier',
    'document_render': 'Générer le PDF du document',
    'file_join': 'Rapprocher les données de deux fichiers',
    'export_query_to_file': 'Exporter le résultat de la requête',
    'catalog_status': 'Vérifier la disponibilité du catalogue',
    'repository_list': 'Lister les fichiers du périmètre autorisé',
    'repository_read': 'Lire un extrait de code ou de documentation',
    'repository_search': 'Rechercher dans le code et la documentation',
    'evidence_assess': 'Évaluer la traçabilité et les limites des preuves',
    'harness_capabilities': 'Consulter les capacités de Data Explorer',
    'harness_read_result': 'Lire une partie du résultat enregistré',
    'harness_execute': 'Appeler une capacité par l’orchestrateur',
    # Native standalone registries keep these tools when the business facade is
    # absent. They also receive precise labels without exposing backend wiring.
    'catalog_refresh': 'Actualiser le catalogue commun',
    'data_graph': 'Consulter le graphe des objets de données',
    'data_search': 'Rechercher des objets de données',
    'data_profile': 'Mesurer le profil d’un objet de données',
    'data_query': 'Exécuter une lecture sur une source autorisée',
    'data_investigate': 'Examiner les métadonnées et mesures de l’objet',
    'data_lineage': 'Parcourir le lignage d’un objet de données',
    'data_annotate': 'Ajouter une connaissance à l’objet de données',
    'data_confirm': 'Approuver une connaissance de l’objet de données',
    'data_relate': 'Définir une relation entre objets de données',
    'data_threshold': 'Définir une limite de contrôle pour l’objet',
    'data_refresh': 'Actualiser les observations d’une source',
    'data_ingest': 'Intégrer un instantané de métadonnées',
    'data_connectors': 'Lister les sources configurées',
    'data_snapshots': 'Consulter les instantanés de métadonnées',
    'data_import_legacy': 'Importer les connaissances historiques',
    'access_status': 'Vérifier les accès protégés de la session',
    'access_activate': 'Ouvrir les accès protégés autorisés',
    'access_deactivate': 'Fermer les accès protégés de la session',
}

_GENERIC_LABELS = frozenset({'Consulter les informations', 'Consultation des informations'})


def tool_label(name, observed_label=None):
    """Resolve canonical, public and known MCP-prefixed names consistently.

    Unknown extension tools may supply their own functional label. Otherwise a
    bounded explicit name distinguishes them instead of implying a known action.
    """
    name = name if isinstance(name, str) else ''
    key = name.removeprefix('mcp__harness__').removeprefix('legacy.').replace('.', '_')
    if key == 'refresh_catalog':
        key = 'catalog_refresh'
    if key in TOOL_LABELS:
        return TOOL_LABELS[key]
    if isinstance(observed_label, str) and observed_label.strip() and observed_label not in _GENERIC_LABELS:
        return observed_label
    safe_name = re.sub(r'[^A-Za-z0-9_.-]', '', name)[:128]
    return f'Appeler l’outil « {safe_name} »' if safe_name else 'Appeler un outil non identifié'
