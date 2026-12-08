# Connecter les sources du client

[Documentation](../README.md) · [Déploiement](DEPLOY.md) · [Outils](../FUNCTIONNALS/TOOLS.md) · [Architecture](../ARCHITECTURE/README.md)

Les connecteurs s'exécutent sur le backend. Le modèle utilise un seul MCP,
`harness`, et ses outils métier ; il ne reçoit ni connexion directe aux sources,
ni identifiants. Installer uniquement les connecteurs utiles au périmètre client.
Le harnais ne démarre aucune base ni aucun ETL.

## Connecteurs livrés

| Driver | Entrée à fournir | Ce qu'il apporte | Quand le déployer |
|---|---|---|---|
| `postgres` | Variable d'environnement contenant le DSN, schéma et compte de lecture | Tables, vues, colonnes, clés étrangères, dépendances de vues et mesures SQL | Source PostgreSQL à analyser |
| `sqlite` | Chemin d'une base SQLite existante | Tables, colonnes et mesures SQL en lecture seule | Source SQLite ou recette locale |
| `dbt` | `manifest.json`, éventuellement `run_results.json` de la même invocation | Modèles, transformations, dépendances, descriptions et colonnes déclarées | Environnement dbt ; compléter avec un connecteur SQL pour les mesures |
| `nifi` | API HTTPS en lecture ou export de flux JSON local, périmètre et mappings | Flux, opérations, connexions, SQL disponible, dépendances et états observés | Environnement NiFi ; compléter avec un connecteur SQL pour les mesures sur les données |
| `snapshot` | Export JSON local au format de graphe du harnais | Métadonnées, opérations et relations décrites par le producteur | Source sans connecteur natif ou collecte déjà réalisée ailleurs |
| `powerbi` | `model.bim` TMSL ou export fermé de projet PBIP/TMDL | Tables sémantiques, mesures/KPI DAX, relations et partitions statiques déclarées | Explorer un modèle Power BI sans moteur DAX ; mesures de données via une source SQL distincte |
| `composite` | Bundle JSON fermé d'artefacts | Plusieurs producteurs de métadonnées sous un alias ETL unique | Composer dbt, Power BI et un graphe de transferts observés |

Un export de lignage seul permet l'exploration des métadonnées ; il ne fournit pas
de mesures SQL. Un connecteur SQL seul ne décrit pas tous les traitements d'un ETL.
Pour un périmètre dbt/PostgreSQL complet, prévoir les deux et leur correspondance
explicite entre bases, schémas et noms de sources.
Les contrôles structurés passent par le dialecte du connecteur. Une requête SQL
fournie directement doit rester compatible avec sa source : la présence d'un
connecteur SQLite ne convertit pas automatiquement une requête PostgreSQL.

Le driver `make` n'est pas livré. Fournir un export `snapshot` conforme ou intégrer
un connecteur backend de confiance ; ne pas annoncer une intégration prête à
l'emploi avant sa recette.

## Préparer un espace sans dépendance au banc de données

Les templates `sqlite`, `snapshot`, `sqlite-snapshot`, `nifi-export`, `nifi-live`,
`powerbi` et `composite` se préparent dans un répertoire neuf. PostgreSQL et dbt se
configurent directement dans le TOML ; l’absence de template ne retire pas leur
driver. Exemples sans dépendance PostgreSQL/dbt :

```sh
harness-product prepare-workspace --template sqlite --source /srv/sources/records.sqlite3 --output /srv/data-explorer/config/records
harness-product prepare-workspace --template snapshot --source /srv/exports/graph.json --source-name flow --output /srv/data-explorer/config/metadata
harness-product prepare-workspace --template sqlite-snapshot --source /srv/sources/records.sqlite3 --metadata-source /srv/exports/graph.json --source-name data --metadata-source-name flow --output /srv/data-explorer/config/combined
```

La commande crée seulement `harness.toml`, le fragment serveur `workspace.json`
et les consignes d'admission. Les fichiers sources doivent déjà exister ; aucune
base, aucun ETL ni compte modèle n'est créé ou contacté. Ajouter le fragment au
serveur, définir ses accès, exécuter `doctor`, puis initialiser explicitement le
catalogue. Le guide livré [product/connectors/README.md](../../product/connectors/README.md)
décrit aussi les templates de flux et l'extension backend de confiance.

