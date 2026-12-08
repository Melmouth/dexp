# Sources, graphe et mesures

[Architecture](README.md) · [Exécution](EXECUTION.md) · [Persistance](PERSISTENCE.md) · [Configurer les connecteurs](../INSTALLATION/CONNECTORS.md)

Le connecteur transforme une observation de son système en objets communs. Le
noyau publie ces objets, les interroge et exécute les contrôles qu'ils permettent.
La construction d'un catalogue et la mesure des lignes sont deux opérations
séparées : un export ETL peut expliquer une transformation sans autoriser un seul
`SELECT` sur la base correspondante.

## 1. Choisir un adaptateur sans déplacer l'orchestration dans le modèle

`ConnectorRegistry.register()` associe un nom de driver à une factory et à ses
contrats de configuration. `create(name, settings, workspace)` valide les
paramètres, appelle cette factory puis `validate_connector()`. `bind()` enregistre
une instance sous son nom de source ; `get(source)` la retrouve ensuite.
Les factories sont du code backend de confiance. Elles ne sont pas des arguments
MCP ni des imports que le modèle peut choisir.

`connectors/base.py` publie l'API version 1 :

| Port et méthode | Entrée → sortie | Conséquence technique |
|---|---|---|
| `Connector.discover()` | Configuration déjà validée → `GraphSnapshot` ou `GraphGeneration` | Obligatoire ; collecte explicitement invoquée, publication séparée. |
| `ObservationConnector.observe()` | Même source → observation courante | Lecture seule, sans publication ; un lecteur d'artefact ne peut pas annoncer cette capacité de fraîcheur directe. |
| `QueryConnector.query(sql, parameters, limit)` | SQL autorisé → résultat borné | Facultatif ; aucune capacité SQL n'est déduite de la présence de tables dans le graphe. |
| `TypedQueryConnector.query_rows(...)` | SQL, limite, délai, demande de total → colonnes et lignes Python typées | Port privé d'exports et de mesures ; `total=None` reste une absence de total. |
| `ProfilingConnector.profile(resource)` | URI de ressource → mesures | Facultatif ; dépend du driver et du périmètre accessible. |
| `RelationQueryConnector.relation_session()` | Source configurée → contexte de lecture, schémas, requêtes et reçus | Exige `query`, `relation_dialect` et `execution_domain` explicites. |

`validate_connector()` exige `discover`, refuse une capacité déclarée sans méthode
et vérifie le domaine d'exécution des relations. `require_capability()` lève
`UnsupportedCapability` avant d'essayer une opération absente. Les drivers livrés
ne contactent pas leur source lors de leur enregistrement/construction. Cette
absence d'I/O est aussi un contrat des factories d'extension, pas une sandbox qui
empêcherait un code Python de confiance d'avoir des effets indésirables.

Les drivers distribués sont `sqlite`, `postgres`, `snapshot`, `dbt`, `nifi`,
`powerbi` et `composite`. Leur différence se situe dans la collecte et la
traduction : catalogue SQL ; export commun ; manifest/résultats dbt ; flux et
propriétés ETL ; modèle sémantique avec expressions DAX ; composition de signaux.
Le driver Power BI n'implémente pas un moteur d'exécution DAX. Le noyau n'impose
aucun nom de couche ni de schéma ; les paramètres sont dans [Connecteurs](../INSTALLATION/CONNECTORS.md).

## 2. Représenter ce qui a été observé

`graph/models.py` utilise des dataclasses immuables et valide leur construction.
Une ressource SQL canonique est une URI `data://source/namespace/table` ; source,
namespace et table participent à l'identité, pas seulement le dernier nom.

| Objet | Champs structurants | Contrôle effectué |
|---|---|---|
| `Node` | `id`, `kind`, `name`, `namespace`, `properties`, `provenance` | URI sans identifiants secrets ; kind parmi `dataset`, `column`, `operation`, `pipeline` ; propriétés JSON gelées. |
| `Edge` | `id`, `source`, `target`, `kind`, `properties`, `provenance` | Extrémités explicites ; kind parmi `lineage`, `reads`, `writes`, `join`, `contains`, `control` ; provenance obligatoire. |
| `Provenance` | `ref`, `method`, `confidence` | `method` vaut `observed`, `declared` ou `inferred` ; une confiance éventuelle reste dans `[0,1]`. |
| `GraphSnapshot` | `connector`, `snapshot_id`, `observed_at`, `nodes`, `edges`, `complete`, `schema_version` | Version 1, horodatage normalisé, identifiants uniques et limites de taille. |

