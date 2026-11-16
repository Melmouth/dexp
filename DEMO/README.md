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

Sur Windows, installer préalablement WSL2 avec Ubuntu et Docker Desktop avec
son intégration Ubuntu. Terminer tout redémarrage demandé par ces logiciels.
Décompresser la distribution reçue, puis lancer depuis PowerShell :

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\install.ps1 -PublicKey C:\cles\editeur-public.pem
```

Une distribution de recette non signée exige explicitement `-Qualification`.
Le client attend la revalidation des quatre catalogues. La progression affiche
`0/4` à `4/4` ; cette admission attend au plus quinze minutes et refuse
l'ouverture si les preuves restent absentes, anciennes ou incohérentes.
`-NoDesktop` installe le serveur sans ouvrir le client. Le client portable livré est
copié et vérifié dans un répertoire Windows dédié ; `-DesktopExecutable` peut
sélectionner explicitement un autre client compatible. Aucun compte natif n'est
copié : connecter le fournisseur avec son parcours officiel, dans le profil
isolé du produit. Le client bureau existant peut viser le nouveau serveur.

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

Ouvrir ensuite le raccourci **Data Explorer** installé sur le bureau. L'adresse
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
les vingt cycles, les comptes natifs et les documents partagés sont conservés.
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
`install.py rollback --root
<installation>` réactive les pointeurs de la précédente version admise sans
modifier les bases ; il refuse lorsqu'aucune version précédente n'existe.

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