L'extension fournit `resolve_settings` pour ses chemins relatifs. Pour la
maintenance en processus séparé, elle déclare après enregistrement
`registry.set_collector_factory(fonction_importable)`. Cette fonction reconstruit
le même registre côté collecteur. Sans factory adaptée, la maintenance d'un
connecteur personnalisé est refusée avant la création d'un job. Aucun module
n'est chargé depuis le TOML et aucune instance de connecteur n'est transportée
comme référence de factory. Le collecteur est un processus backend de confiance :
il retrouve les secrets nécessaires dans son environnement opérateur et sa
configuration. Ces secrets ne sont jamais transmis au worker modèle.

## Configurer un espace

Les noms de sources du `harness.toml` sont libres et stables. Une connexion
PostgreSQL peut indexer toute la base accessible au rôle de lecture :

```toml
[sources.warehouse]
driver = "postgres"
location = "WAREHOUSE_READER_DSN"
schema = "public"
schemas = "accessible"
```

Chaque collecte découvre automatiquement les schémas applicatifs disposant de
`USAGE`, puis les tables et vues disposant de `SELECT`, leurs colonnes, commentaires,
clés et dépendances. Les schémas internes PostgreSQL sont exclus. La création ou
suppression d'un schéma, d'une table ou d'une colonne ne demande aucune évolution
du connecteur. Les droits SQL restent la limite effective des lectures.

Pour restreindre la découverte, remplacer `accessible` par une liste explicite,
par exemple `schemas = ["public", "reporting"]`. Sans ce réglage, le comportement
historique limité au schéma primaire reste conservé. La découverte porte sur les
métadonnées ; elle ne copie pas les lignes de données dans l'index. Les mesures et
échantillons passent par les outils SQL en lecture seule.

Avec PostgreSQL 12 ou supérieur, `include_view_sql = true` ajoute les définitions
déployées des vues et vues matérialisées au catalogue. L'option est désactivée par
défaut : comme `include_sql` de dbt, elle autorise la diffusion de code source qui
peut contenir des littéraux sensibles. La démonstration l'active explicitement.
Le compte doit avoir `USAGE` sur le schéma et `SELECT` sur la vue. Le connecteur
lit `pg_catalog.pg_get_viewdef` dans la même transaction de lecture que les
métadonnées ; il ne lance pas la requête de la vue.

Il s'agit du SELECT reconstruit par PostgreSQL, pas du DDL original ni du SQL dbt.
Les outils `etl_get_sql`, `etl_search_sql` et `etl_inspect_processor` le rendent
avec sa provenance, sa date et son empreinte. Une vue matérialisée n'apporte
aucune preuve de date de rafraîchissement de ses données. La collecte refuse une
définition absente, rejetée par le contrôle de contenu, supérieure à un million
de caractères, ou un ensemble de définitions dépassant 16 Mio UTF-8 par source.
Ce budget de collecte est distinct des limites de pagination du graphe. Le
dernier catalogue publié reste disponible en cas d'échec ; aucun SQL tronqué
n'est publié comme complet. Voir [Sources et graphe](../ARCHITECTURE/SOURCES.md).

Configurer la maintenance serveur pour collecter au démarrage et régulièrement.
Une politique `interval_seconds = 600`, `max_duration_seconds = 120`,
`max_age_seconds = 900`, avec un ordonnanceur à 60 secondes, borne l'âge accepté
à quinze minutes. Un échec conserve le dernier catalogue complet et signale son
état périmé : une source indisponible ne peut pas être annoncée fraîche.

L'exemple suivant répartit volontairement deux schémas d'une même base sur deux
alias et y associe les artefacts dbt :

```toml
[sources.landing]
driver = "postgres"
location = "WAREHOUSE_READER_DSN"
schema = "raw"
schema_sources = { mart = "warehouse" }

[sources.warehouse]
driver = "postgres"
location = "WAREHOUSE_READER_DSN"
schema = "mart"
schema_sources = { raw = "landing" }
include_view_sql = true

[sources.transformations]
driver = "dbt"
location = "artifacts/manifest.json"
run_results = "artifacts/run_results.json"
include_sql = true
mappings = [
  { database = "warehouse", schema = "raw", source = "landing" },
  { database = "warehouse", schema = "mart", source = "warehouse" },
]
```

Adapter `database` à la valeur exacte des artefacts dbt. Retirer `run_results` si
ce fichier n'est pas disponible. Les chemins relatifs partent du workspace.
La liste `workspaces[].sources` du serveur doit correspondre exactement aux noms
déclarés dans l'espace, y compris les connecteurs de métadonnées.

Définir `WAREHOUSE_READER_DSN` dans l'environnement privé du service, via le
gestionnaire de secrets retenu par le client. Ne jamais écrire sa valeur dans le
TOML, les artefacts ou une preuve de recette. Le compte source doit aussi limiter
ses droits ; le filtre SQL du harnais ne remplace pas les permissions de la base.