La provenance fait partie des données transmises. Une propriété déclarée par un
ETL ne devient donc pas une contrainte physiquement mesurée. Les signaux
additionnels et expressions passent par `graph/signals.py` et ses validateurs ;
les champs sensibles ne constituent pas un canal libre vers le catalogue.

### Définitions de vues dans les outils de transformation

`connectors/postgres.py:collect_many()` collecte, sur option `include_view_sql`,
les définitions des vues ordinaires et matérialisées avec `pg_get_viewdef`.
La transaction est `REPEATABLE READ READ ONLY`. Après la lecture des métadonnées,
`SET LOCAL search_path = pg_catalog` rend explicites les schémas applicatifs dans
le SQL reconstruit. Une requête groupée par schéma décompile chaque vue une fois ;
elle borne la longueur et la somme des octets avant le transfert vers libpq.
L'ensemble de la source est aussi borné à 16 Mio de SQL côté connecteur.

`connectors/sql.py` traduit chaque définition en opération
`etl://source/views/schema/vue`, avec les segments encodés en pourcentage.
Le signal `operation.kind="view_definition"` accompagne une expression
`language="sql", role="result", name="deployed_definition"`. Sa provenance
`observed` pointe vers `pg_catalog.pg_get_viewdef:data://source/schema/vue`.
Une arête `writes` relie l'opération à la vue ; les dépendances relationnelles
résolues fournissent les arêtes `reads`. Les arêtes directes `lineage` existantes
sont conservées. Une vue constante reste une opération sans entrée ; aucun état
d'exécution ni date de rafraîchissement de données n'est inventé.

Les dépendances de `pg_depend` ne décrivent pas les lectures indirectes dans des
fonctions ou du SQL dynamique. Une dépendance sans correspondance de source reste
explicite dans `unresolved_dependencies` et dans la couverture du signal.
Ce graphe ne déduit pas un lignage de colonne de la seule présence d'un nom SQL.

`compat/canonical.py` utilise les mêmes parcours `writer_ids()` et `sql()` pour
les vues déployées, les artefacts dbt et les autres connecteurs. Deux producteurs
gardent leurs opérations, dates et empreintes distinctes ; une différence entre
le SQL compilé et le SQL décompilé ne prouve pas une divergence sémantique.
Les grandes expressions ont un aperçu borné puis une relecture par
`etl_inspect_processor(sql_selection=...)`, liée au connecteur, au snapshot,
à l'index d'expression et à son SHA-256. Un rafraîchissement qui remplace
l'observation invalide cette sélection ; les preuves déjà journalisées restent
des reçus de leur observation passée.

La [revue méthodologique](EXECUTION.md) peut analyser une expression de résultat
explicitement marquée `role="result"` pour retrouver des relations candidates.
Plusieurs expressions de résultat sans correspondance avec les sorties restent
inspectables, mais leur analyse automatique est différée plutôt que fusionnée.
La lecture du code ne fournit aucune cardinalité mesurée et ne valide aucune
donnée. Les contrôles d'autorité du
produit restent applicables aux outils ETL et à la relecture de leurs résultats.
L'activation et les limites opérationnelles sont documentées dans
[Connecteurs](../INSTALLATION/CONNECTORS.md).

Un snapshot est limité à 10 000 nœuds, 50 000 arêtes et 16 Mio sérialisés.
`build_observation()` peut produire une `GraphGeneration` paginée lorsque ces
bornes sont dépassées : jusqu'à 128 pages, 100 000 nœuds, 500 000 arêtes et
128 Mio au total. Chaque page est un snapshot **incomplet** ; seule la génération
porte la complétude. `storage_manifest()` conserve index, identifiant et SHA-256
de chaque page. Une page perdue ou modifiée invalide sa relecture, au lieu de
transformer un grand catalogue en petit catalogue apparemment complet.

## 3. Collecter, puis publier une génération cohérente

```mermaid
sequenceDiagram
    participant C as CatalogOrchestrator
    participant A as Connecteur
    participant G as GraphStore
    participant D as Catalogue et index
    C->>C: Figer les sources autorisées
    C->>A: discover()
    A-->>C: Observation complète et validée
    C->>C: Vérifier identité, horloge et livraison
    C->>G: Transaction de publication
    G->>G: Vérifier identité / digest / version
    G->>D: DataService._project_graph(...)
    D->>D: Ressources, recherche, relations observées
    C->>C: Recontrôler admission et garde de publication
    C-->>C: Commit puis reçu
```

