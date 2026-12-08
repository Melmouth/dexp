# Data Explorer — Groupe Alizé

[Produit](../README.md) · [Questions métier](DEMO.md) · [Environnement](environment/README.md) · [Recette produit](../docs/INSTALLATION/RECETTE.md)

L'environnement livre vingt clôtures mensuelles, de mars 2025 à octobre 2026,
sur trois bases PostgreSQL distinctes. Le workspace « Groupe Alizé — Achats »
présente seulement `bronze`, `silver`, `gold` et `etl`.

Cette notice couvre [la première installation](#installer-sur-un-nouveau-poste),
[le démarrage quotidien](#démarrer-une-installation-existante),
[la remise à zéro avant une démo](#préparer-une-démo-vierge) et
[l'arrêt](#arrêter-et-diagnostiquer). Pour un environnement client avec ses propres
sources, utiliser le [guide de déploiement produit](../docs/INSTALLATION/DEPLOY.md).

## Installer sur un nouveau poste

Sur Windows x64, prévoir Git pour Windows, Ubuntu sous WSL2 avec Python 3 et
Docker Desktop en mode conteneurs Linux avec l’intégration Ubuntu active.
Un Docker Engine Linux accessible à l’utilisateur Ubuntu convient également.
Docker héberge les trois bases et l’ETL. Le backend installé sous Ubuntu sert
l’interface web, et le client Electron s’exécute sous Windows.

Dans PowerShell, pour une première installation depuis GitHub :

```powershell
git clone https://github.com/Melmouth/dexp.git
cd dexp
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\DEMO\install-from-git.ps1 -Qualification
```

Pour mettre à jour le même poste, fermer le client et terminer les analyses,
puis exécuter depuis le clone :

```powershell
git pull --ff-only
if ($LASTEXITCODE -eq 0) {
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\DEMO\install-from-git.ps1 -Qualification
}
```

Le script récupère le ZIP associé à cette révision et vérifie son SHA-256 avant
extraction. Pour installer hors ligne, ajouter `-Archive C:\livraison\data-explorer-demo-windows-x64.zip`
après avoir transféré le clone et le ZIP correspondant. La distribution GitHub
est un paquet de qualification. Pour une distribution éditeur signée, décompresser
le paquet et lancer depuis sa racine :

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -PublicKey C:\cles\editeur-public.pem
```

Le client attend la revalidation des quatre catalogues. La progression affiche
`0/4` à `4/4` ; cette admission attend au plus quinze minutes et refuse
l'ouverture si les preuves restent absentes, anciennes ou incohérentes.
`-NoDesktop` installe le serveur sans ouvrir le client. Le client portable livré est
copié et vérifié dans un répertoire Windows dédié ; `-DesktopExecutable` peut
sélectionner explicitement un autre client compatible. Aucun compte natif n'est
copié : connecter le fournisseur avec son parcours officiel, dans le profil
isolé du produit. Sur un poste neuf, le ZIP public exige la configuration opérateur d’un fournisseur avant la première analyse avec un modèle. Voir le [guide des accès](../docs/INSTALLATION/ACCESS.md). Le client bureau existant peut viser le nouveau serveur.

## Comptes de démonstration

La première installation prépare ces comptes avec le mot de passe initial
**1234**, réservé à cette démonstration locale :

| Identifiant | Profils initiaux |
|---|---|
| `admin` | Admin + AI Steward ; administration globale des identités |
| `user1` | User |
| `user2` | User |
| `viewer1` | Viewer, lecture seule |
| `steward` | User + AI Steward |

Se connecter avec un identifiant et son mot de passe. Pour changer de compte,
se déconnecter puis saisir les autres identifiants. Chacun garde ses comptes
modèles privés. Les utilisateurs historiques sont conservés : `user1` reprend
l'identité interne de l'ancien utilisateur et `viewer1` celle de l'ancien lecteur.
L'administrateur garde son identité, ses conversations et ses comptes natifs.

Les logins, mots de passe, suspensions et droits modifiés sont conservés au
redémarrage, à la réinstallation et au reset des conversations/KM. Le bootstrap
n'est pas une commande de réinitialisation. La récupération d'un administrateur
suit le [parcours opérateur](../docs/INSTALLATION/OPERATIONS.md#récupérer-un-administrateur-local).
Ces comptes et ce mot de passe ne sont jamais créés dans une installation client.

## Dépôt source et installation

| Emplacement | Usage |
|---|---|
| `DEMO/` dans le dépôt | Sources de l'installateur et des scripts, utilisées pour construire la distribution. |
| Distribution décompressée | Point d'entrée pour installer ou mettre à jour une version livrée. |
| `~/.local/share/data-explorer-demo/` | Installation effective : lanceurs, configuration privée, état, sauvegardes et versions déployées. |

Pour exploiter une démo déjà installée, utiliser **les scripts de l'installation**.
Ils fixent le répertoire de l'instance, la distribution et l'interpréteur Python
installés. Les scripts du dépôt utilisent le gestionnaire du checkout ; les lancer
contre l'état installé pourrait mélanger versions source et déployée. Modifier le
dépôt ne met pas à jour le serveur utilisé par le raccourci bureau : il faut livrer
et installer la nouvelle distribution.

Les commandes ci-dessous utilisent le répertoire d'installation par défaut.
Si une autre destination a été choisie, remplacer le chemin du `cd` par celle-ci.
Elles s'exécutent dans **Ubuntu/WSL**, après démarrage de Docker Desktop avec son
intégration Ubuntu active.

## Démarrer une installation existante

Pour reprendre sans effacer le travail :

```bash
cd ~/.local/share/data-explorer-demo
./start.bsh && ./health.bsh
```

Le démarrage remet en route les bases Bronze, Silver et Gold, le service ETL/dbt
et le backend, puis vérifie le pipeline et les catalogues. Les vingt cycles déjà
initialisés ne sont pas rejoués. Le dernier contrôle doit indiquer :

```text
status: running
product_ready: true
pipeline_ready: true
catalog_ready: true
```

Le raccourci **Data Explorer (demo)** du bureau démarre également les services et ouvre Electron après les contrôles. L'adresse
`backend_url` retournée par le contrôle est celle de cette instance ; l'interface
web se trouve à cette adresse suivie de `/console/`. Ces contrôles vérifient les
services et catalogues, sans tester un compte modèle par un appel payant.

## Préparer une démo vierge

Laisser terminer les analyses en cours, puis fermer la fenêtre Data Explorer.
Le reset interrompt le backend : il doit être réalisé avant la démo.

```bash
cd ~/.local/share/data-explorer-demo
./start.bsh && ./reset-conversations.bsh --apply && ./health.bsh
```

La remise à zéro sauvegarde l'état sous `backups/reset-*`, vide les conversations,
annotations et relations KM, puis redémarre le backend. Les trois bases métier,
les vingt cycles, les comptes produit et leurs mots de passe/droits, les comptes
natifs et les documents partagés sont conservés.
Les pièces jointes propres à une conversation retirée ne constituent pas des
documents partagés : ne pas compter sur leur accès depuis cette conversation
après le reset. Aucune réinstallation ni reconstruction des bases n'est nécessaire.

Pour voir le périmètre sans rien effacer, exécuter `./reset-conversations.bsh`
sans `--apply`. Les `&&` empêchent de poursuivre si une étape échoue. Rouvrir le
raccourci seulement après le contrôle de santé réussi décrit ci-dessus.

## Arrêter et diagnostiquer

```bash
cd ~/.local/share/data-explorer-demo
./stop.bsh
```

L'arrêt conserve les volumes et le travail enregistré. Fermer seulement la
fenêtre du client laisse le serveur actif. En cas de démarrage incomplet,
utiliser `./status.bsh` pour lire l'état et `./health.bsh` pour vérifier à nouveau
les critères. `initializing_catalog` signifie que l'admission des catalogues
n'est pas terminée. Vérifier Docker Desktop et consulter le journal privé
`diagnostics/backend.log` si l'état reste indisponible ; un reset n'est pas un
traitement générique des erreurs de démarrage.

## Réinstallation et options opérateur

Une installation répétée conserve les identités, les ports et les comptes.
Avant migration d'un état existant, elle produit une sauvegarde complète sous
`backups/identity-upgrade-*`, puis migre explicitement le schéma et vérifie le
bootstrap idempotent. Une sauvegarde ou migration échouée bloque cette reprise.
Le démarrage quotidien ne migre pas et ne réinitialise aucun compte.
`install.py rollback --root
<installation>` réactive les pointeurs de la précédente version admise sans
modifier les bases ; il refuse avant d’arrêter le serveur lorsqu’aucune version
précédente n’existe ou que sa révision Alembic diffère de celle des données.
Après une migration incompatible avec l’ancien runtime, restaurer la sauvegarde
vérifiée avec le runtime correspondant selon les [opérations](../docs/INSTALLATION/OPERATIONS.md).

Pour une qualification Linux explicite, les mêmes opérations sont disponibles
par `python3 install.py install --qualification --root <répertoire-neuf>`.
Un moteur Docker Linux est suffisant pour cette recette ; ce résultat ne prouve
pas à lui seul le parcours Windows/Docker Desktop. L'installateur ne désinstalle
ni ne reconfigure Docker, WSL ou un autre produit.

Les secrets sont créés dans le répertoire privé de l'installation, hors de la
distribution. Le produit reçoit seulement les trois DSN lecteurs et les deux
fichiers de métadonnées publiées. Le code ETL, son état de contrôle et ses
identifiants opérateur restent dans l'environnement de déploiement privé.

Sur un poste déjà utilisé, la reprise d'un compte natif est une action opérateur
explicite, avant le premier catalogue de cette installation :

```bash
python3 install.py install --qualification --source-providers /chemin/providers.json \
  --account-id IDENTIFIANT_EXACT --apply
```

Cette reprise conserve `atelier-achats` et l'identité locale. Les chemins
réellement employés figurent dans `.data-explorer-demo.json` : configuration
serveur dans le répertoire du profil existant, nouvel état sous
`deployments/<instance>/`, même répertoire natif privé. Elle ne copie aucun
fichier d'authentification et refuse un autre utilisateur ou un état métier
déjà initialisé. Ne pas exécuter simultanément deux tours natifs sur l'ancien
et le nouveau serveur. Le reset utilise toujours ces chemins effectifs et
préserve les comptes et documents partagés.

Les diagnostics de démarrage restent privés dans `diagnostics/backend.log`
(mode 0600, valeurs de connexion masquées). Ils ne sont pas exposés au modèle
ni inclus dans les rapports publics. Le runtime produit et les deux images Docker sont installés depuis les
artefacts hors ligne livrés. Une distribution de développement construite sans
`--include-images` exige les téléchargements Docker et ETL vérifiés par empreinte.

La distribution complète embarque les deux images Linux amd64 (PostgreSQL et
ETL), leurs identifiants exacts et leurs empreintes. Docker Engine 29 minimum et
Docker Compose 2.40 minimum sont requis. Les images sont chargées sous des noms
privés liés à leur contenu ; les images et volumes d'autres projets ne sont pas
remplacés. Aucune base construite, aucun compte et aucune authentification
native ne sont embarqués. Les trois bases sont créées dans leurs volumes dédiés
et les vingt cycles sont calculés à la première installation.