Pour comparer des dates ou horodatages sans fuseau à des horodatages avec fuseau,
déclarer `temporal_timezone = "Europe/Paris"` dans chaque source PostgreSQL
concernée, avec le fuseau IANA réellement retenu par le client. Aucun fuseau par
défaut n'est inventé. Les conversions sont compilées et paramétrées côté serveur ;
le modèle ne choisit pas la normalisation. Un changement exige la réadmission
opérateur de l'espace et invalide les offres KM préparées sous l'ancien contrat.

`include_sql=true` permet de consulter le SQL compilé de construction. Contrôler
les littéraux avant de fournir ces artefacts : ils peuvent contenir des données
sensibles. Avec `false`, les dépendances restent disponibles mais le texte SQL
est absent. L'extraction facultative des relations exige `extract_relations=true`
et `include_sql=true` ; les conditions non représentables restent signalées,
elles ne sont pas supprimées pour fabriquer une jointure utilisable.

## Connecteur NiFi

Le connecteur collecte par l'API REST officielle ou lit un export de flux
`VersionedFlowSnapshot`. Il traduit les particularités du produit dans le graphe
et le signal communs ; les outils MCP et le noyau restent indépendants de NiFi.
Exemple à adapter dans le fichier de l'espace :

```toml
[sources.transformations]
driver = "nifi"
location = "https://etl.example.invalid/nifi-api"
root_group = "root"
token_env = "ETL_READER_TOKEN"
include_sql = false
sql_dialect = "postgres"
mappings = [
  { database = "warehouse", schema = "raw", source = "landing" },
  { database = "warehouse", schema = "mart", source = "warehouse" },
]
```

