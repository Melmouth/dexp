# Data Explorer

Data Explorer organise le travail d'un agent de Data Analyse : comprendre une
question métier, retrouver les données, expliquer leur construction, vérifier
les hypothèses utiles sur les données et livrer une conclusion réutilisable.

Le modèle interprète la demande et formule l'analyse. Les outils lui apportent
le catalogue, le lignage, les définitions de relations et les mesures. Le backend
conserve les observations, prépare les contrôles ciblés, suit un plan borné à la
demande et permet de comparer puis proposer des connaissances durables. Cette
méthode est implémentée dans les services ; elle ne repose pas uniquement sur
une consigne demandant au modèle d'être rigoureux.

Le backend porte les droits, les conversations, les connaissances et les preuves.
Les interfaces web et bureau partagent ses services. Les fournisseurs de modèles
et les applications sources se raccordent par des adaptateurs distincts ; les
règles d’un client restent dans sa configuration et ses connecteurs.

## Comprendre ce que le harnais apporte

Une requête qui réussit ne suffit pas à établir une conclusion métier : elle peut
utiliser une mauvaise population, une relation incomplète ou un historique mal
interprété. Data Explorer relie les étapes qui permettent de vérifier ces choix.

| Besoin | Mécanisme concret |
|---|---|
| Trouver les bonnes données | Les connecteurs normalisent objets, transformations et dépendances dans un catalogue et un graphe communs. |
| Vérifier un rapprochement | Une relation conserve clés, filtres, conditions temporelles et grain ; les outils mesurent ses effets sur la population retenue. |
| Distinguer constat et supposition | Les résultats produisent des observations typées ; la revue suit les contrôles applicables et les assertions peuvent être confrontées aux faits enregistrés. |
| Expliquer d'où vient un résultat | Appels, résultats, preuves et limites sont reliés dans le journal serveur ; le résultat conservé reste distinct de son aperçu destiné au modèle. |
| Réutiliser ce qui a été appris | Les propositions sont comparées au KM, puis soumises à acceptation et certification ; leur exploitation dépend des versions et des droits. |
| Répondre sans exploration infinie | Le plan sépare travail nécessaire et opportunités facultatives ; le serveur exécute les suites préparées et fige le périmètre de composition. |

La [présentation technico-fonctionnelle](docs/INTRODUCTION/README.md) explique ce
parcours sur un exemple et distingue garanties techniques, assistance analytique
et décisions humaines. Le produit réduit des classes d'erreurs identifiées ;
il ne certifie pas automatiquement tout raisonnement ou texte libre du modèle.

## Architecture

```mermaid
flowchart TB
    UI["Interface métier<br/>Web et bureau"] -->|"HTTPS · REST et événements"| BACK["Backend produit<br/>Identité · conversations · orchestration"]
    BACK <--> WORK["Workers modèles<br/>Natif Codex/Claude · API directes ou LiteLLM"]
    WORK -->|"Appels d’outils"| MCP["MCP unique<br/>Capacités nommées"]
    MCP --> CORE["Runtime commun<br/>Permissions · idempotence · preuves"]
    CORE --> SERVICES["Services métier<br/>Analyse · lignage · KM · documents"]
    SERVICES --> CONNECT["Connecteurs backend<br/>Métadonnées · transformations · mesures"]
    CONNECT <--> SOURCES["Sources du client<br/>Bases · intégration · modèles sémantiques · exports de métadonnées"]
    BACK <--> STATE["État persistant du produit"]
    CORE <--> STATE
    SERVICES <--> STATE
```

Les connecteurs traduisent les signaux des sources vers les contrats communs du
graphe et de l’analyse. Le modèle utilise les outils du MCP ; il ne reçoit pas
les secrets des sources. Les contrôles préparés par le backend passent par les
mêmes autorisations et reçus d’exécution. Une proposition KM ne vaut ni
acceptation humaine ni certification.

Deux diagrammes détaillent le fonctionnement : le
[flux de bout en bout](docs/ARCHITECTURE/EXECUTION.md), de la question à la réponse
publiée, et la [boucle d'investigation outillée](docs/ARCHITECTURE/INVESTIGATION_OUTILLEE.md),
avec ses preuves, ses contrôles préparés et sa capitalisation.

L’[architecture détaillée](docs/ARCHITECTURE/README.md) décrit les communications,
les limites d’autorité et les parcours d’erreur. L’[inventaire des scripts et de
leurs dépendances](docs/ARCHITECTURE/COMMUNICATIONS.md) complète ces schémas.

## Utiliser et déployer

| Besoin | Documentation |
|---|---|
| Installer chez un client | [Déploiement](docs/INSTALLATION/DEPLOY.md), [connecteurs](docs/INSTALLATION/CONNECTORS.md), [accès](docs/INSTALLATION/ACCESS.md) |
| Adapter la présentation et le contexte | [Identité client](docs/INSTALLATION/IDENTITY.md) |
| Exploiter et vérifier une installation | [Exploitation](docs/INSTALLATION/OPERATIONS.md), [recette](docs/INSTALLATION/RECETTE.md) |
| Utiliser les conversations et documents | [Usage](docs/FUNCTIONNALS/USAGE.md) |
| Comprendre les outils et la méthode | [Outils](docs/FUNCTIONNALS/TOOLS.md), [orchestrateur](docs/FUNCTIONNALS/ORCHESTRATOR.md) |
| Gérer les annotations et jointures | [Connaissances](docs/FUNCTIONNALS/KNOWLEDGE.md) |
| Interpréter les résultats et leurs limites | [Preuves](docs/FUNCTIONNALS/EVIDENCE.md) |
| Installer, démarrer ou réinitialiser la démonstration | [Notice de démo](DEMO/README.md), [questions métier](DEMO/DEMO.md) |

Le [sommaire documentaire](docs/README.md) relie l’ensemble des guides.
Une qualification locale ne remplace pas la recette des accès, des connecteurs
et des fournisseurs dans l’environnement du client.

## Développer

```bash
make install
make check
```

Ces vérifications n’appellent pas implicitement de modèle payant ni de source
cliente. Les recettes externes sont des commandes opérateur explicites.

| Répertoire | Responsabilité |
|---|---|
| `src/harness/` | Noyau, contrats, services, connecteurs et backend produit |
| [apps/console](apps/console/README.md) | Interface web et bureau ; provenance T3 conservée |
| `product/` | Distribution, installateurs, templates et manifestes |
| `DEMO/` | Environnement de démonstration autonome, séparé du noyau |
| `tests/` et `tools/` | Non-régression, inventaires et qualification |
| `docs/` | Installation, fonctionnement et architecture |

Les identifiants techniques `harness` restent stables pour préserver les
installations et les données. Les migrations publiées et les fixtures de
compatibilité sont immuables. Les règles de contribution sont dans
[AGENTS.md](AGENTS.md) ; les frontières de distribution dans les
[manifestes](product/manifests/README.md).
