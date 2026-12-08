# Persistance, droits et concurrence

[Architecture](README.md) · [Interfaces](INTERFACES.md) · [Connaissances et documents](CONNAISSANCES_DOCUMENTS.md) · [Exploitation](../INSTALLATION/OPERATIONS.md)

Le backend possède plusieurs autorités persistantes. Une conversation, un reçu
d'exécution, une observation de catalogue et une connaissance certifiée ne sont
pas la même ligne de données ni le même droit. Les services peuvent utiliser
SQLite ou des namespaces PostgreSQL ; les bases sources interrogées par les
connecteurs restent séparées de cet état du produit.

## 1. Déterminer où une écriture va réellement arriver

`PersistenceSettings` porte `mode`, `dsn_env`, `migration_dsn_env`,
`application_role`, `namespace` et `auto_migrate`. Les champs DSN sont des **noms de
variables**, validés comme tels, jamais des URL de connexion littérales.
`scoped(scope)` ajoute une composante préfixée par sa longueur au namespace,
pour éviter l'ambiguïté d'une concaténation libre.

`DatabaseTarget.schema` calcule le namespace SQL comme suit :

```text
h_ + sha256(namespace + "\0" + logical_name).hexdigest()[:40]
```

Ainsi, `runtime.sqlite3` dans deux espaces n'est pas la même autorité. Un nom
logique conservé pour compatibilité ne signifie pas qu'un fichier SQLite sera
ouvert. `register_tree(root, settings)` rattache les chemins de cette racine à la
configuration ; `state_target_for()` choisit la racine enregistrée la plus
spécifique. Une racine déjà associée à un autre mode/namespace/DSN ne peut pas
être réaffectée silencieusement.

`persistence.connection.connect()` choisit ensuite, dans cet ordre :

1. `RemoteConnection` si le chemin appartient à un broker privé autorisé ;
2. `BorrowedConnection` si un service de confiance a fourni une transaction
   existante pour cette autorité ;
3. `sqlite3.connect()` si aucune cible n'est enregistrée, notamment pour des
   bases locales qui ne constituent pas l'état produit géré ;
4. `SQLiteCoreConnection` et admission de révision pour un état local enregistré ;
5. `PGConnection` pour une cible PostgreSQL.

`connect_local_state()` maintient explicitement certains journaux clients locaux :
ils ne doivent pas hériter du namespace PostgreSQL d'un workspace. Le broker de
persistance utilise un socket Unix privé et une liste de chemins admis ; il ne
fournit pas les identifiants de base au worker appelant.

| Autorité | Modules et objets principaux | Frontière de conservation |
|---|---|---|
| Produit | `ProductStore` : `sessions`, `bindings`, `tasks`, `events`, décisions, connexions et partage | Identité de session, droits, tâches et journal durable. |
| Identités produit | `IdentityService` : mode admis, comptes locaux, hashes, liens OIDC, sessions et journal | Identité interne stable ; administration globale distincte des droits par espace. Aucun credential transmis aux workers modèles. |
| Runtime | `core/store.py` : exécutions, étapes, preuves et reçus | Trace des capacités ; le statut d'un message UI n'est pas le statut d'une preuve. |
| Catalogue/graphe | `GraphStore`, `DataService`, `catalog_runtime_state` | Générations, projections, provenance et horloges de contrôle. |
| KM | `KnowledgeService` et tables `knowledge_*` | Versions de contenu, décisions, audiences et dépendances. |
| Documents | `conversation_documents`, `document_segments`, `private_artifacts` | Métadonnées et références aux objets ; les octets restent dans leur backend. |
| Objets | `FileObjects` ou `S3Objects` via `ArtifactRepository` | Clés privées, octets immuables, taille et SHA-256. |

## 2. Ouvrir PostgreSQL avec un rôle qui ne contourne pas les droits

`PGConnection.__init__()` résout la variable de connexion, puis ouvre un moteur
SQLAlchemy via `engines.engine_for()` ; le pilote DB-API est psycopg2. Les services
emploient des requêtes explicites, pas un modèle ORM commun à tous les domaines.
`PGCursor` et `dialect.py` adaptent les contrats de requête existants au backend.

Hors mode migration (`auto_migrate=false` et absence de `migration_context`),
l'ouverture vérifie que le rôle applicatif :

- n'est ni superuser ni `BYPASSRLS`, et n'hérite pas d'un rôle ainsi privilégié ;
- correspond à `application_role` si celui-ci est configuré ;
- ne possède pas le schéma ni les tables de l'autorité, directement ou par rôle.

La connexion fixe `search_path` au schéma calculé et à `pg_catalog`, puis vérifie
les révisions attendues. Un schéma absent produit `MigrationRequired` : le
serveur applicatif ne transforme pas cette absence en permission de créer ses
tables. Le rôle de migration peut utiliser `migration_dsn_env` séparément.