Pour un export, remplacer `location` par son chemin et retirer `token_env`.
Voir la [référence REST officielle](https://nifi.apache.org/docs/nifi-docs/rest-api/index.html).

Pour une API, fournir `location`, `root_group` et les droits de lecture du groupe,
de ses descendants, des processeurs et des services de contrôleur utilisés. Les
seules requêtes de collecte sont des lectures ; l'authentification par identifiant
utilise l'endpoint officiel de création de jeton. Aucun flux ni SQL source n'est
exécuté ou modifié. La collecte exige une initialisation opérateur explicite ou
une politique de maintenance activée ; dans ce dernier cas, un worker démarré
reprend les travaux dus. Démarrer le service ne démarre jamais le serveur ETL.

L'authentification utilise `token_env` ou le couple `username_env`/`password_env` :
ce sont des noms de variables privées du service. Configurer au besoin `ca_file`,
`client_certificate` et `client_key`. TLS est vérifié, les redirections ne sont pas
suivies ; HTTP exige une activation explicite et reste limité à la boucle locale.
Les propriétés sensibles sont masquées ; `public_properties` autorise seulement
la publication de valeurs non sensibles connues de l'opérateur.

Déclarer `mappings` pour rapprocher chaque base/schéma des sources SQL configurées.
Si l'identité d'une base ne peut pas être établie, fournir
`controller_service_mappings = { "identifiant-du-service" = "nom-de-base" }`.
Une ambiguïté ne doit pas être résolue par un rapprochement arbitraire. Sur le
backend produit, déclarer aussi `workspaces[].source_namespaces` dans la
configuration serveur, par exemple `{"transformations":"client/etl/instance/role/groupe"}`.
Cet identifiant stable représente la cible, le rôle et le périmètre autorisé ; le
changer lorsqu'ils changent pour éviter de réutiliser les connaissances d'une
autre source. Aucun identifiant secret n'y figure.

`include_sql` vaut `false` par défaut. Les dépendances SQL sont quand même
analysées, mais le texte n'est pas publié. Avec `true`, vérifier au préalable les
littéraux SQL. Un export reste une observation enregistrée, même s'il contient
un état d'exécution ; seule une collecte API effectuée pendant l'appel peut être
présentée comme une lecture courante. La version et la date natives de l'export
restent distinctes de la date d'observation.

Les branches et les conditions de connexion sont conservées. Une cible dynamique
n'est résolue que si ses attributs littéraux sont univoques sur tous les chemins
pertinents. Les expressions complexes, scripts opaques et transformations de
colonnes inconnues restent signalés, sans exécution de code ni choix par défaut.
`max_depth`, `max_groups`, `max_nodes`, `max_edges`, `max_requests`, les limites
d'octets et les délais bornent la collecte ; leur dépassement fait échouer
l'observation au lieu de publier un catalogue présenté comme complet.

La recette livrée utilise un export et une API REST de test en boucle locale,
avec comparaison aux fonctions historiques. Elle ne qualifie pas la version,
les droits ou l'authentification du serveur client : réaliser ces contrôles dans
son environnement avant ouverture.

## Vérifier puis initialiser

La maintenance facultative du [serveur](DEPLOY.md) distingue quatre dates :
génération déclarée par le producteur, publication du contenu dans le catalogue,
dernier contrôle autoritaire réussi et dernière tentative. Une tentative échouée
ne rajeunit aucune observation ; un contenu inchangé conserve sa génération et
sa publication.

`auto` réserve les contrôles courants aux lectures sources reconnues ; les
artefacts restent `snapshot_only`. Les adaptateurs `dbt`, `snapshot`, `powerbi` et
`composite` acceptent `current_delivery` via leur port de livraison. Ce contrat
exige `delivery_location`, chemin absolu du fichier **courant du producteur**,
et éventuellement `delivery_run_results` pour dbt. L'opérateur établit cette
origine ; une copie ancienne dans le workspace n'est pas un head autoritaire.
Le producteur maintient ces chemins stables. Le worker les lit sans changer les
sources logiques ni leur configuration visible aux clients ; il n'hérite pas du
`run_results` de l'ancien cache. Les deux artefacts dbt doivent être cohérents.
Un relais opérateur doit fournir aussi `delivery_receipt`, chemin absolu d'un
JSON borné : `schema_version:1`, `head_checked_at`, `expires_at` et `artifacts`
(nom de fichier → SHA-256). Le worker vérifie les octets et l'expiration ; l'âge
autoritaire reste celui du contrôle d'origine, jamais celui de la relecture du
relais. Un relais arrêté finit donc périmé. Le TTL ne peut dépasser `max_age_seconds`.

Relire un head autoritaire inchangé confirme sa version actuelle sans exiger un
nouveau build ETL. Cela ne mesure ni la fraîcheur des lignes ni la qualité des
données. Sans origine autoritaire et contrôle réussi récent, le résultat reste
historique ou inconnu. Les sources protégées fermées restent fermées.

1. Vérifier le réseau, les certificats, les droits de lecture et la présence des
   artefacts avec l'opérateur des sources.
2. Lancer le diagnostic de [déploiement](DEPLOY.md) : il valide la configuration
   locale sans contacter les sources.
3. Initialiser explicitement le catalogue, serveur arrêté, après accord d'accès.
   Une collecte échouée doit conserver l'état précédent et son erreur.
4. Réaliser les contrôles sources et lignage de [RECETTE.md](RECETTE.md).

Les déclarations dbt sont prises en charge pour les schémas d'artefacts manifest
v8 à v12 et run_results v5/v6. Les macros, métriques, expositions et modèles
sémantiques ne constituent pas une couverture complète du connecteur actuel.
Une absence de mapping ou un artefact incohérent doit être corrigé avant import.
Les parcours de lignage suivent `reads`, `writes` et `lineage` ; une jointure
n'est pas un flux de données. Lire les dates d'observation et les limites de
parcours avant d'annoncer une couverture complète.

## Contrats backend

Un connecteur supplémentaire est enregistré par du code serveur de confiance ;
la configuration ne charge aucun module Python. Ses ports déclarent la provenance
live ou artefact, le dialecte de mesure, la capture immuable et l'identité publique.
Un namespace opérateur explicite conserve la compatibilité des identités existantes.
Aucun mot de passe, jeton ou DSN opaque n'entre dans cette identité.

Les colonnes et clés déclarées par un ETL restent distinctes des contraintes
physiques observées dans la base. Une clé explicite non ambiguë peut préparer une
hypothèse de grain ; `validate_join` doit encore en mesurer les valeurs absentes,
l’unicité et les effets du prédicat complet. Une convention de nommage `_id` ou
`_sk`, un profilage de volume ou une déclaration dbt ne vaut pas validation.
En cas de grain absent, ambigu ou partiel, le parcours conserve les arguments à
compléter et la définition intégrale. Une réinterprétation du même artefact
conserve sa date source et son historique.

Les collectes importantes utilisent une génération paginée : pages bornées,
empreintes et publication atomique de l'ensemble validé. Une page absente ou
altérée annule la publication ; les limites opérateur restent explicites.

## Modèle sémantique Power BI et composition

```toml
[sources.semantic]
driver = "powerbi"
location = "exports/model.bim"
include_code = true
mappings = [{ database = "warehouse", schema = "mart", source = "warehouse" }]

[sources.transformations]
driver = "composite"
location = "exports/metadata.bundle.json"
```

Les colonnes Power BI ayant un `sourceColumn` explicite sont reliées aux colonnes
physiques lorsque toutes leurs partitions désignent la même origine : navigation
M littérale ou projection SQL PostgreSQL d'une seule table. Les calculs,
jointures, sources ambiguës et partitions divergentes restent des lacunes
explicites. Ces liens sont des déclarations de métadonnées, pas une exécution DAX
ni une validation des données.

Un workspace choisit les aliases dont il a besoin. Le composite peut réunir dbt,
Power BI et des observations `snapshot` sous un alias unique. Les composants
restent des adaptateurs enregistrés de confiance ; aucune classe Python, URL,
connexion SQL ou lecture de fichier voisin n'est chargée depuis le bundle.
Le bundle contient les octets UTF-8 et SHA-256 de chaque artefact. La capture et
le reçu de livraison existants portent sur ce fichier unique. Le constructeur
`harness.connectors.composite.write_bundle` assemble les fichiers déjà produits ;
il ne lance pas leur ETL. Deux producteurs peuvent décrire le même dataset
physique : les déclarations divergentes sont conservées dans
`component_observations`, sans choisir arbitrairement un schéma. Les opérations
sont identifiées par composant ; deux projets aux noms identiques restent distincts.

Un adaptateur backend doit déclarer `artifact_composition=True` à son
enregistrement pour participer à un bundle ; le défaut est `False`. Cette
admission précède même son validateur et sa factory. Les drivers livrés `dbt`,
`snapshot` et `powerbi` sont admis ; un composant live, non admis ou récursif est
refusé avant construction. Le JSON ne peut pas ajouter cette autorisation. Une
extension explicitement admise reste du code backend de confiance, avec le
contrat `artifact` et la seule capacité `discover` revérifiés après construction.

Le connecteur Power BI accepte un objet Database TMSL (`model.bim`) ou une commande
`create`/`createOrReplace` contenant cet objet. Pour un projet PBIP natif,
`harness.connectors.powerbi.export_project(directory, destination)` capture les
fichiers `.bim`, `.pbism`, `.tmdl`, `.pbip` et `.pbir` dans un export fermé ; les
caches et réglages `.pbi` restent exclus. Un export sélectionne un seul modèle et
un seul format. TMDL est limité aux déclarations littérales de tables, colonnes,
mesures et relations ; les propriétés ou partitions non prises en charge sont
signalées dans `coverage.unsupported`. L'export n'est pas un serveur Power BI.

Les partitions M reconnues sont la navigation littérale
`PostgreSQL.Database(server, database)` puis `[Schema=...,Item=...][Data]` ; les
partitions de type `query` exigent une base structurée et un SELECT PostgreSQL
qualifié. Un paramètre, une expression M dynamique ou un mapping absent laisse
la dépendance non résolue. Les références DAX sont résolues selon les identités
insensibles à la casse du modèle, sans lire les chaînes ni commentaires comme
références. Les noms ambigus, cycles, fonctions non prises en charge et références
absentes restent visibles. Les relations décrivent les colonnes, cardinalités,
activation et sens de filtre déclarés ; elles ne prouvent ni unicité ni
propagation effectivement exécutée. Aucun chemin supplémentaire n'est inventé
à partir d'une relation ou d'une fonction dynamique.

`etl_search`, `etl_inspect_flow`, `etl_inspect_processor`, `etl_get_sql` et
`etl_lineage` restent les mêmes outils. Pour le DAX, les expressions renvoient
`code`, `language: "dax"`, `source_code_executed: false`, la provenance, le SHA-256
et une continuation épinglée ; le champ historique `sql` reste vide.
`sql_selection` conserve son nom pour sélectionner aussi une expression DAX.
`scope_sql` continue de décrire uniquement le SQL ; `scope_code.languages`
identifie les autres langages. `etl_search_sql` recherche uniquement le SQL.
Les exécutions enregistrées dans le signal commun peuvent inclure jusqu'à 128
entrées `execution.history` (identifiant, état, début, fin, métriques), consultables
par les inspections et statuts ETL. Elles ne deviennent jamais des exécutions en
cours ou des valeurs DAX mesurées.

Références : [projets sémantiques Power BI](https://learn.microsoft.com/en-us/power-bi/developer/projects/projects-dataset),
[TMSL](https://learn.microsoft.com/en-us/analysis-services/tmsl/tabular-model-scripting-language-tmsl-reference),
[TMDL](https://learn.microsoft.com/en-us/analysis-services/tmdl/tmdl-overview),
[syntaxe et identités DAX](https://learn.microsoft.com/en-us/dax/dax-syntax-reference).
