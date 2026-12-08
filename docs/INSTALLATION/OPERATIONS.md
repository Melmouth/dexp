# Exploitation

[Documentation](../README.md) · [Déploiement](DEPLOY.md) · [Recette](RECETTE.md) · [Architecture](../ARCHITECTURE/README.md)

Les bases et ETL restent exploités par le client. Démarrer ou arrêter le harnais
ne doit pas démarrer ou arrêter ces sources. Fermer le client bureau détache la vue ;
cela n'arrête ni le backend ni un travail en cours.

## Supervision et incidents

Superviser le backend Linux avec le gestionnaire de services choisi par l'IT.
Adapter `product/data-harness.service.example`, ses chemins et ses droits.
En mode local, SQLite exige un disque durable et un seul processus propriétaire.
En mode partagé, PostgreSQL est l’autorité des sessions, connaissances, preuves,
accords, files et registres. Les workers prennent une lease ; une notification ou
un client connecté n’est pas l’autorité d’exécution. API et workers partagent les
volumes privés déclarés ; aucun repli vers un fichier SQLite ou un volume local
vide n’est admis lorsqu’une dépendance PostgreSQL ou partagée manque.

`harness-product doctor --config /chemin/server.json` vérifie la configuration sans
contacter les sources ou un modèle. Cela ne prouve pas la disponibilité d'un IdP,
d'une base ou d'un compte fournisseur : les tester séparément dans la recette.

Les contrôles HTTP ont des portées distinctes :

| Contrôle | Ce qu’il établit |
|---|---|
| `GET /health/live` | Le processus répond. |
| `GET /health/ready` | Le backend est admis selon son rôle, sa persistance et son dispatcher. |
| `GET /api/v1/status` | État produit présenté au client ; aucune inférence de test implicite. |
| `GET /api/v1/workspaces/{workspace_id}/catalog-maintenance` | État des collectes et horloges des seules sources autorisées. |

