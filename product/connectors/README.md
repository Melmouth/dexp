# Connecteurs Data Explorer

[Configurer les connecteurs](../../docs/INSTALLATION/CONNECTORS.md) · [Déployer](../../docs/INSTALLATION/DEPLOY.md) · [Architecture](../../docs/ARCHITECTURE/README.md)

Préparer un répertoire neuf depuis le runtime installé :

```sh
harness-product prepare-workspace --template sqlite --source /srv/sources/records.sqlite3 --output /srv/data-harness/config/records
harness-product prepare-workspace --template snapshot --source /srv/exports/graph.json --source-name flow --output /srv/data-harness/config/metadata
harness-product prepare-workspace --template sqlite-snapshot --source /srv/sources/records.sqlite3 --metadata-source /srv/exports/graph.json --source-name data --metadata-source-name flow --output /srv/data-harness/config/combined
```

Le fichier source doit déjà exister. La préparation vérifie sa présence sans lire
ses données ; elle écrit `harness.toml`, un fragment serveur `workspace.json` et
les étapes d'admission. Aucun état métier ni service source n'est créé.
Adapter les alias au producteur : `connector` doit correspondre à l'alias du
snapshot ; ses URI de datasets doivent identifier les sources SQL exactes dans
le template combiné. Un export de métadonnées seul n'offre aucune mesure SQL.

Ajouter le fragment aux `workspaces` du serveur et déclarer ses groupes ou ses
utilisateurs autorisés. Configurer séparément identité d'entreprise et connexions
modèle. Exécuter `doctor`, puis `initialize-catalog --confirm-source-access`,
serveur arrêté. Cette seconde commande collecte les métadonnées avec accord
opérateur ; elle ne démarre aucune source. Les sources et leurs secrets restent
sur le backend ; le modèle utilise seulement le MCP `harness`.

Les artefacts sémantiques et les bundles fermés ont aussi leurs templates :

```sh
harness-product prepare-workspace --template powerbi --source /srv/exports/model.bim --source-name semantic --mapping warehouse mart warehouse --output /srv/data-harness/config/semantic
harness-product prepare-workspace --template composite --source /srv/exports/metadata.bundle.json --source-name flow --output /srv/data-harness/config/composite
```

Le template Power BI n’expose pas le code par défaut (`include_code=false`) ;
activer sa publication dans le TOML après revue des artefacts. Ces templates ne
créent aucune connexion SQL, n’exécutent ni DAX ni ETL et n’accordent aucun droit
source. PostgreSQL et dbt s’ajoutent directement au TOML selon le
[guide des connecteurs](../../docs/INSTALLATION/CONNECTORS.md).

Le driver NiFi livré accepte aussi un export ou une API HTTPS de lecture :

```sh
harness-product prepare-workspace --template nifi-export --source /srv/exports/flow.json --sql-dialect sqlite --source-namespace client/flow/export-scope --output /srv/data-harness/config/flow
harness-product prepare-workspace --template nifi-live --source https://etl.example.invalid/nifi-api --root-group GROUP_ID --sql-dialect sqlite --token-env FLOW_READER_TOKEN --source-namespace client/flow/reader-scope --output /srv/data-harness/config/flow-api
```

Choisir le dialecte réellement présent dans les traitements. `--mapping DATABASE
SCHEMA SOURCE` peut être répété pour rapprocher les identités explicitement connues.
Il ne crée aucune connexion SQL. Le token est un nom de variable privée, jamais
sa valeur ; la préparation ne le lit pas et ne contacte pas l'API. Qualifier les
droits, certificats, version serveur et périmètre avant usage client. Aucun driver
Make n'est livré : traduire un export vers le graphe canonique ou enregistrer du
code backend de confiance.

`trusted_backend.py` illustre cette extension. Il enregistre une factory et ses
ports locaux, puis réutilise les commandes opérateur et le produit. Le TOML ne
charge aucun module, et aucun second MCP n'est ajouté. Un connecteur avec des
chemins relatifs fournit `resolve_settings` pour conserver les mêmes fichiers
lors de la création d'un espace géré. Une extension sans ce port doit utiliser
des paramètres indépendants du répertoire de configuration.

La maintenance planifiée utilise un processus backend neuf. L'extension déclare
`registry.set_collector_factory(ma_factory_de_registre)` après ses enregistrements ;
la fonction doit être importable au niveau du module et reconstruire le même
registre. La référence de factory ne sérialise pas les instances connecteurs ni
leurs secrets. Le collecteur reste un processus backend de confiance et accède
aux secrets par sa configuration et son environnement opérateur, séparés du
worker modèle. Sans cette déclaration, activer la
maintenance est refusé dès la composition, avant de créer un job. L'exemple la
fournit ; utiliser son wrapper pour lancer le serveur.
