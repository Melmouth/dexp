# Environnement achats

[Démonstration](../README.md) · [Questions métier](../DEMO.md) · [Modèle sémantique](semantic/README.md) · [Connecteurs produit](../../docs/INSTALLATION/CONNECTORS.md)

Ce paquet opérateur alimente trois bases PostgreSQL 16 indépendantes : `bronze`,
`silver` et `gold`. Il est séparé du produit Data Explorer. Le démarrage Docker,
les secrets et les ports locaux sont gérés par `DEMO/deployment`.

Le calendrier métier couvre exactement mars 2025 à octobre 2026. La configuration
par défaut utilise la graine 42 et 1 000 commandes mensuelles avec un écart type de
200. Le vingtième cycle est final ; une demande de vingt et unième cycle échoue.

Les cinq API sources exigent un jeton distinct de celui des commandes opérateur.
Leurs pages sont réellement collectées par HTTP et vérifiées avant insertion.
Les transferts entre bases sont des copies SQL contrôlées par leurs empreintes,
puis de véritables builds dbt. Les schémas publics sont `bronze`,
`landing`/`staging`/`silver` et
`integration`/`gold_build`/`pbi_schema`/`exposure_schema` respectivement. Les lecteurs
peuvent vérifier tous ces schémas métier et ne peuvent pas écrire. Le contrôle
SQLite, le générateur, les secrets et les réponses attendues restent privés.

La publication Gold est une transaction SQL unique. Un journal privé durable
permet de terminer une livraison interrompue après le commit, après vérification
de chaque table publiée. Le reçu des métadonnées n’est renouvelé qu’après contrôle
des octets livrés et de la génération SQL ; il expire après 900 secondes. Le
service effectue ce contrôle toutes les 300 secondes. Une erreur conserve un
échec explicite et ne renouvelle pas un reçu invalide.

Avec les variables privées préparées par le déploiement :

```sh
python -m demo_environment bootstrap
python -m demo_environment run --cycles 20
python -m demo_environment status --json
python -m demo_environment audit-visible
python -m demo_environment oracle
```

`run --cycles 20` vise le total de vingt cycles : le rappeler à vingt ne crée
aucune donnée supplémentaire. `reset --confirm` efface uniquement ce nouvel
environnement. Les contrôles, réponses attendues et journaux privés ne doivent
jamais être montés comme sources ou documents du produit. Seuls le bundle métier
et ses documents dédiés sont exposés.

La recette suivante crée son propre cluster temporaire, trois bases et un serveur
HTTP. Elle n’utilise aucun cluster existant ni modèle payant. Elle exige Linux,
les binaires PostgreSQL 16 (`initdb`, `pg_ctl`, `psql`) et un utilisateur non root.
Les binaires doivent être dans `/usr/lib/postgresql/16/bin` ou dans le `PATH`.

Depuis la racine du dépôt, préparer un environnement Python 3.11 dédié dans un
répertoire privé neuf (remplacer `/chemin/venv-recette-env`). Les dépendances dbt
appartiennent à cette recette ; `make install` du produit ne les installe pas.
La préparation ci-dessous télécharge les dépendances verrouillées. Pour une
installation hors ligne, fournir un wheelhouse complet avec `--no-index` et
`--find-links` lors de l’installation pip.

```sh
python3.11 -m venv /chemin/venv-recette-env
/chemin/venv-recette-env/bin/python -m pip install --require-hashes \
  -r DEMO/environment/requirements.lock
PYTHONPATH=DEMO/environment /chemin/venv-recette-env/bin/python -m demo_environment.qualify \
  --run --cycles 20 --repeats 2 --orders 1000 --stddev 200 \
  --check-recovery --output /tmp/data-explorer-environment-report.json
```

Les valeurs métier, identifiants, SQL, transferts et métadonnées analytiques sont
comparés sur les deux replays. Les heures et durées réelles sont conservées dans
les livraisons ; la comparaison les exclut explicitement, car deux exécutions ne
se produisent pas à la même heure. Le rapport énumère ces exclusions. Les tests
de reprise terminent brutalement des sous-processus aux quatre frontières SQL et
fichiers, puis vérifient les données et le refus des reçus périmés.

Les adaptations des sources locales antérieures sont inventoriées dans
[source-provenance.json](source-provenance.json). Les dépendances Python sont verrouillées avec leurs
empreintes dans `requirements.lock` ; leurs licences installées sont conservées
par les distributions Python. Le modèle Power BI natif et son périmètre
d’observation sont décrits dans le [guide du modèle sémantique](semantic/README.md).

Pour reproduire séparément la comparaison des indices, la même recette accepte
`--cycles 7 --repeats 1 --orders 1000 --stddev 200 --benchmark-indexes`.
Elle retire et recrée uniquement les indices du cluster jetable, exécute le même
SQL sur les mêmes entrées, puis compare les résultats avec `EXCEPT ALL` dans les
deux sens et contrôle les types. Elle refuse tout endpoint externe ou existant.