`StateScope(actor_id, workspace_id, service)` est un contexte serveur.
`apply_state_scope()` envoie, **pour la transaction seulement**, les variables
PostgreSQL `harness.actor_id`, `harness.workspace_id`, `harness.service_scope`
et `harness.writer_revision`. Le paramètre local de `set_config(..., true)` évite
de conserver cette identité sur la prochaine utilisation du pool. Les politiques
RLS des migrations utilisent ces informations ; l'absence d'acteur n'est pas en
elle-même une autorité de service.

SQLite conserve les vérifications applicatives et les transactions locales. Il
ne fournit pas la sécurité par ligne de PostgreSQL. Une base PostgreSQL partagée
ne suffit donc pas à elle seule : rôle, migrations et contexte doivent être admis.

## 3. Écrire sous une transaction et des verrous identifiés

`product/transactions.py:operation()` décore un inventaire fermé d'opérations du
store. Il extrait l'acteur de la signature du service, installe le `StateScope`
et décrit les ressources concernées : conversation, tâche, décision, registre de
connexions ou espace pour une modification de membres. L'acteur ne vient jamais
d'une clé libre contenue dans un résultat modèle.

`resolve_store_resources()` complète ces références avec leur conversation
parente et la tâche possédée, puis les trie. `ProductStore.db()` ouvre
`_transaction()` avec ce périmètre.

```mermaid
sequenceDiagram
    participant S as Service produit
    participant P as ProductStore
    participant C as Connexion état
    participant L as Baux et autorité
    S->>P: Opération avec acteur et ressources
    P->>C: Ouvrir transaction
    P->>C: Verrouiller ressources si PostgreSQL
    P->>L: Vérifier bail et authentification active
    S->>C: Lire, contrôler révision, écrire et journaliser
    P->>C: Commit
    P-->>S: Résultat puis notifications des événements validés
```

Sur SQLite, le store configure WAL, clés étrangères, `busy_timeout=15000`, puis
`BEGIN IMMEDIATE`. Un seul writer modifie alors cet état à la fois. Sur
PostgreSQL, `begin_product()` prend un verrou transactionnel consultatif partagé
sur le namespace : barrière commune avec la maintenance. `lock_resources()` prend
ensuite les verrous exclusifs des identités utiles, dans un ordre déterministe.
Deux conversations indépendantes ne prennent donc pas un verrou exclusif sur
l'ensemble du workspace.