`CatalogOrchestrator.refresh()` fige les connecteurs éligibles sous
`access_policy.operation(...)`. `_refresh()` appelle leur `discover()` hors de
la transaction de publication. `frozen_delivery()` donne aux lecteurs d'artefacts
une livraison stable ; `validate_delivery()` vérifie que sa tête n'a pas changé.
Pour une source `origin="live"`, `observed_at` doit correspondre à la fenêtre de
collecte effective, avec une tolérance d'une seconde.

Après validation de **toutes** les observations demandées, la publication ouvre
`BEGIN IMMEDIATE`, ingère le graphe et met à jour ses projections dans la même
transaction. `DataService._project_graph()` relie l'ingestion aux ressources,
à la recherche et aux relations observées. Une collecte incomplète produit
`catalog_discovery_incomplete`, garde `published=false` et conserve le catalogue
précédent. Une erreur de projection annule aussi les écritures de graphe.

`GraphStore.ingest()` applique ces règles à chaque couple
`(connector, snapshot_id)` :

- même identifiant et même digest : retour du reçu avec `replayed=true` ;
- même identifiant et contenu différent : rejet ;
- nouvelle observation antérieure ou égale à la dernière : rejet, sauf
  rematérialisation explicitement autorisée par `MaterializationContract` ;
- changement de kind d'un identifiant de nœud existant : rejet.

Une erreur avant commit permet un rollback. Une erreur après tentative de commit
ne permet pas d'affirmer que rien n'a été publié :
`catalog_publication_outcome_uncertain` expose `published=null` et
`reconciliation_required=true`. `_reconcile()` compare le reçu de maintenance,
la génération et le contenu conservé avant de confirmer la publication.

## 4. Lire le graphe sans confondre couverture et exhaustivité

`DataService.search()` et `describe()` lisent la projection de ressources ;
`graph()` et `lineage()` relient ces ressources aux dépendances observées. Le
parcours BFS de `GraphStore.traverse()` utilise une file `deque`, un ensemble
`visited` et la distance de chaque nœud. Les cycles ne produisent pas une boucle.
Il suit les arêtes `lineage`, `reads` et `writes`, selon la direction demandée.

Le contrat du parcours indique `depth_unit="graph_edges"`,
`distances_in_graph_edges`, `depth_reached`, `frontier`, `truncation_reasons` et
`complete_within_depth`. La profondeur admise va de 1 à 25 ; le défaut est 5.
Les plafonds par défaut sont 1 000 nœuds et 5 000 arêtes. Atteindre une frontière
est signalé ; « complet dans la profondeur demandée » ne signifie pas « tout le
système source est connu ». Les façades d'outils peuvent appliquer leur propre
projection de ce parcours : consulter leur champ de couverture, pas un dessin seul.

Une arête de dépendance ne prouve aucune jointure. Les arêtes `join` dotées d'une
`relation_definition` sont projetées par `data/relationships.py:ingest_observations()`
vers une définition versionnée, avec un identifiant dérivé du connecteur et de
l'arête. Ce statut `observed` reste distinct d'une connaissance acceptée/certifiée.

## 5. Compiler un rapprochement complet plutôt qu'une paire de colonnes

`relations/models.py:validate_definition()` conserve simultanément : ressources,
rôles, 1 à 16 paires de clés, prédicat fermé `conditions`, intervalle `temporal`,
grains, cardinalité attendue et provenance. `definition_revision()` calcule le
SHA-256 de la définition canonique. Changer une borne de période change donc la
révision à contrôler.

Exemple synthétique de définition admise, sans prétendre décrire une source réelle :

```json
{
  "schema_version": 1,
  "name": "Facture vers version fournisseur",
  "source": "data://finance/curated/invoice",
  "target": "data://finance/curated/supplier_version",
  "keys": [
    {"source": "supplier_id", "target": "supplier_id"},
    {"source": "organisation_id", "target": "organisation_id"}
  ],
  "conditions": {
    "op": "eq", "left": {"side": "target", "column": "is_deleted"},
    "right": {"type": "boolean", "value": false}
  },
  "temporal": {
    "at": {"side": "source", "column": "posting_date"},
    "start": {"side": "target", "column": "valid_from"},
    "end": {"side": "target", "column": "valid_to"},
    "start_inclusive": true, "end_inclusive": false,
    "open_start": false, "open_end": true
  },
  "source_grain": ["invoice_id"], "target_grain": ["supplier_version_id"],
  "cardinality": "N:1",
  "provenance": {"ref": "exemple documentaire", "method": "declared"}
}
```