Une readiness réussie ne mesure ni la disponibilité d’un compte modèle ni la
fraîcheur métier des lignes sources. Utiliser les critères distincts de la
[recette](RECETTE.md) et de la [maintenance du catalogue](DEPLOY.md#maintenance-des-métadonnées).

En cas de coupure, rouvrir la conversation et relire son état enregistré. Ne pas
renvoyer une demande d'écriture pour débloquer l'interface. Vérifier d'abord son
résultat dans le registre et, pour une action qui l'exige, son accord ; une issue
incertaine reste à réconcilier. La création d'un document ou d'une proposition KM
ne doit pas déclencher un nouvel accord dans le chat.
Après un redémarrage, une opération interrompue ne doit pas apparaître réussie.

Pour le support, conserver version exacte, périmètre, heure, classe d'erreur et
résultats des contrôles. Les identifiants internes servent au diagnostic opérateur. Une tentative de
proposition refusée avant l’exécution reste distincte d’un dépôt échoué ou d’un
résultat dont la restitution est incertaine. Relire le reçu avant toute reprise ;
un nouveau jeton d’assistance n’autorise pas à rejouer une écriture incertaine.
Ne pas joindre de jeton, mot de passe, home natif ou conversation complète sans
nécessité et autorisation.

### Diagnostiquer les traitements de documents

Les commandes documentaires du CLI fonctionnent dans un sous-processus isolé.
Sur Unix disposant du module `resource`, sa limite `RLIMIT_AS` est de 512 Mio
d'espace d'adressage virtuel, ou moins si le processus hérite d'une limite
inférieure. Elle s'applique aussi à l'export XLSX. L'export SQL vers CSV est écrit
directement et atomiquement par le serveur ; cette limite du worker ne couvre
pas ce chemin. Ce plafond n'est ni une mesure de RAM consommée ni une garantie
que toutes les transformations d'un fichier admis en taille tiennent en mémoire.

| Code | Contrôle opérateur |
|---|---|
| `FILE_MEMORY_LIMIT` | Épuisement mémoire signalé par le worker. Examiner la taille et les opérations ; réduire les duplications et préparer une synthèse avant de l'ajouter au classeur. |
| `workbook_cell_limit` | Plafond de cellules matérialisées dépassé. Une copie ordinaire est comptée avant allocation ; une branche admise comme vue agrégée est comptée lors de la création de sa synthèse. Les copies livrées restent intégralement comptées. |
| `FILE_RESOURCE_GUARD_UNAVAILABLE` | La limite de ressources n'a pas pu être appliquée ; le traitement n'a pas démarré. Vérifier les limites et droits du processus serveur. |
| `FILE_WORKER_TERMINATED` | Arrêt par signal ; consulter le signal conservé et les journaux du système. Ce code ne prouve pas, seul, un manque de mémoire. |
| `FILE_TIMEOUT` | Le délai du traitement est dépassé ; vérifier le périmètre avant toute nouvelle demande. |
| `FILE_WORKER_PROTOCOL` | Le worker n'a pas fourni un reçu valide. Ne pas le considérer comme un succès ou rejouer aveuglément une écriture. |
| `workbook_serialization_mismatch` | La relecture ne permet pas de valider le classeur produit ; aucune sortie n'est publiée. |

Le registre d'exécution conserve le champ privé `backend_diagnostic` : commande,
code de sortie et signal éventuel, taille des sorties, SHA-256 du stderr, classe
d'exception reconnue et limite mémoire lorsqu'elles sont disponibles. Le stdout,
le stderr brut, les arguments et les cellules ne sont pas recopiés dans ce
diagnostic. La réponse MCP conserve le code d'erreur sans exposer le diagnostic
privé. Un ancien reçu dépourvu de ces informations ne permet pas de reconstruire
après coup la cause exacte d'un arrêt.

Pour un plan de classeur réussi, `meta.execution_strategy` précise la politique
d'optimisation et le nombre de copies de détail évitées. `meta.execution_profile`
donne les durées de chargement, transformation, sérialisation et vérification.
Le maximum RSS y est un maximum du processus observé à la fin de chaque phase,
pas une allocation attribuable à cette seule phase. Comparer les durées sur la
même machine et les mêmes données ; la fusion d'une branche ne supprime aucun
contrôle du fichier produit et n'augmente pas le délai du service.

Après un échec du worker, le staging n'est pas publié et les versions précédentes
restent disponibles. Distinguer cet échec d'une issue incertaine du commit de
publication : pour cette dernière, appliquer la réconciliation du reçu avant
toute reprise. Voir le [moteur documentaire](../ARCHITECTURE/CONNAISSANCES_DOCUMENTS.md#7-produire-un-livrable-et-publier-ses-octets)
et les contrôles de [recette](RECETTE.md#documents-et-références).

## Configuration et import

Une mise à jour d'état passe par `harness-product migrate-state --config ...`,
serveurs et workers arrêtés. Alembic conserve la révision de chaque autorité ;
les constructeurs métier ne portent plus les évolutions de schéma. Pour une
adoption sur place, les lignes, identités, compteurs et connaissances restent
dans leur autorité. Un transfert SQLite vers PostgreSQL utilise le parcours
d'import vérifié ci-dessous.

La persistance du fichier serveur gouverne toutes les autorités du produit ;
son absence sélectionne SQLite local. La persistance d’un TOML utilisé seul
concerne ce runtime autonome, sans remplacer le choix du serveur produit.

Après mise à jour du fichier opérateur des connexions API, appliquer sa révision :

```sh
harness-product apply-provider-connections --config /chemin/server.json \
  --expected-revision 1 --operator-id OPERATEUR
```

Un conflit de révision exige une relecture. Pour un ancien état SQLite, arrêter
ses écrivains, préparer les schémas PostgreSQL, puis inspecter avant import :

```sh
harness-product import-state --config /chemin/server.json \
  --source /ancien/product.sqlite3 --logical-database product.sqlite3 \
  --quiescent --dry-run
```

Fournir ensuite `--identity-map /chemin/identites.json` et retirer `--dry-run`.
Le fichier est un objet JSON d’identités historiques vers les identités actuelles,
sans fusion implicite. Si l’état possède déjà des comptes ou habilitations, chaque
`user_id` doit rester identique : la préparation refuse tout renommage de clé
interne avant d’écrire dans PostgreSQL. Changer d’IdP passe par les liaisons OIDC
décrites ci-dessous, sans réattribuer les conversations. Ajouter `--workspace-id` pour chaque base d’un espace,
par exemple `runtime.db` ou `data/catalog.sqlite3`. Importer toutes les autorités
concernées ; un seul fichier produit ne contient pas la KM.

L’import vérifie les lignes et empreintes, conserve les payloads historiques,
interrompt les travaux en cours et retire les accords réutilisables. Les contextes
natifs et anciens périmètres physiques sont mis à l’écart. Les objets privés
exigent également leurs octets, copiés puis vérifiés dans le stockage cible déclaré. Une adoption du namespace doit résulter
d’une revue opérateur explicite :

```sh
harness-product adopt-workspace-state --config /chemin/server.json \
  --workspace-id business --operator-id OPERATEUR \
  --review-reference REVUE --confirm-reviewed-state
```

Si un périmètre existe déjà, fournir sa valeur attendue avec
`--expected-previous-scope` ; aucun écrasement aveugle.

## Récupérer un administrateur local

Arrêter les API et workers, sauvegarder l'état et identifier le `user_id` exact.
`recover-local-admin` réactive explicitement ce compte, rétablit son autorité de
gestion des identités, réinitialise son mot de passe et invalide ses anciennes
sessions. Elle ne recrée ni conversations, ni KM, ni comptes fournisseurs :

```sh
harness-product recover-local-admin --config /chemin/server.json \
  --user-id IDENTIFIANT_INTERNE --quiescent --input-file /chemin/prive/recuperation.json
```

Le JSON contient uniquement `password`. Utiliser un fichier 0600 dans un
répertoire 0700 de l'opérateur, ou `--input-stdin`. Ne pas placer le mot de passe
dans l'historique shell, un argument, un journal ou un reçu. Le prochain login
impose son remplacement. Cette opération n'active pas le mode local si le serveur
est en SSO ; appliquer séparément une transition explicite si nécessaire.

## Changer de mode d'identité

Les comptes produit, affectations, conversations, connaissances et comptes
natifs restent attachés au même `user_id`. Une migration d'authentification ne
renomme aucune de ces clés. Sauvegarder l'état complet et la configuration,
arrêter les écrivains, puis appliquer les migrations publiées avant la préparation.

Pour passer à OIDC, préparer la configuration cible et une liste JSON de mappings
explicites `{user_id, issuer, subject}` dans un fichier privé. Les sujets attendus
proviennent de l'IdP vérifié. `map-sso-identity --user-id ... --issuer ... --subject
... --config ... --quiescent` permet aussi d'enregistrer un lien à la fois.
La collision d'un sujet déjà lié à un autre compte est refusée.
Pour revenir au local, préparer les credentials des identités conservées avec
`prepare-local-accounts` ; ne pas créer de nouvelles identités pour les mêmes personnes.

```sh
harness-product validate-identity-transition --config /chemin/cible.json \
  --mode oidc --identity-map /chemin/prive/mappings.json
```

Cette validation vérifie l'état et la présence d'un administrateur accessible
avec la méthode cible ; elle ne contacte pas l'IdP et ne prouve pas sa connexion.
Restaurer d'abord la sauvegarde dans une instance isolée, préparer le mode cible
et tester le vrai login administrateur, les utilisateurs, les refus et la
récupération. Conserver le résultat de cette recette sans secrets. Après cette
recette, activer sur l'état arrêté :

```sh
harness-product activate-identity-mode --config /chemin/cible.json \
  --mode oidc --identity-map /chemin/prive/mappings.json \
  --quiescent --confirm-tested-login
```

L'activation revérifie les préconditions et révoque les sessions de connexion.
Redémarrer toutes les API avec la configuration cible cohérente. Pour `local`,
utiliser `--mode local` sans mapping OIDC. Un fichier serveur qui annonce un
mode différent de l'état admis est refusé ; aucune bascule ou récupération
implicite ne suit une indisponibilité IdP. Un retour nécessite sa propre
validation et activation. Ne pas restaurer une ancienne sauvegarde sur un état
ayant reçu de nouvelles écritures.

## Reprise des connaissances historiques

Sauvegarder, arrêter les API/workers et appliquer `migrate-state` avant la reprise.
Pour chaque espace, inventorier les anciennes annotations et relations sans appel
source ou modèle :

```sh
harness-product knowledge-inventory --config /chemin/server.json \
  --workspace-id business --operator-id OPERATEUR
```

Examiner l'inventaire, les sources, auteurs et définitions complètes. Préparer les
mappings JSON d'anciennes identités vers les identités actuelles et, si nécessaire,
des alias sources. Fournir uniquement les références de reçus exacts vérifiés dans
le registre du runtime :

```sh
harness-product migrate-knowledge --config /chemin/server.json \
  --workspace-id business --operator-id OPERATEUR --quiescent \
  --idempotency-key CLE_DE_REPRISE_STABLE \
  --identity-map /chemin/identites.json --source-map /chemin/sources.json \
  --acceptance-receipts /chemin/accords-exacts.json
```

Les trois fichiers sont optionnels selon l'inventaire. Une référence d'accord
associe une entrée historique à `call_id` et `actor_id` ; le serveur compare le
contenu, la portée et l'autorisation conservés. Un libellé « confirmé » ne suffit
pas. Sans preuve recevable, l'objet reste historique, consultable pour revue et
non exploitable ; aucune certification steward n'est créée.

Conserver le reçu et la même clé pour rejouer exactement une tentative. Le résultat
`cutover_ready=false` produit un code de sortie 2 : les éléments non repris doivent
être traités et validés avant bascule, sans les masquer en succès. Comparer les
versions, définitions et empreintes avant de rouvrir le service. Après restauration,
les objets historiques suivent la même règle ; les anciens accords ne sont pas
réutilisés implicitement.

## Sauvegarde

### Réparer une audience KM vide

Une ancienne version certifiée peut avoir une politique vide. Cette situation
ne justifie pas d’ouvrir tout le KM. Préparer un fichier JSON contenant uniquement
les objets approuvés, avec leurs `id`, `version_id`, `state_revision` exacts et
la politique choisie :

```json
{
  "targets": [{"id": "IDENTIFIANT_OBJET", "version_id": "IDENTIFIANT_VERSION", "state_revision": 3}],
  "policy": {"consult": ["*"], "exploit": ["*"]}
}
```

Les identifiants réels sont des chaînes hexadécimales de 32 caractères ; le plan
admet au plus 100 objets distincts. Les deux audiences initiales doivent être
vides et la cible doit être la version actuellement certifiée. `*` reste borné
aux membres autorisés de l’espace et à leurs sources. Cette commande est hors
ligne : terminer les tâches puis arrêter les API et workers avant l’aperçu
également, car SQLite exige la propriété exclusive de son état. Inspecter le
plan sans modifier les connaissances, avec le `user_id` interne d’un compte
existant disposant de `knowledge.review` et `knowledge.policy.manage` :

```sh
harness-product repair-knowledge-audiences \
  --config /chemin/server.json --workspace-id ESPACE \
  --actor-user-id IDENTITE --plan /chemin/plan.json
```

Depuis le dépôt source, préfixer par `uv run`. Pour appliquer, reprendre avec `--apply
--quiescent --backup-output /chemin/nouvelle-sauvegarde --idempotency-key CLE`.
La sauvegarde complète précède les mutations. Chaque objet utilise la commande
de politique existante, sa transaction et son contrôle de révision. Le lot
multi-objet est reprenable, pas atomique : en cas d’interruption partielle,
conserver le même plan et la même clé avec une nouvelle destination de sauvegarde.
Ajouter aussi cette clé à l’aperçu de reprise pour reconnaître les cibles déjà
traitées. Une reprise intégralement appliquée retourne `already_applied`, sans
nouvelle sauvegarde ni écriture. Pour PostgreSQL, `pg_dump` doit être disponible ;
`--binary-dir` permet de préciser son répertoire.
Une modification concurrente exige un nouveau plan. Aucun contenu, certification,
compte, conversation ni audience non vide n’est remplacé.

Le modèle d’audience des futures connaissances est une décision distincte :
le serveur expose `PUT /api/v1/admin/workspaces/{workspace_id}/knowledge-policy`,
relié à `KnowledgeService.set_workspace_policy()` avec les permissions, révisions
attendues et la clé d’idempotence de cette commande. La réparation ne modifie
jamais ce modèle implicitement.
Voir le [cycle KM](../FUNCTIONNALS/KNOWLEDGE.md) et les
[contrôles de recette](RECETTE.md).

Arrêter les écrivains et vérifier l'absence de travail actif avant de déclarer une
sauvegarde cohérente entre bases. Préparer une destination neuve et protégée :

```sh
harness-product backup --config /chemin/server.json \
  --output /chemin/sauvegarde-neuve --quiescent
```

Avec `--config`, SQLite et PostgreSQL produisent une archive complète v4 : toutes
les autorités produit et espaces, les originaux déposés, les sorties publiées,
les marqueurs de volumes et les fichiers privés des conversations. Les espaces
créés dans l’administration, même inactifs, conservent leurs bases, configuration
générée, manifeste et documents communs. Les racines publiques et documentaires
statiques situées dans l’état produit sont aussi incluses.
Les empreintes sont vérifiées ; une publication inachevée bloque la sauvegarde.
Le rôle opérateur doit pouvoir exporter les tables protégées par RLS. `pg_dump`
et `pg_restore` doivent être installés ; préciser `--binary-dir` si nécessaire.

SQLite inclut le WAL via son API ; une copie brute d’un fichier ouvert ne suffit
pas. `--state` reste une archive des bases gérées d’une seule racine, destinée à
l’inspection. Elle n’inclut pas tous les fichiers du produit et ne remplace pas
`backup --config` ; les anciennes archives ne sont pas requalifiées en v4.

Les hooks des clients natifs ont un journal de transport local distinct de
l'état métier PostgreSQL : `.harness/clients/hooks.sqlite3`, ou le répertoire
privé désigné par `HARNESS_CLIENT_STATE_DIR`. Inclure ces journaux dans la
sauvegarde du poste/hôte natif, en arrêtant ses hooks pendant la copie. Ils ne
contiennent pas les connaissances ou preuves du serveur. Un ancien journal
externe s'adopte explicitement avec le Python du runtime installé :

```sh
python -m harness.persistence migrate-local --source /chemin/hooks.sqlite3 \
  --logical-name clients/hooks.sqlite3
```

Sauvegarder le journal avant cette commande. Un nouveau journal s'initialise au
premier hook ; un ancien journal incompatible reste refusé sans modification.

Configuration serveur et modèles opérateur statiques, clés de chiffrement,
credentials natifs et documents communs externes ont leur propre plan de conservation. Les comptes produit, hashes de mots de passe, liens SSO et autorisations
d'administration des identités appartiennent à l'état produit sauvegardé. Ils sont
sensibles même sans mot de passe en clair. Les sessions de connexion éphémères
ne sont pas restaurées. Protéger sauvegardes, chiffrement et rétention selon la
politique du client. Une sauvegarde contient des données métier sensibles.

## Restauration

Pour une archive complète SQLite ou PostgreSQL, préparer une configuration cible
avec les modèles opérateur d’origine et des chemins privés neufs. En PostgreSQL,
la base ou les namespaces cibles doivent être absents ; en SQLite, toutes les bases
cibles doivent être absentes. Puis restaurer :

```sh
harness-product restore-state --config /chemin/cible.json \
  --backup /chemin/sauvegarde-neuve
```

Le contrôle couvre empreintes, inventaire et identité des autorités, ainsi que les
droits applicatifs et RLS en PostgreSQL. Les volumes
privés retrouvent leurs marqueurs et octets sans écraser des fichiers différents.
Les travaux en attente ou en cours restent interrompus, les checkpoints incertains
ne sont pas rejoués et les accords en attente sont retirés. Reconnecter les comptes
natifs ; aucune credential SDK ni clé de chiffrement n’est incluse. Les chemins
privés générés des espaces sont relocalisés sous la nouvelle racine produit ;
leurs identités et références aux sources restent conservées. Les sources externes
ne sont ni copiées ni réparées implicitement.

Une restauration incomplète laisse `.harness-restore-in-progress` dans la racine
produit et bloque le démarrage. Conserver ce reçu et diagnostiquer l’échec ; une
reprise doit utiliser la même archive vérifiée. Ne pas supprimer le reçu pour
forcer le démarrage d’un état partiel.

Les sauvegardes comprennent les révisions de schéma. Restaurer avec la version
compatible, vérifier l'état puis appliquer explicitement les migrations requises.
Une sauvegarde ancienne ne doit jamais écraser des écritures faites depuis sa
création.

Pour une ancienne archive SQLite de bases seules, restaurer dans un répertoire
d’inspection :

```sh
harness-product restore --backup /chemin/sauvegarde-neuve \
  --target /chemin/restauration-neuve
```

Restaurer d'abord dans un espace neuf pour inspection. Contrôler conversations,
connaissances, relations et preuves avant remise en service. Ne pas écraser la KM
active ou des connaissances récentes pour revenir à un ancien binaire. Tester
régulièrement cette procédure ; l'existence d'une sauvegarde ne prouve pas sa restauration.

Un SDK orphelin doit d’abord être arrêté sur son hôte. Après cette vérification :

```sh
harness-product clear-native-quarantine --config /chemin/server.json \
  --account-scope PERIMETRE --operator-id OPERATEUR --confirm-host-cleanup
```

Cette commande ne tue aucun processus distant et ne reconnecte pas le compte.

## Remise à zéro explicite du KM local

Pour une autorité SQLite dédiée, arrêter les writers et fournir une destination
de sauvegarde neuve. Cette maintenance n’est exposée à aucun modèle :

```sh
harness-product reset-knowledge --config /chemin/server.json \
  --workspace-id ESPACE --operator-id OPERATEUR --idempotency-key OPERATION_UNIQUE \
  --backup-output /chemin/sauvegarde-km-neuve --quiescent --confirm-reset-knowledge
```

Elle vide les annotations et relations métier, leurs versions et vérifications.
Conversations, comptes, droits, politique d’espace, catalogue et relations techniques
observées restent conservés. Elle refuse PostgreSQL, un serveur actif, une autorité
physique ambiguë ou des historiques dépendant du KM : retirer leur autorité pourrait
élargir leurs possibilités de partage. Aucun import historique ne suit le reset.

Les anciennes bases internes supplémentaires exigent une adoption explicite avec
`--legacy-database CHEMIN_RELATIF`. Le manifeste `knowledge-reset-extra/manifest.json`
indique leurs sauvegardes ; elles nécessitent une restauration opérateur distincte
de `restore-state`. En cas d’interruption, conserver le marqueur de récupération,
le journal et la sauvegarde, puis diagnostiquer avant tout redémarrage.

Si le journal indique `failed_requires_review`, une reprise opérateur peut prouver
que toutes les autorités sont revenues à leur état sauvegardé : schémas, lignes,
intégrité, inventaire complet et empreintes des sauvegardes. Elle ne restaure ni
ne modifie les données. Toute différence conserve le verrou.

```sh
harness-product recover-knowledge-reset --config /chemin/server.json \
  --workspace-id ESPACE --operator-id OPERATEUR --idempotency-key OPERATION_EN_ECHEC \
  --quiescent --confirm-verified-rollback
```

Un reçu ancien sans empreintes exige les deux SHA-256 de manifestes revus par
l’opérateur (`--reviewed-backup-manifest-sha256` et
`--reviewed-extra-manifest-sha256`). Un reçu partiellement renseigné est refusé.
Après une reprise réussie, relancer le reset avec une clé et une sauvegarde neuves.
Les événements techniques et leurs références sont conservés pour l’audit.
Si la clé initiale est perdue, `--journal-id SHA256` peut désigner le nom exact du
reçu inscrit dans le verrou, à la place de `--idempotency-key`. Les mêmes contrôles
s’appliquent ; aucun chemin de reçu arbitraire n’est accepté.

Pour repartir avec une liste de conversations vide dans le même espace SQLite,
utiliser le script livré avec le produit. L'aperçu est en lecture seule.

```sh
bash reboot-harness.bsh --config /chemin/server.json --workspace ESPACE
# Après arrêt du backend
bash reboot-harness.bsh --config /chemin/server.json --workspace ESPACE \
  --apply --operator OPERATEUR --key OPERATION_UNIQUE --backup /chemin/sauvegarde-neuve
```

Les conversations de cet espace sont retirées de l'interface. Leur historique
et leurs pièces restent dans la sauvegarde et dans le registre d'audit. Les
annotations et jointures métier sont remises à zéro dans la même transaction.
Ajouter `--start /chemin/lanceur` pour relancer le backend après succès.

## Mise à jour et retrait

Préparer la nouvelle release à côté de l'ancienne, vérifier sa signature et les
contrats client/serveur/état. Recetter sur une copie isolée, arrêter les écritures,
sauvegarder, puis activer et contrôler le démarrage. Un changement de schéma exige
une migration examinée. Le retour à l'ancien binaire exige la compatibilité en
lecture **et écriture** avec l'état courant.

Distribuer le client bureau par le canal IT retenu ; le canal de mise à jour T3
n'est pas utilisé. Préserver ou redéployer le profil d'adresse du backend. La
désinstallation du client ne purge ni les données ni les comptes du serveur.
Révocation, suppression d'état et retrait des accès source sont des opérations
distinctes, à autoriser explicitement.

Voir [déploiement](DEPLOY.md), [accès](ACCESS.md) et [recette](RECETTE.md).

## Stockage des résultats

Dans le `harness.toml` de chaque espace :

```toml
[harness.result_storage]
inline_max_bytes = 1000000
stored_max_bytes = 67108864
```

Ces valeurs séparent la représentation immédiate du reçu complet (64 Mio par
défaut ; plafond configurable 128 Mio). La fenêtre en tokens est contrôlée
séparément. Les revues méthodologiques complètes partagent le plafond du reçu
stocké : toutes les opérations conservées restent disponibles pour leur examen. La livraison au modèle contient une vue bornée et
des références permettant la relecture autorisée sans réexécuter la source.
Si `harness_read_result` refuse une projection avec `result_field_unavailable`,
son `next_action` propose une lecture sans projection de champs, dans le même
chemin. Il conserve `evidence_id` et `view_sha256` lorsqu'ils ont été fournis ;
les droits sont vérifiés à nouveau. Suivre cette action pour observer les champs
réels, sans changer de preuve ni relancer une analyse source.
Les actions backend préparées dans un appel déjà admis ne réservent pas une
seconde fois la même place de contexte ; leurs reçus restent individuels.
Prévoir le disque pour les résultats et leurs preuves, surveiller les
erreurs `result_storage_limit` et conserver le journal dans les sauvegardes.
La migration `0006_module_synergy` ajoute les pages de graphes et les reçus de
restitution ; elle conserve les anciennes lignes et refuse les anciens writers.

Les délégations nécessitent au moins deux places dans le pool modèle, ainsi que
les limites de concurrence utilisateur et serveur correspondantes. Un pool d'une
seule place accepte les analyses principales et refuse une délégation avant de
la mettre en attente. Les comptes natifs conservent leur répertoire d'identité ;
les profils et journaux des lecteurs délégués sont isolés par session.

## Archivage des versions et diagnostics

Archiver dans un répertoire privé extérieur au dépôt et aux états actifs. Avant
tout déplacement, relever les processus, leurs chemins exécutés et les pointeurs
de sélection : `current-product.json`, `runtime/current.json`, le marqueur
d’installation et, pour la démonstration, `.data-explorer-demo.json` et ses scripts.
Une ancienne date ou un ancien numéro de version ne prouve pas qu’un dossier est
inutilisé : un runtime courant peut encore en dépendre.

Conserver dans l’archive un inventaire des chemins d’origine, la taille et les
empreintes des fichiers, ainsi que les liens et permissions nécessaires à une
restauration. Vérifier les octets après copie avant de retirer la source. Ne pas
archiver séparément un fichier SQLite ouvert, son WAL ou un volume partagé actif.
La rétention des sauvegardes relève de la politique opérateur ; déplacer une
ancienne sauvegarde ne constitue pas une nouvelle sauvegarde cohérente.

Les configurations, secrets et diagnostics privés ne deviennent pas des exemples
ou des preuves publiques. Après archivage, vérifier les pointeurs, le lancement du
client, la readiness et la conservation des comptes et espaces. Une remise à zéro
n’est jamais une étape implicite de l’archivage.
