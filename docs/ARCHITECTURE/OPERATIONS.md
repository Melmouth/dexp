# Construction, installation et cycle de vie des services

[Architecture](README.md) · [Index des scripts](COMMUNICATIONS.md) · [Déployer](../INSTALLATION/DEPLOY.md) · [Exploiter](../INSTALLATION/OPERATIONS.md) · [Recette](../INSTALLATION/RECETTE.md)

Cette page décrit les appels des scripts opérateur et les fichiers qui commandent
le processus. Les procédures à exécuter chez un client restent dans les guides
[DEPLOY](../INSTALLATION/DEPLOY.md) et [OPERATIONS](../INSTALLATION/OPERATIONS.md).
Une commande d’installation, une migration, un démarrage et une recette sont
quatre opérations distinctes.

## 1. Construire trois distributions, avec trois périmètres

```mermaid
flowchart TD
    Source[Sources et contrats] --> Core[build_release.py]
    Source --> Console[Build console]
    Core --> Product[build_product_release.py]
    Console --> Product
    Product --> Verify[verify_bundle puis stage_verified_bundle]
    Verify --> Runtime[Installer core/install.py]
    Runtime --> Activate[activate_bundle]
    Activate --> Pointer[current-product.json]
    Pointer --> Config[Configuration opérateur]
    Config --> Server[serve puis create_product_app]
    Product --> Demo[build_demo_release.py]
    Demo --> Environment[DEMO/install.py]
    Environment --> Sources[Bases et ETL de démonstration]
```

| Builder | Appels et entrées | Résultat |
|---|---|---|
| `tools/build_release.py` | `stage_source()` copie l’allowlist ; `uv build` produit la wheel ; `uv export` produit les locks ; `verify_packaged_sources()` compare chaque fichier applicatif à la source préparée. | Archive noyau : wheel, installateurs racine, locks, wheelhouse admis, templates et documentation. `release.json` inventorie les empreintes. |
| `tools/build_product_release.py` | `build()` valide le cache de wheels produit, appelle `build_release()`, ajoute web, artefacts bureau explicitement fournis, installateurs serveur, exemples, notices et docs. | Archive produit avec `product-release.json`, SBOM et inventaire exact ; signature éditeur si les clés sont fournies. |
| `tools/build_demo_release.py` | `build()` vérifie le produit incorporé, sélectionne `OPERATOR_FILES` et `environment_sources()`, ajoute Python portable et les composants optionnels admis. | Paquet opérateur séparé ; environnement achats, scripts de cycle de vie et payload produit. Images Docker, client bureau et moteur natif sont des options explicites de construction. |

Le builder produit ne transforme pas l’absence d’une recette en succès :
`_copy_qualification()` copie une liste fermée de reçus de la version et énumère
les absences. `_copy_product_docs()` utilise `DOCUMENTATION_FILES`, partagé avec
le noyau. `copy_documentation()` du builder démo conserve les chemins canoniques
`DEMO/` et les guides du produit incorporé ; les points d’entrée opérateur restent
à la racine de l’archive. Les liens sont vérifiables après extraction avec
`tools/check_documentation.py --root EXTRACTION --bundle`.

Les dépendances installées, comptes natifs, états métier et archives opérateur
ne sont pas collectés par ces builders. La signature atteste les octets admis ;
elle ne prouve ni l’accès à une source cliente ni la justesse d’une analyse.

## 2. Installer le runtime, puis activer le produit

Les wrappers racine `install.sh` et `install.ps1` appellent **le noyau**
`install.py`. Ils ne sont pas les wrappers de la démonstration. L’installateur
noyau vérifie `release.json`, la wheel et les exigences verrouillées, crée une
release Python dédiée, la contrôle avec `check_runtime()`, puis met à jour
`current.json` et les lanceurs gérés. `atomic_json()` écrit un fichier temporaire
puis utilise `os.replace()` pour publier le pointeur.

`product/installers/install_server.py` journalise l’enchaînement de
l’installation complète, avec restauration des pointeurs en cas d’échec :

