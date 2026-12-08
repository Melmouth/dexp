# Déployer le produit

[Documentation](../README.md) · [Connecteurs](CONNECTORS.md) · [Exploitation](OPERATIONS.md) · [Recette](RECETTE.md)

La cible est un backend Linux dédié à l'entreprise, accessible en HTTPS depuis
le client bureau Windows et, si autorisé, le navigateur. Le backend possède les
sessions, connaissances, consentements et accès sources. Fermer un client ne
ferme pas le serveur. Les sources et l'ETL restent exploités par le client.

## Prérequis

- Paquet produit vérifié et clé publique de l'éditeur obtenue par un canal fiable.
- Python 3.11+, `venv`/`ensurepip`, OpenSSL compatible Ed25519 ou `cryptography`.
- PostgreSQL 16 pour le mode partagé, avec rôles de migration et d’application distincts.
- Volumes privés partagés pour les fichiers de conversation et les objets en mode filesystem.
- SQLite reste disponible en mode local, avec un seul processus propriétaire.
- Le paquet verrouille SQLAlchemy, Alembic et leurs dépendances. Ne pas les mettre
  à jour séparément du runtime qualifié.
- DNS/TLS et proxy définis avec l'équipe IT ; comptes locaux ou IdP OIDC et groupes d'accès explicitement choisis.
- Sources et artefacts configurables selon [CONNECTORS.md](CONNECTORS.md).
- Pour le natif : binaire officiel qualifié et compte privé par utilisateur.
- Pour les API : endpoint approuvé, protocole, modèles et références de secrets explicites.

Le manifeste `src/harness/product_manifest.json` fixe les versions et le statut
du produit. Le statut actuel est `engineering_qualification` : une recette locale
ne vaut pas qualification VM/IdP client, signature éditeur ou activation commerciale.
Les reçus du candidat précisent les topologies et parcours réellement testés ;
les reçus doivent correspondre exactement à la version livrée. La VM, l’IdP et le
stockage S3 d’un client restent à qualifier. Utiliser une connexion PostgreSQL directe ou un pool de sessions ;
le pooling par transaction n’est pas qualifié.

## Installer et configurer

Décompresser le paquet dans un répertoire neuf. Depuis ce répertoire :

```sh
python3 install_server.py --prefix /srv/data-harness/install \
  --workspace /srv/data-harness/workspace --public-key /chemin/editeur.pub
```

L'installateur ne démarre aucun service, modèle ou source. Il prépare un runtime
isolé et conserve l'état existant. `--offline --wheelhouse /chemin/roues` exige
toutes les dépendances verrouillées pour la plateforme cible. `--qualification`
autorise explicitement un paquet d'ingénierie non signé pour une recette ; ce
n'est pas une option de contournement pour une livraison de production. Les
préfixes runtime et workspace doivent être disjoints ; ne pas installer l'état
modifiable sous le répertoire des binaires. Pour un stockage privé S3, ajouter
explicitement `--object-storage-s3` et qualifier son endpoint, ses droits et ses
marqueurs de volume ; les dépendances optionnelles ne sont pas installées sinon.

L’installateur ne modifie pas le `PATH`. Dans la suite, `harness-product` et
`harness` désignent les exécutables du runtime installé : le champ `python` de
`<préfixe>/runtime/current.json`, relatif à `<préfixe>/runtime`, indique son
interpréteur. Les deux commandes se trouvent dans le même répertoire `bin`.
Utiliser leurs chemins absolus ou ajouter ce répertoire au `PATH` du compte
opérateur ; ne pas reprendre une commande globale d’une autre installation.

Préparer un espace depuis les connecteurs templates livrés dans
`product/connectors/`, avec `harness-product prepare-workspace`. Les variantes
SQLite, snapshot et combinée fonctionnent sans dbt ni PostgreSQL. La préparation
n'ouvre pas de source et ne crée aucune base client. Les accès explicites et
l'initialisation du catalogue viennent ensuite : voir [CONNECTORS.md](CONNECTORS.md).

Préparer la configuration avec les exemples du dépôt :

| Fichier | Configuration attendue |
|---|---|
| `product/server-config.collaborative.example.json` | PostgreSQL partagé, tenant, rôles, IdP, espaces gérés et volumes privés |
| `product/server-config.example.json` | Variante SQLite locale conservée pour compatibilité |
| `product/workspace.example.toml` | État propre à l'espace, sources, compatibilité et permissions |
| `product/providers.example.json` | Profils natifs, preuves de qualification et comptes privés |
| `product/providers-api.example.json` | Connexions API, protocoles, modèles et références de secrets |
| `product/deployment-contract.json` | Contrat de déploiement et limites de qualification |
| `product/desktop-profile.example.json` | Origine HTTPS approuvée du backend et domaines de liens externes |

