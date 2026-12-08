# Outils

[Documentation](../README.md) · [Architecture](../ARCHITECTURE/README.md)

Le profil produit expose **77 outils nommés par un seul serveur MCP**. Les
connecteurs sont internes au backend ; ils ne sont pas des outils à piloter par
le modèle. `harness_capabilities` reste la source des outils et paramètres
réellement disponibles pour un espace. Cet inventaire ne constitue pas une
qualification de chaque outil sur tous les moteurs SQL ou applicatifs.

**L** : lecture des sources ou de l'état disponible ; les preuves et journaux sont
conservés automatiquement. **M** : modification de connaissance, fichier,
configuration, état technique ou cache. Elle exige sa permission distincte, une
clé d'idempotence et les contrôles d’action applicables. Une actualisation
technique peut être préautorisée par l'opérateur ; cela n'autorise pas les écritures
métier. Le dépôt privé d’une proposition KM utilise `knowledge.propose`, sans
accord dans le chat ; son acceptation et sa certification restent humaines.
La publication des documents de conversation n’exige pas non plus d’accord
supplémentaire, dans les permissions et formats admis. Les autres actions
soumises à accord conservent leur contrôle sur le contenu exact.

Les lignes **H** ci-dessous recensent trois décisions humaines, **hors des 77
outils publiés au modèle**. Le profil autonome et les profils sans publication
documentaire ont un catalogue différent ; le catalogue MCP de la session reste
l’autorité. Aucun outil ne démarre une base ni un ETL client. Les permissions
d’outil ne remplacent ni les droits de l’espace, ni les accès aux sources.

Les arguments et valeurs admises sont publiés par MCP ; demander la découverte
avec `details=true` et `names` pour consulter les contrats utiles. Ne pas déduire un accès effectif du seul
nom d'un outil.

Les exécutions possèdent un contrat de sortie validé. Le format `tool_result`
version 1 conserve données natives, blocs ordonnés, statuts, couverture et limites.
Un échec partiel conserve les blocs réussis sans devenir un succès global. Le texte historique reste un rendu secondaire ; une
chaîne contenant « Erreur : » dans les données n'est pas un statut d'exécution.
Les contrats détaillés se consultent à la demande avec `harness_capabilities`.


## Découverte et périmètre

| Outil | Usage | Type |
|---|---|---|
| `harness_capabilities` | Consulter les capacités du harnais | L |
| `harness_read_result` | Lire une section d’un résultat ou d’un signal déjà enregistré | L |
| `catalog_status` | Vérifier la disponibilité du catalogue | L |
| `repository_list` | Lister les fichiers du périmètre autorisé | L |
| `repository_read` | Lire un extrait de code ou de documentation | L |
| `repository_search` | Rechercher dans le code et la documentation | L |

## Recherche et schémas

| Outil | Usage | Type |
|---|---|---|
| `search_columns` | Rechercher des colonnes dans le catalogue | L |
| `search_columns_batch` | Exécuter les recherches de colonnes groupées | L |
| `describe_schema` | Décrire les tables et les colonnes du schéma | L |
| `find_columns` | Trouver les colonnes de l’objet | L |
| `column_index_stats` | Vérifier la couverture de l’index de colonnes | L |

Les schémas et commentaires sont des observations du catalogue. Une description ne force ni profilage SQL ni évaluation de mesures.
Le retour `methodology.catalog_freshness` indique les sources utilisées et leur
état `verified`, `stale` ou `unknown`. `verified` porte sur une observation ou un
head de métadonnées contrôlé sous la politique active ; il ne date pas les lignes
de données. Une maintenance coupée ou un cache sans origine autoritaire n'offre
aucune garantie de fraîcheur. Une mesure SQL récente garde sa propre portée.

## Mesures et qualité

| Outil | Usage | Type |
|---|---|---|
| `profile_table` | Profiler la table | L |
| `profile_column` | Profiler la colonne | L |
| `value_distribution` | Mesurer la répartition des valeurs | L |
| `smart_sample` | Prélever un échantillon de données | L |
| `execute_sql` | Interroger les données | L |
| `execute_sql_batch` | Exécuter les requêtes SQL groupées | L |
| `audit_table` | Auditer la qualité de la table | L |
| `check_freshness` | Vérifier la fraîcheur des données | L |
| `check_duplicates` | Détecter les doublons | L |
| `check_nulls` | Mesurer les valeurs manquantes | L |
| `check_scd2_consistency` | Contrôler les périodes d’historisation | L |
| `check_cardinality` | Mesurer la cardinalité de la jointure | L |
| `check_orphans` | Détecter les lignes sans correspondance | L |
| `find_join_columns` | Rechercher les clés de rapprochement possibles | L |
| `validate_join` | Valider les conditions de la relation | L |
| `quality_score` | Calculer le score de qualité de l’objet | L |
| `quality_overview` | Consulter la synthèse de qualité des objets | L |
| `quality_set_threshold` | Définir un seuil de qualité | M |
| `quality_set_spof` | Documenter la criticité de l’objet | M |