`RelationshipService.validate()` ouvre `_execution()`, qui sélectionne un
connecteur disposant de `relation_session`. Le domaine et le dialecte viennent
du connecteur de confiance. Le résolveur vérifie les schémas des ressources sous
les droits courants ; le compilateur refuse les colonnes inconnues et les domaines
incompatibles. Il ne fabrique pas une jointure distribuée entre bases séparées.

`_measure()` appelle `compile_validation()`, exécute ses requêtes, puis appelle
`assess_validation()`. Chaque contrôle attend une ligne d'agrégats, lue avec
`limit=2` pour détecter une forme inattendue ; cette borne de retour n'échantillonne
pas la population source comptée. `SQLBuilder` cite les identifiants et lie les valeurs en
paramètres ; aucune expression SQL libre n'est admise dans ce langage de prédicat.
Les agrégats distinguent les **lignes physiques** avec `ROW_NUMBER() OVER ()` :
grouper directement sur une clé prétendument unique masquerait ses doublons.

| Mesure | Interprétation calculée |
|---|---|
| `source_matches`, `target_matches` | Lignes sans correspondance, à une correspondance, à plusieurs correspondances, total joint et maximum. |
| `source_grain`, `target_grain` | Grains nuls et groupes dupliqués ; un grain absent rend le contrôle incomplet. |
| Contrôles temporels et recouvrement | Périodes invalides et chevauchements ; les dépendances à une ligne source peuvent limiter l'exhaustivité du recouvrement. |

La session PostgreSQL utilise `REPEATABLE READ READ ONLY` ; SQLite ouvre une
transaction de lecture. Les contrôles partagent son `snapshot_id`. `QuerySession`
applique un délai commun, l'annulation, `validate_readonly_sql()` et une borne de
retour ; les reçus conservent SQL, hash des paramètres, troncature et snapshot.

Le rapport sépare `structural_validity`, `coverage`, `aggregation_safety`,
`violations` et `incomplete_checks`. Son statut est `incomplete` si une mesure
manque, sinon `invalid` en présence de violations, sinon `valid`. Il conserve
`business_approval=false` et `freshness="not_assumed"`. Une couverture incomplète
n'a pas le même effet pour une jointure interne et pour une jointure gauche ;
aucun de ces contrôles ne réconcilie implicitement tous les montants d'un flux.

## 6. Mesurer seulement lorsque le parcours le permet

`DataService.investigate(resource, depth, measure)` prépare schéma, graphe,
annotations et jointures. `measure="never"` renvoie un profil `not_requested` ;
`auto` mesure si un profileur existe, sinon indique `unavailable` ; `required`
refuse l'absence de capacité. Une vraie erreur de profilage n'est pas convertie
en absence de mesure. Les plans d'analyse et producteurs structurés alimentent
ensuite la [revue d'exécution](EXECUTION.md) et la [capitalisation](CONNAISSANCES_DOCUMENTS.md).

La fraîcheur est évaluée par `catalog_freshness.clock_freshness()` à partir des
horloges et reçus de contrôle, pas du dernier accès au cache. La maintenance
`product/catalog_maintenance.py` planifie ces contrôles sans modèle, avec bail
et garde de publication. Une livraison ancienne confirmée inchangée peut être
courante ; aucune de ces horloges ne prouve la fraîcheur métier des lignes.

## Contrats à vérifier lors d'une évolution

| Test existant | Régression détectée |
|---|---|
| `tests/test_catalog_orchestration.py::test_projection_failure_rolls_back_all_producers_and_derived_search` | Graphe publié sans projection cohérente. |
| `tests/test_graph_generations.py::test_generation_cannot_be_read_or_replayed_with_missing_or_changed_pages` | Pagination qui masque une page perdue ou altérée. |
| `tests/test_catalog_freshness.py::test_disabled_maintenance_and_later_attempts_do_not_create_a_freshness_guarantee` | Tentative récente présentée comme vérification réussie. |
| `tests/test_relations_validation_set.py::test_set_join_exactly_matches_correlated_physical_row_oracle` | Compte de jointure qui fusionne les doublons physiques. |
| `tests/test_relations_validation_set.py::test_temporal_boundary_flags_preserve_both_directions` | Perte d'une borne temporelle ou d'un sens de contrôle. |

Ces références sont des tests locaux, pas le reçu d'une recette chez un client.
La configuration et la qualification des sources restent distinctes.