1. `verify_bundle()` admet la signature et l’inventaire ; un paquet non signé
   exige le choix explicite `--qualification`.
2. Préfixe immuable et workspace mutable doivent être disjoints. Un répertoire
   non vide sans marqueur `.harness-product.json` est refusé.
3. `stage_verified_bundle()` copie puis revérifie une version privée du paquet.
   Seule cette copie est ensuite exécutée, pas le répertoire de téléchargement.
4. Le script écrit `installation-operation.json` avec `installing_runtime`,
   appelle `core/install.py --extras data,mcp,product --client none`, puis écrit
   `activating_product`.
5. `activate_bundle()` vérifie le schéma d’état attendu et prépare
   `releases/<version>-<empreinte>`. Son journal `operation.json` passe par
   `staging`, `prepared`, `activated` ; `current-product.json` sélectionne la
   release.
6. L’installation se termine avec `installed_not_started`. En cas d’exception,
   les anciens pointeurs runtime/produit sont restaurés et le journal indique
   `failed_not_started`.

Extrait illustratif du pointeur produit, sans installation réalisée ici :

```json
{
  "schema_version": 1,
  "release": "0.9.0-empreinte-du-manifeste",
  "state_schema": 1,
  "manifest_sha256": "empreinte complète du manifeste admis",
  "version": "0.9.0"
}
```

Le pointeur choisit des binaires ; il ne choisit pas une nouvelle base métier et
ne réinitialise pas les conversations. Une bascule de release n’est pas une
migration des données. Si la récupération d’un pointeur échoue elle-même,
l’installateur conserve une erreur explicite à rapprocher avec son journal.

## 3. Composer les services à partir de la configuration

La commande `harness-product serve --config ...` charge `ProductConfig`, puis
`create_product_app()`. `_compose_product_app()` construit les services dans un
ordre concret :

| Composition | Dépendance transmise |
|---|---|
| `ProductStore`, `IdentityService` et authentificateur du mode admis | Configuration d’identité locale ou OIDC et persistance scopée par `tenant_id` ; aucun repli implicite entre modes. |
| `ProviderManager.from_file()` | Fichier des fournisseurs et, en état partagé, registre des comptes dans le store. Sans fournisseur configuré, le serveur conserve un fournisseur indisponible ; il n’invente pas un moteur. |
| `AdminService` | Store, configuration, authentificateur, fournisseurs et registre de connecteurs. Il devient l’autorité de résolution des espaces. |
| `PresentationHistory`, `EventNotifications` | Store produit ; lecture/reconstruction de présentation et réveil des lecteurs. |
| `FileObjects` ou `S3Objects`, puis `ArtifactRepository` | Backend d’octets choisi par configuration ; en mode partagé, les identités des volumes filesystem sont admises explicitement. |
| `ProductJobs`, `RuntimeBridge`, `CatalogMaintenance`, `MCPBroker` | Store et espaces autorisés ; séparation du travail documentaire, de l’accès outils et de la maintenance des catalogues. |
| `providers.configure_runtime()` | URL MCP loopback, factory d’identité de tâche, fonction d’admission de workspace et `native_host_id`. |
| `LoginManager`, routes, dispatcher et lifespan | État de connexion partagé si nécessaire, exécution et fermeture des ressources possédées. |

`CompositionResources.own()` enregistre les fermetures à mesure que les services
sont créés. Si une configuration est rejetée avant que FastAPI entre dans son
lifespan, `resources.rejected()` libère déjà ces ressources. Ce nettoyage évite
de laisser un store ou une notification ouverts après une composition partielle.

## 4. Séparer les rôles API, worker et opérateur

`ProductStore.is_postgres` sélectionne la coordination distribuée. Le rôle
`execution_role` distingue `combined`, `api` et `worker`. Le worker acquiert les
tâches du store ; l’API n’envoie pas des références de processus Python au client.
`native_host_id` identifie l’hôte qui possède les comptes natifs.

Dans `product/deployment/compose.example.yaml` :