Le grain, les filtres et la population doivent être établis avant un calcul. `find_join_columns` propose des candidats ; `validate_join` mesure une définition complète. Un échantillon ne représente pas une population exhaustive.
Les retours `methodology.next_actions` décrivent les suites applicables. Le serveur
peut exécuter les suites ciblées entièrement préparées par les outils, sous les
mêmes permissions, contrôles et règles d’idempotence. Les choix sémantiques manquants
restent à fournir ; une suggestion n’autorise pas un script ni un SQL inventé.

Après un contrôle exploitable, `validate_join` peut préparer une assistance de
dépôt liée à l'acteur, à la conversation et à l'état source. `km_add` la revérifie
avant de créer une proposition privée. Le contrôle seul ne certifie pas la règle ;
le dépôt est une opération distincte, même lorsqu’une suite serveur le prépare et
l’exécute. `quality_set_spof` propose une annotation de criticité dans ce même cycle
KM ; il ne contourne pas les décisions humaines.

## Annotations

| Outil | Usage | Type |
|---|---|---|
| `doc_lookup` | Lire les annotations de l’objet | L |
| `doc_search` | Rechercher une annotation métier | L |
| `doc_search_batch` | Exécuter les recherches d’annotations groupées | L |
| `doc_add` | Proposer une annotation métier privée | M |
| `doc_confirm` | Accepter la version exacte dans KM | H |
| `doc_delete` | Retirer ou archiver depuis KM | H |

Les six catégories, les périmètres schéma/table/colonne/données et le cycle
proposition → acceptation personnelle → certification sont décrits dans
[KNOWLEDGE.md](KNOWLEDGE.md). Un périmètre de données conserve ses conditions
typées ; il n’est pas ramené silencieusement à une règle de table.
Avec `knowledge.propose`, le modèle peut capitaliser un constat réutilisable du
travail courant. `doc_lookup(for_proposal=true)` prépare la comparaison ; un
doublon exact renvoie l'objet existant. Une variante proche renvoie
`comparison_required` : comparer les versions indiquées, puis fournir
`compared_versions` et `novelty_reason` avec une nouvelle clé d'idempotence.
Le titre, le résumé et les preuves restent séparés ; la définition d'une relation
conserve toutes ses clés, conditions, grains et contraintes.

## Relations

| Outil | Usage | Type |
|---|---|---|
| `km_lookup` | Consulter la définition des relations métier | L |
| `km_list` | Lister les relations métier enregistrées | L |
| `km_stats` | Mesurer la couverture des relations métier | L |
| `km_find_path` | Rechercher un chemin entre les tables | L |
| `km_add` | Proposer une relation métier complète et versionnée | M |
| `km_delete` | Retirer ou archiver une relation depuis KM | H |
| `km_healthcheck` | Contrôler la santé des relations métier | M |
| `km_health_report` | Lire le bilan de santé des relations métier | L |

`km_list(format="versioned")` conserve les définitions complètes et leurs révisions. `km_healthcheck` est modifiant parce qu’il enregistre le contrôle ; `km_health_report` lit son dernier résultat.

## Lignage et intégration

| Outil | Usage | Type |
|---|---|---|
| `etl_search` | Rechercher des flux et des opérations d’intégration | L |
| `etl_lineage` | Retracer les dépendances amont et aval | L |
| `etl_impact` | Évaluer les dépendances affectées par un changement | L |
| `etl_inspect_flow` | Décrire les étapes du flux d’intégration | L |
| `etl_inspect_processor` | Inspecter l’opération de transformation | L |
| `etl_get_sql` | Récupérer le code de construction observé (SQL ou expression avec langue explicite, dont DAX) | L |
| `etl_search_sql` | Rechercher dans le SQL des transformations | L |
| `etl_trace_column` | Retracer l’origine de la colonne | L |
| `etl_trace_data` | Reconstituer le parcours des données | L |
| `etl_flow_status` | Vérifier le dernier état du flux d’intégration | L |
| `etl_snapshot_info` | Vérifier la couverture du lignage enregistré | L |
| `etl_refresh_snapshot` | Actualiser les schémas et le lignage observés | M |