Conserver `compatibility=true` pour la famille métier historique et
`authorization.mode="required"`. Dans le serveur, les capacités d'un espace
doivent être incluses dans ses grants ; sa liste de sources doit correspondre
exactement au TOML. Commencer avec les lectures, puis accorder séparément les
écritures et approbations nécessaires. Les espaces dont la visibilité diffère
ont des états distincts.

En PostgreSQL, configurer `persistence.mode`, `dsn_env`, `migration_dsn_env`,
`application_role`, `namespace`, `tenant_id` et `auth_state_key_env`. Les références
ENV ne contiennent aucune valeur secrète. Le rôle applicatif ne possède ni schéma
ni table et ne peut être superutilisateur ou contourner la RLS. Le rôle opérateur
installe les schémas, politiques RLS et droits ; aucune migration implicite au démarrage.

Les API partagent le même état, la même clé de chiffrement et le même tenant.
`execution_role` distingue `api`, `worker` et `combined`. `native_host_id` identifie
le poste serveur qui possède le SDK et ses credentials ; une API ne déplace pas
cette identité. Les fichiers privés doivent retrouver leurs marqueurs d’identité
sur chaque réplique concernée. Les homes natifs restent privés à leur hôte.

Définir `authentication_mode` avant le premier démarrage. En mode `local`,
préparer les comptes et le premier administrateur hors HTTP ; en mode `oidc`,
qualifier l'IdP et ses mappings. Les utilisateurs de démonstration ne sont jamais
créés par l'installateur produit client. Une migration de mode sur un état existant
exige sauvegarde, mappings et validation avant activation ; voir
[Exploitation](OPERATIONS.md#changer-de-mode-didentité).

Remplacer les domaines `.invalid` et configurer les accès selon
[ACCESS.md](ACCESS.md). Définir `static_root` vers le dossier `web` de la release
activée. Adapter marque et vocabulaire avec [IDENTITY.md](IDENTITY.md).

Une préparation de fournisseur n'effectue ni connexion ni inférence et le laisse
désactivé tant que son profil exact n'est pas admis :

```sh
harness-product prepare-provider --provider codex --executable /opt/codex/bin/codex \
  --model MODELE_QUALIFIE --output /srv/data-harness/config/codex-neuf
```

La connexion native suit ensuite le protocole officiel qualifié. Ne pas remplacer
un flux d'abonnement indisponible par des crédits API ou un compte partagé.
Installer le binaire natif dans un répertoire dédié à sa version et à son empreinte.
Qualifier chaque nouvelle version avant de sélectionner son profil ; les mises à
jour de l'installation globale de l'opérateur restent indépendantes du produit.
Lors d’une évolution du catalogue MCP, régénérer le profil qualifié pour la version
serveur : il doit inclure `harness_read_result`. Conserver les comptes existants ;
un ancien profil incomplet est refusé explicitement, sans repli vers un autre accès.

Les deux modes de modèle utilisent le même noyau, les mêmes outils MCP et les
mêmes consentements. Une connexion API est une voie explicite avec sa facturation ;
elle n’utilise pas un quota d’abonnement et ne remplace jamais silencieusement un compte natif.
Pour LiteLLM, préciser `protocol` : `chat_completions` ou `responses` et l’URL
correspondante. Le parcours Luna avec outils et effort exige `responses` ; sa
recette réelle reste distincte des tests locaux et ne doit pas être présumée réussie.

Déclarer les modèles dans `api_connections[].models` ; les alias de routage de la
passerelle restent les identifiants appelés. `model_catalog: "openai"` charge le
catalogue OpenAI livré et versionné ; `models` permet des adaptations explicites.
`available_models` contient la liste effectivement découverte pour ce compte
(`null` : non vérifiée, `[]` : aucun accès). L'interface affiche les modèles
incompatibles ou indisponibles avec leur raison. Les limites, l'effort et le mode
de raisonnement dépendent du modèle et du protocole. Le catalogue est une
configuration serveur partagée par les clients web et bureau.

Renseigner les limites réelles `context_tokens`, `maximum_input_tokens` et
`max_output_tokens` du modèle servi derrière chaque alias. Sans fenêtre déclarée
ou rapportée, le serveur annonce une limite inconnue et ne promet pas de contrôle
complet avant l’appel. Le comptage local reste une estimation sauf tokenizer
qualifié pour ce modèle ; aucune bibliothèque ni vocabulaire n’est téléchargé à
l’exécution. Les mesures du fournisseur sont conservées séparément.

`context_policy` dans la configuration serveur règle les plafonds de livraison
(`max_single_tool_tokens`, défaut 32768 ; `unknown_context_tool_tokens`, 16384),
la réserve de sortie (`output_reserve_tokens`, 4096), la marge
(`safety_margin_tokens`, 2048) et la réserve outils (`tool_response_reserve_tokens`,
32768, réduite au quart du budget d’entrée sur les petites fenêtres). Ce sont des
budgets de contexte, sans limite du nombre d’investigations. Le résultat complet
et sa revue méthodologique restent dans le journal sous le plafond de stockage
configuré ; leur dépassement en contexte conduit à une lecture progressive ou
à un refus explicite si même le minimum utile ne tient pas. Le stockage complet
et la projection en tokens sont deux limites distinctes, décrites dans
[Exploitation](OPERATIONS.md#stockage-des-résultats).

Une passerelle LiteLLM existante peut être utilisée directement. Le paquet livre
aussi un installateur optionnel isolé dans `product/gateway/`, avec dépendances
figées et empreintes vérifiées. Son environnement qualifié est CPython 3.11.15,
Linux x86_64 ; une autre plateforme nécessite sa propre qualification ou une
passerelle externe. Ce composant n'est pas une dépendance du noyau :

```sh
/opt/python-3.11.15/bin/python3 product/gateway/install_gateway.py --prefix /srv/data-harness/litellm
harness-product prepare-gateway --providers /srv/data-harness/config/providers.json \
  --connection-id openai-litellm --python /CHEMIN/RETOURNE/bin/python \
  --output /srv/data-harness/config/gateway \
  --upstream-key-file /srv/data-harness/secrets/openai-api.key
harness-product discover-gateway-models --config /srv/data-harness/config/gateway/gateway.json
```

La préparation ne lit pas la clé OpenAI. La découverte est un `GET /v1/models`
réalisé par le processus isolé de passerelle, sans inférence ; reporter ses
identifiants dans `available_models` et sa date dans `availability_checked_at`.
Seule la passerelle reçoit cette clé. Le backend reçoit sa clé d'accès distincte
par la variable déclarée dans `api_key_env`. Les fichiers privés appartiennent au
compte de service et restent en mode 600, leurs dossiers en 700. Adapter l'exemple
de service systemd livré, puis démarrer explicitement `serve-gateway --config ...`.
La passerelle et le backend sont supervisés séparément. Utiliser un contrôle de
vivacité sans inférence ; certains contrôles de santé LiteLLM appellent les modèles.

## Contrôler puis démarrer

Les commandes suivantes utilisent le runtime installé :

```sh
/srv/data-harness/install/runtime/bin/harness-product doctor \
  --config /srv/data-harness/config/server.json
```

Ce diagnostic ne contacte ni IdP, ni source, ni modèle. Les migrations d'état
utilisent Alembic, pour SQLite comme pour PostgreSQL. Un état neuf SQLite est
initialisé au premier démarrage ; un état existant sans révision doit être adopté
explicitement, après sauvegarde et arrêt de ses écrivains. PostgreSQL exige
également une migration explicite pour une installation neuve :

```sh
harness-product migrate-state --config /srv/data-harness/config/server.json
```

Cette commande couvre le produit et tous les espaces configurés. Elle ne migre
aucune base source. Elle scelle le périmètre des espaces vierges admissibles avant
de créer leurs bases internes. Vérifier `runtime_admission_complete` et le détail
`admissions` : une migration de schémas seule ne rend pas un espace exploitable.
Un état historique sans périmètre vérifié exige toujours une adoption explicite ;
la migration ne l'adopte pas automatiquement.
Le contrat logique reste `state_schema=1` ; la révision
physique Alembic de cette livraison est `0006_module_synergy`. Un schéma inconnu
ou incompatible est refusé. Après migration, ne pas relancer un ancien binaire
écrivain sur cet état.
La migration est séquentielle, sans transaction globale entre les autorités et
les espaces. Après un échec partiel, conserver la sauvegarde et reprendre avec
la même version après correction ; ne pas restaurer une base à chaud.

La reprise des anciennes connaissances est une opération distincte : inventorier
chaque espace avec `knowledge-inventory`, puis appliquer `migrate-knowledge` avec
ses mappings et preuves exactes. Suivre [OPERATIONS.md](OPERATIONS.md) ; une ancienne
validation ne devient jamais une certification steward par migration.

Après accord d’accès, initialiser explicitement les seules métadonnées, serveur arrêté :

```sh
harness-product initialize-catalog --config /srv/data-harness/config/server.json \
  --workspace-id business --confirm-source-access
```

L'initialisation exige `data.write` côté opérateur, ne précharge aucune connaissance
métier et ne démarre aucune source. Une erreur de collecte doit être traitée avant
la recette. Démarrer ensuite le service sous supervision :

```sh
/srv/data-harness/install/runtime/bin/harness-product serve \
  --config /srv/data-harness/config/server.json
```

Le proxy expose `/console`, `/auth` et `/api/v1` en HTTPS. `/internal` et le port
applicatif restent privés. Les exemples `product/ingress.example.conf` et
`product/data-harness.service.example` sont à adapter explicitement par l'opérateur.

## Maintenance des métadonnées

`catalog_refresh` vaut `0` par défaut. L'opérateur peut l'activer dans la
configuration serveur, indépendamment des conversations et des modèles :

```json
{
  "catalog_refresh": {
    "interval_seconds": 5,
    "policies": [{
      "workspace_id": "business",
      "connector": "transformations",
      "interval_seconds": 300,
      "max_age_seconds": 900,
      "max_duration_seconds": 60,
      "delivery_contract": "current_delivery",
      "delivery_location": "/srv/producer/current/manifest.json",
      "delivery_run_results": "/srv/producer/current/run_results.json"
    }]
  }
}
```

Le connecteur doit déjà appartenir à l'espace. Pour une lecture SQL ou API source,
utiliser `auto` sans chemins de livraison. Les chemins de livraison nécessitent un port d'artefact enregistré : les drivers
`dbt`, `snapshot`, `powerbi` et `composite` le fournissent. Seul `dbt` accepte
`delivery_run_results` ; retirer ce paramètre pour les autres drivers.
Pour un miroir plutôt que le head direct du producteur, ajouter `delivery_receipt`
vers son reçu horodaté et lié aux SHA des fichiers. Une lecture du miroir ne
renouvelle pas le contrôle autoritaire ; un reçu absent, incohérent, futur ou
expiré bloque la collecte sans modifier le catalogue précédent.
La cadence, le budget d'exécution et la marge de polling doivent tenir ensemble
dans `max_age_seconds`, sinon la configuration est refusée.

Seuls les rôles `worker` et `combined` exécutent ces travaux persistants, bornés
et clôturés par une génération de lease. Une API seule n'effectue aucune collecte.
Le worker passe par `catalog.refresh`, sa permission technique et l'idempotence ;
il ne démarre ni base, ETL ou modèle et ne crée pas de conversation. Une collecte
incomplète conserve l'état précédent et la KM. Un résultat de commit incertain
exige une réconciliation avant toute nouvelle collecte.

`GET /api/v1/workspaces/{workspace_id}/catalog-maintenance` expose aux lecteurs
autorisés les travaux de leurs seules sources, la dernière tentative, le dernier
succès confirmé et les horloges du catalogue. Surveiller retards, erreurs et
réconciliations : une maintenance désactivée ou non confirmée ne promet pas une
fraîcheur de quinze minutes. Le contrôle du head et la génération du contenu
restent distincts de la fraîcheur des données, selon [CONNECTORS.md](CONNECTORS.md).

Sur Windows, installer le client puis faire gérer par l'IT le fichier
`resources/harness-backend.json`, ou définir `HARNESS_DESKTOP_PROFILE` vers un profil
administré absolu. Aucun secret ne figure dans ce fichier. Le web utilise la même
origine et `/console/`. Les mises à jour du client sont des installations opérateur.

Terminer par [RECETTE.md](RECETTE.md) avant ouverture aux utilisateurs.

Les sauvegardes, restaurations, mises à jour, journaux et retours de version sont
décrits dans [OPERATIONS.md](OPERATIONS.md).

Pour un déploiement conteneurisé, `product/deployment/prepare_context.py` prépare
un contexte limité au paquet vérifié ; `compose.example.yaml` sépare API, worker
et commandes opérateur. Fournir une image Python de base approuvée, épinglée par
digest. Les bases sources, l'IdP et la passerelle restent des services externes.
Les comptes de migration restent exclusivement dans le profil opérateur.

## Runtime MCP autonome

Pour équiper directement un client Codex ou Claude Code, utiliser l'archive du
runtime et son installateur, distincts du paquet serveur/bureau. Depuis l'archive
extraite :

```sh
python3 install.py --prefix /chemin/runtime --workspace /chemin/espace --client both
```

Le préfixe et le workspace doivent être séparés. Configurer ensuite les sources
dans `harness.toml`, puis lancer `PREFIX/bin/harness --workspace ESPACE doctor`.
Sous Windows, utiliser `python` et `PREFIX\bin\harness.cmd`. Les profils exportent
instructions, agents, hooks et un seul MCP ; ils préservent les fichiers utilisateur
et refusent les conflits. Le choix `--client codex` ou `--client claude` limite
l'export. Ces profils directs épinglent leur runtime : après une mise à jour,
relancer l'installation avec les mêmes `--workspace` et `--client` pour renouveler
les fichiers gérés sans écraser les modifications locales. Les profils des workers
de l'interface métier sont régénérés à chaque tour. Qualifier les permissions
effectives du client selon [ACCESS.md](ACCESS.md).
Ce mode n'installe ni l'interface produit ni un backend entreprise géré.