- API et worker utilisent une image référencée par digest et une configuration
  montée en lecture seule ; les fichiers d’environnement privés sont distincts.
- Le worker possède le volume des comptes natifs. Un profil API séparé ne doit
  pas recevoir ces identifiants. Le volume d’état et les objets doivent être
  cohérents avec la configuration de persistance partagée.
- Le service `operator`, dans un profil Compose séparé, reçoit son identité de
  migration et le répertoire de sauvegarde. Il n’est pas un worker de dialogue.
- Les bases sources, l’IdP et la passerelle modèle sont externes. Aucun service
  PostgreSQL métier n’est démarré par ce template du produit.

La présence d’un port HTTP ne suffit pas à rendre une instance prête.
`DispatchHealth.snapshot()` rend le dispatcher indisponible si sa dernière
observation `ready` date de plus de trente secondes. Les endpoints de santé et
les diagnostics ont leurs portées propres ; les contrôles réseau de source ou
modèle restent des recettes opérateur explicites, pas des requêtes cachées dans
`doctor`.

## 5. Maintenance, migrations et sauvegardes

`application_lifespan()` démarre `dispatcher.run()` pour les rôles qui exécutent
et, si sa politique est active, `catalog_maintenance.run(stopping)`.
`CatalogMaintenance.run_once()` réclame un job via
`CatalogMaintenanceRepository.claim()`, lance la collecte, utilise une garde de
publication puis termine le reçu avec `finish()`. Une simple tentative ne
renouvelle pas la preuve de fraîcheur autoritaire. Le détail des générations et
contrôles source est dans [Sources](SOURCES.md).

| Commande opérateur | Fonction appelée et séparation utile |
|---|---|
| `migrate-state` | `persistence.migrations.migrate_product()` prépare les schémas produit/workspace ; ce n’est pas une migration des sources client. |
| `import-state` | Importe une autorité SQLite quiescente vers une autorité PostgreSQL explicitement désignée, dont le schéma est admis ou préparé sous `migration_context` ; la configuration seule ne transfère pas les données. |
| `backup --config ...` | `backup_product()` ou `backup_sqlite_product()` selon la persistance. La sauvegarde compose autorités, définitions d’espaces, objets et fichiers privés requis sous quiescence déclarée. |
| `restore-state` | `restore_product()` ou `restore_sqlite_product()` ; contrôle manifeste, objets, destinations et autorité avant restauration. |
| `restore --backup ... --target ...` | `product_release.restore_state()` restaure une sauvegarde locale vers un nouveau répertoire d’inspection, sans écraser l’état actif. |
| `preview-reset` / `reset-knowledge` | Inspection puis purge opérateur d’un espace avec sauvegarde, clé d’idempotence et confirmations explicites. Le retrait des conversations est une option distincte. |

`reboot-harness.bsh` transmet par défaut `preview-reset`. Avec `--apply`, il
appelle `reset-knowledge --quiescent --confirm-reset-knowledge
--retire-conversations`, puis lance éventuellement le fichier `--start` fourni.
Il ne devine ni le processus à arrêter ni l’adresse d’une base source. Son nom
ne signifie pas qu’il puisse réinitialiser tout le serveur sans périmètre.

Les comptes natifs et secrets source ne sont pas des pièces de recette publiques.
Le protocole de sauvegarde n’apporte pas une transaction universelle entre une
source SQL, un fournisseur modèle et S3. La mise au repos et la vérification des
manifestes restent nécessaires ; voir [Persistance](PERSISTENCE.md).

## 6. Arrêter sans attendre indéfiniment les clients

`ProductServer.shutdown()` positionne `app.state.shutdown_event` avant le drain
Uvicorn. Cela permet aux lecteurs SSE permanents de sortir avant la fermeture du
lifespan. `run_product_server()` fixe `timeout_graceful_shutdown=3` et désactive
le journal d’accès HTTP de ce serveur.

Dans le `finally` de `application_lifespan()`, `ShutdownSequence` procède ainsi :