Le parcours utilise les observations disponibles et conserve les transformations.
La profondeur, les frontières et les limites du parcours restent explicites :
arriver au bout d’une recherche ne prouve pas que la source décrit tout le système.
Le champ `mermaid` d’`etl_lineage` se rend dans un bloc Mermaid. Le lignage de tables
ne prouve pas le lignage d’une colonne ; une occurrence SQL ne suffit pas.

Avec `include_view_sql` activé sur le connecteur PostgreSQL,
`etl_get_sql(table=...)` retrouve aussi le SELECT déployé d'une vue ou vue
matérialisée. Il conserve séparément les observations de la base et de l'ETL,
avec leurs dates, provenances et empreintes ; il ne les exécute pas.
`etl_search_sql` recherche dans ces mêmes observations et
`etl_inspect_processor` permet leur lecture complète par pages si nécessaire.
Une définition ne mesure ni les données ni la dernière actualisation d'une vue
matérialisée. Voir [configuration](../INSTALLATION/CONNECTORS.md) et
[représentation dans le graphe](../ARCHITECTURE/SOURCES.md).

Les outils ETL lisent aussi les modèles sémantiques Power BI lorsqu'un connecteur
`powerbi` est admis, directement ou dans un `composite`. Une expression DAX est
rendue comme `code` avec `language: "dax"`, provenance et SHA-256 ; `sql` reste
vide et aucun moteur DAX n'est appelé. Les KPI sont des objets de lignage dont les
entrées sont les références littérales du modèle. Les relations sont déclarées,
les dépendances inconnues ou dynamiques sont signalées. Les valeurs nécessitent
une preuve d'exécution séparée ; un résultat SQL ne devient pas une exécution DAX.

## Fichiers et exports

| Outil | Usage | Type |
|---|---|---|
| `file_inspect` | Inspecter la structure du fichier | L |
| `file_read` | Lire le contenu du fichier | L |
| `file_search` | Rechercher dans le fichier | L |
| `file_write` | Enregistrer les modifications du fichier | M |
| `document_render` | Publier le PDF d'une version Markdown dans la conversation | M |
| `file_join` | Rapprocher les données de deux fichiers | M |
| `export_query_to_file` | Exporter le résultat de la requête | M |

Les chemins doivent appartenir au périmètre autorisé. La demande d’un livrable ne permet pas d’écraser un fichier modifié entre-temps ; la publication contrôle sa cible et ses empreintes.

Dans le produit, `file_write` publie le Markdown avec `document.write`.
`document_render` requiert `document.read` et `document.render`. Le PDF conserve
le lien vers sa source et intègre les diagrammes Mermaid pris en charge. Les
versions restent téléchargeables dans la conversation. Les créations, exports et
nouvelles versions des sorties de la conversation sont autorisés par le serveur
sans demande d'accord supplémentaire, pour tous les formats pris en charge.
Les permissions des outils, les droits sources et les limites de publication
restent contrôlés. Les fichiers déposés et communs restent immuables ; un fichier
existant non publié ne peut pas être adopté ou écrasé silencieusement.

Le backend ajoute `document_render` au catalogue de la session selon les droits
documentaires. Les profils Codex et Claude conservent leur catalogue qualifié
pour les outils autonomes.

### Tableaux et classeurs Excel

`file_write` accepte un lot `ops_json` ou `ops_file`, sans nouvel outil concurrent.
`file_inspect` fournit les feuilles, colonnes, empreinte et opérations disponibles ;
le contrat versionné détaillé est accessible avec
`harness_capabilities(names=["file_write"], details=true)`. Le catalogue initial
reste compact ; les contrats détaillés se consultent seulement selon le besoin.

Les plans de transformation de fichiers exposent une version de sémantique :
`legacy-v1` conserve les opérations historiques, même lorsqu'un plan ajoute une
opération récente ; `typed-v1` conserve les valeurs lexicales et exige les casts
explicites. Les dates de filtre typées sont déclarées, sans déduction à partir
d'un identifiant ou d'un texte. Le reçu structuré précède le rendu historique.

| Besoin | Opérations |
|---|---|
| Un onglet par acheteur, organisation ou autre clé | `partition_sheets` : clé simple ou composée, nom d'affichage, synthèse et contrôle des sommes |
| Organiser un classeur | Créer, copier, renommer, réordonner, supprimer et consolider les feuilles |
| Préparer les données | Sélectionner/réordonner/typer les colonnes, nettoyer, remplacer, compléter les valeurs absentes, ajouter des lignes |
| Analyser | Filtrer, trier, dédoublonner, calculer, agréger, pivoter et dépivoter |
| Présenter | Formats, largeurs, filtres, volets figés, tableaux Excel, fusion, graphiques, validations, commentaires et mises en forme conditionnelles |
| Calculer dans Excel | Écrire des formules natives autorisées ; résultats recalculés à l'ouverture dans Excel |