Les appels conservés sans contrat plus fin utilisent la barrière exclusive de
namespace (`scope="legacy"` dans l'adaptateur). Ce choix de sérialisation est
explicite ; il ne faut pas déduire que toutes les écritures produit sont aussi
finement parallélisées. `PGConnection.transaction()` refuse une unité de travail
imbriquée implicite.

Avant de rendre la connexion au service, le store appelle `check_lease_in_tx()`
et `check_native_login_in_tx()`. Après succès, il commit puis diffuse les
notifications mises en attente. Une exception provoque rollback ; le journal
non committé ne doit pas être annoncé aux lecteurs comme un événement durable.

Pour les lectures, `read_db()` réutilise éventuellement une unité de
`read_evaluation`. Sinon PostgreSQL ouvre `REPEATABLE READ READ ONLY`.
Les réévaluations d'accès qui doivent voir une révocation plus récente utilisent
les frontières prévues pour obtenir une lecture courante ; un ancien snapshot
n'est pas une autorisation permanente.

## 4. Empêcher un ancien worker de publier à la place du nouveau

`task_dispatch` conserve notamment `task_id`, propriétaire, hôte, génération,
statut, expiration et annulation. `claim_dispatch()` sélectionne les travaux
éligibles ; PostgreSQL ajoute `FOR UPDATE OF d SKIP LOCKED`. L'acquisition prend
également en compte les baux et quarantaines des comptes natifs.

`execution_lease(store, task_id, owner, generation)` installe ce titre d'exécution
sur le tour. `renew_dispatch()` vérifie l'autorité avant de prolonger le bail.
Chaque transaction du store le revérifie : un owner/generation périmé provoque
`task_ownership_lost`, y compris lors d'une lecture réautorisée au nom du user.
La fermeture d'une ancienne tâche ne peut pas libérer le bail d'une nouvelle
génération, car `finish_dispatch()` filtre les trois coordonnées.

Les durées de bail et les checkpoints sont des mécanismes d'exécution, pas une
promesse de rejeu universel. Un checkpoint API déclaré sûr peut être réassigné.
Un processus natif perdu dont les effets sont incertains n'est pas relancé comme
si aucun appel n'avait eu lieu. Les détails du dialogue sont dans [Exécution](EXECUTION.md).

## 5. Distinguer idempotence, version et atomicité

Ces mécanismes se complètent ; ils ne sont pas interchangeables.

| Mécanisme | Exemple réel | Ce qu'il empêche |
|---|---|---|
| Unicité et empreinte d'entrée | `tasks` : `UNIQUE(session_id,key)` avec `input_hash` | Créer deux tâches métier pour un même envoi ; accepter un contenu différent sous la même clé. |
| Reçu idempotent | `KnowledgeService._write()` : opération + payload, acteur et espace | Rejouer une décision ou un dépôt déjà enregistré ; oublier de recontrôler les droits à sa restitution. |
| Révision attendue | KM `expected_revision` et `version_id` | Accepter/certifier un contenu modifié après affichage. |
| Compare-and-swap des octets | Artefact `previous_sha256` et `path_version` | Écraser une version publiée entre lecture et remplacement. |
| Fencing du worker | `(task_id, owner, generation)` | Laisser un ancien worker écrire après perte de son bail. |
| Transaction de domaine | Graphe et projections ; contenu KM, état et outbox | Publier la moitié d'un changement dans la même autorité. |

Il n'existe pas de transaction distribuée universelle entre une base source,
un fournisseur de modèle, PostgreSQL et S3. Le stockage d'objets écrit les octets
avant la référence SQL. L'outbox KM écrit la notification dans une autre autorité
avant d'acquitter son événement d'origine. Ces chemins utilisent des reçus et
une réconciliation, pas une affirmation d'atomicité globale.

Le SSE utilise `events.sequence` et une relecture depuis le curseur. Les
notifications locales réveillent les consommateurs ; elles ne remplacent pas la
ligne persistée. Reprendre la lecture d'événements ne réexécute pas les outils.

## 6. Migrer et restaurer sans réinventer l'historique

Les révisions Alembic et contrats SQLite publiés restent immuables.
`migrate_workspace()` et `migrate_product()` préparent les autorités avec un
contexte opérateur. `auto_migrate` est un choix de configuration explicite ;
modifier simplement `mode` ou une variable DSN ne migre pas les données.

`plan_sqlite_import()` prépare l'état à reprendre.
`import_sqlite(source, target, actor_mapping, dry_run, object_backend)` :

1. Ouvre la source en lecture seule et la cible PostgreSQL sous
   `migration_context` ; prépare/admet les révisions de structure puis refuse
   une destination contenant des données applicatives à écraser.
2. Exige une correspondance explicite et injective des acteurs privés ; fusionner
   deux identités n'est pas une option implicite d'import.
3. Trie les tables selon leurs dépendances, copie les colonnes typées, conserve
   identifiants, dates, révisions et empreintes ; compare les données reprises.
4. Vérifie les octets d'artefacts au moyen du backend explicitement fourni.
5. Traite les états d'exécution et d'authentification historiques comme des
   autorités à réconcilier/quarantainer, pas des tâches à relancer.

L'import s'exécute dans une transaction PostgreSQL ; les projections de recherche
sont reconstruites par les mécanismes relationnels. Un cycle de dépendances non
pris en charge exige une migration explicite, au lieu de désactiver les contrôles.

`backup_sqlite_product()`, `backup_product()` et les fonctions de namespaces de
`persistence/backup.py` produisent des archives avec inventaire et empreintes.
Le chemin PostgreSQL utilise `pg_dump`/`pg_restore` sous autorité opérateur.
La restauration vérifie cible, manifeste et objets ; la conservation des lignes
ne suffit pas si les fichiers référencés ont disparu. Une sauvegarde cohérente
nécessite les préconditions de quiescence documentées dans [Exploitation](../INSTALLATION/OPERATIONS.md).

La remise à zéro conversation/KM utilise son propre parcours : aperçu, vérification
des activités et dépendances, sauvegarde, suppression ciblée et reçu. Elle ne
réinitialise ni source métier ni compte natif ; effacer récursivement la racine
d'état contournerait ces garanties.

## Tests qui matérialisent ces propriétés

| Test existant | Propriété vérifiée |
|---|---|
| `tests/product/test_task_leases.py::test_submission_and_dispatch_are_one_transaction_and_only_one_claims` | Message et file atomiques, acquisition unique. |
| `tests/product/test_task_leases.py::test_safe_api_checkpoint_is_reassigned_and_stale_completion_cannot_release_new_owner` | Fencing après réattribution. |
| `tests/test_postgres_persistence.py::test_application_role_cannot_read_another_namespace_without_context` | Cloisonnement effectif au niveau PostgreSQL. |
| `tests/test_postgres_persistence.py::test_active_turn_observes_replica_revocation_outside_an_older_read_snapshot` | Révocation réévaluée au-delà d'un snapshot ancien. |
| `tests/test_postgres_persistence.py::test_import_preserves_rows_hashes_and_refuses_nonempty_target` | Reprise contrôlée sans écrasement de destination. |
| `tests/test_postgres_persistence.py::test_full_product_archive_restores_into_new_database_with_verified_objects` | Restauration conjointe des références et des octets. |

Les tests PostgreSQL nécessitent leur recette isolée explicite. Leur présence
dans le dépôt n'atteste pas une exécution dans l'environnement d'un client.