1. positionner `stopping`, fermer la maintenance et annuler ses boucles ;
2. fermer les authentifications natives, annuler les tours possédés et marquer
   l’interruption locale lorsque ce processus en est responsable ;
3. borner le drain des tours et jobs, puis fermer les fournisseurs ;
4. fermer MCP, notifications, bridge runtime et store, même si une étape antérieure
   a échoué ; conserver les erreurs de nettoyage au lieu de les déclarer réussies.

Les bornes de nettoyage des groupes de tâches sont généralement de deux secondes,
celles des fournisseurs/authentifications de trois secondes dans ce lifespan.
Ce ne sont pas des délais métier d’analyse. Fermer Electron ne déclenche pas cette
séquence serveur. Un redémarrage relit tâches, baux et reçus ; il ne promet pas la
continuation instruction par instruction d’un processus natif interrompu.

## 7. Garder la démonstration hors du noyau

`DEMO/install.ps1` ou `DEMO/install.bsh` → `DEMO/install.py` →
`deployment/manager.py` gèrent les artefacts, chemins actifs et services de
l’environnement. `backend_runner.py` prépare le serveur,
`catalog_readiness.py` contrôle l’admission des catalogues et `native_reuse.py`
gère l’adoption explicite d’une connexion native existante.

Les wrappers `start`, `stop`, `status`, `health`, `rollback` et
`reset-conversations` délèguent à ce gestionnaire. Le client Windows est lancé
par `launch-desktop.ps1` après vérification du backend. Les producteurs privés
de `DEMO/environment` créent les événements déterministes ; les API, la collecte
et dbt alimentent les trois bases. `semantic/export_metadata.py` fournit le
signal sémantique. Les générateurs et oracles ne sont pas des sources visibles
pour le modèle du produit.

La factory `product/demo.py` conserve la frontière loopback et son marqueur
privé, puis compose le service d'identité local du produit. Elle n'offre ni
connexion sans mot de passe ni commutateur de persona. L'installation appelle
explicitement `bootstrap-demo-accounts` : cinq comptes sont préparés une seule
fois. Les identités historiques `admin`, `user` et `viewer` gardent leur clé
interne sous les logins `admin`, `user1` et `viewer1`. Démarrer ou remettre à zéro
les conversations/KM ne recrée aucun compte et ne rétablit aucun droit.
`product/identity_operator.py` porte la préparation, récupération et transition
opérateur ; le serveur HTTP n'expose pas ce bootstrap.

`DEMO/acceptance/run.py` appelle les parcours de recette explicitement autorisés.
Il n’est ni un service permanent ni une étape implicite de `make check`. Les
cycles et le vocabulaire achats appartiennent à cette distribution ; les
connecteurs du produit restent configurables pour une autre organisation.

## 8. Contrôler les frontières avant distribution

`make install` installe les dépendances verrouillées. `make check` exécute Ruff,
pytest, les inventaires source/permissions/documentation, la parité, le typage
console et les tests frontend. Les tests conditionnels non exécutés sont signalés.
`source_inventory.py` classe le périmètre ; `documentation_inventory.py` analyse
les scripts sans les importer ; `check_documentation.py` vérifie liens, ancres,
navigation et liste de guides distribués.

Le scellement `product/manifests/parity.json` compare des empreintes relues.
Le régénérer n’est pas une preuve de non-régression : les deltas doivent être
relus avant cette opération. Les migrations publiées et fixtures restent
immuables. `tests/test_installation.py` et les tests produit de release vérifient
les refus de paquets incomplets et les pointeurs ;
`tests/product/test_application_lifecycle.py` couvre composition et fermeture.
Une recette de paquet n’est pas une recette du compte modèle, de l’IdP ou des
sources de la future installation.

L’index [COMMUNICATIONS](COMMUNICATIONS.md) couvre aussi les outils de recette,
les scripts SQL, les templates et les scripts frontend. Ses arêtes statiques ne
remplacent pas les contrats de processus exposés dans [Interfaces](INTERFACES.md).