Un lot produit une seule version complète, après vérification du fichier enregistré.
L'original est conservé et l'empreinte `expected_sha256` permet de refuser une source
modifiée depuis son inspection. Les partitions distinguent les identifiants même si
leurs noms sont identiques ; les noms de feuilles sont adaptés et leur correspondance
est retournée. Les lignes et les sommes demandées sont contrôlées. Une suppression
qui casserait une dépendance ou une transformation non préservable est refusée.

Le moteur optimise les plans derrière ce même outil. Une copie de valeurs
immédiatement filtrée ou triée puis agrégée peut être calculée comme une vue du
détail : seul l'onglet de synthèse est matérialisé. Les opérations gardent leur
ordre et leur sémantique, notamment les erreurs de conversion et les agrégats
sensibles à l'ordre des lignes. Si les dépendances du classeur ne permettent pas
cette équivalence, la copie ordinaire reste soumise à ses limites. Les copies
conservées dans le livrable comptent intégralement dans le plafond de cellules ;
une vue temporaire ne constitue pas un second onglet de détail alloué.

Pour construire une feuille neuve, `create_sheet` accepte ses `headers` et ses
`rows` dès l'initialisation. Les opérations suivantes du même lot peuvent ensuite
la mettre en forme ; un `append_rows` sur une table existante conserve son contrôle
strict des colonnes. Les propriétés `columns`, notamment dans `set_column_width`,
attendent les noms d'en-têtes, pas les lettres Excel. Pour un seuil financier exact,
utiliser `{"typed_value":{"type":"decimal","value":"3728.25"}}` ; un nombre
flottant n'est pas converti implicitement en décimal exact. Les contrats détaillés
exposent ces conventions et des exemples de construction.

Les pivots produisent des valeurs, pas un tableau croisé dynamique interactif Excel.
Le serveur ne recalcule pas les formules natives et n'exécute ni macros ni connexions
externes. Les formats avancés non préservables sont signalés ou refusés. Les limites
de taille, de cellules et d'onglets restent celles annoncées par le service.

## Contexte protégé

| Outil | Usage | Type |
|---|---|---|
| `preprod_status` | Vérifier le contexte protégé de la session | L |
| `preprod_activate` | Activer le contexte protégé | M |
| `preprod_deactivate` | Quitter le contexte protégé | M |

L’activation ne crée pas de nouveaux droits source. Les permissions de lecture et les contrôles d’action restent applicables.

## Usage, coûts et infrastructure

| Outil | Usage | Type |
|---|---|---|
| `usage_session_cost` | Consulter la consommation de la session | L |
| `usage_report` | Établir le rapport de consommation | L |
| `usage_top_sessions` | Classer les sessions par consommation | L |
| `usage_compare_codeburn` | Comparer les modes d’intervention | L |
| `usage_refresh_cache` | Actualiser les mesures de consommation | M |
| `cost_lookup` | Consulter les tarifs et les facteurs d’impact | L |
| `cost_set_price` | Enregistrer un tarif | M |
| `cost_set_rse_factor` | Enregistrer un facteur d’impact environnemental | M |
| `cost_set_carbon_intensity` | Enregistrer une intensité carbone | M |
| `cost_rse_report` | Établir le bilan de coûts et d’impact | L |
| `perf_report` | Consulter les performances des outils | L |
| `infra_check` | Contrôler les indicateurs d’infrastructure | L |

Ces outils nécessitent leurs journaux, tarifs, facteurs ou indicateurs configurés. Une mesure indisponible n’est ni un coût nul ni un bilan exhaustif de l’entreprise.

## Évaluation

| Outil | Usage | Type |
|---|---|---|
| `evidence_assess` | Évaluer la traçabilité et les limites des preuves | L |
| `demonstrability_score` | Consulter le diagnostic historique des vérifications | L |

Voir [EVIDENCE.md](EVIDENCE.md) : le bilan courant et le diagnostic historique ont des portées différentes. Aucun score ne certifie la justesse métier.

Voir [le parcours de l’orchestrateur](ORCHESTRATOR.md),
[l’usage dans l’interface](USAGE.md), [les connecteurs](../INSTALLATION/CONNECTORS.md)
et [la recette](../INSTALLATION/RECETTE.md).
