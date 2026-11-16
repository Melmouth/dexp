# Architecture de Data Explorer

[Documentation](../README.md) · [Déploiement](../INSTALLATION/DEPLOY.md) · [Fonctionnement](../FUNCTIONNALS/ORCHESTRATOR.md)

Data Explorer compose une interface métier, un serveur qui possède l’état et les
droits, des adaptateurs de modèles et un noyau d’outils. Le modèle orchestre les
capacités publiées par **un seul MCP**. Les connecteurs de sources ne sont pas des
connexions MCP supplémentaires proposées au modèle.

## Deux vues complémentaires du flux

Commencer par ces deux vues, puis utiliser les chapitres de contrat pour suivre
une responsabilité jusque dans ses fonctions et ses transactions.

| Vue | Périmètre | Ce qu'elle permet de suivre |
|---|---|---|
| **[1 · De la question à la réponse publiée](EXECUTION.md)** | Client, serveur produit, modèle, MCP et persistance | Admission HTTP, tâche durable, attribution, contexte, investigation, composition unique et publication SSE. |
| **[2 · Investigation outillée et capitalisation](INVESTIGATION_OUTILLEE.md)** | Intérieur de la boucle MCP et revue analytique | Routage des capacités, observations, actions préparées, bornes de l'investigation, livrables et gouvernance des connaissances. |

La première vue explique **quand** les responsabilités interviennent. La seconde
explique **avec quels outils et quels objets** elles coopèrent. Elles décrivent
le comportement implémenté : les étapes conditionnelles sont signalées et les
branches d'échec restent distinctes du succès. La vue de composants ci-dessous
situe les modules qui portent ces flux.

## Vue de composants

```mermaid
flowchart TB
    UI["Web ou bureau Electron<br/>Présentation et actions utilisateur"]
    HTTP["Serveur produit<br/>REST, SSE, identité, sessions"]
    TURN["Exécution des tâches<br/>Droits, bail, méthodologie"]
    MODEL["Adaptateur de modèle<br/>Codex · Claude · API"]
    MCP["MCP unique privé<br/>Catalogue et contrôle des appels"]
    CORE["Runtime commun<br/>Contrats, permissions, idempotence, preuves"]
    DATA["Sources et graphe<br/>Catalogue, lignage, mesures"]
    KM["Connaissances<br/>Annotations et relations versionnées"]
    DOC["Documents et fichiers<br/>CSV, Excel, Markdown, PDF"]
    STORE[("État et objets privés<br/>SQLite ou PostgreSQL")]
    CONNECT["Connecteurs backend<br/>Signal de chaque source"]
    SOURCES[("Systèmes du client<br/>Bases, ETL, modèles sémantiques")]
    UI -->|"HTTPS : commandes / résultats"| HTTP
    HTTP -->|"Tâche durable"| TURN
    HTTP -->|"SSE : événements autorisés"| UI
    TURN --> MODEL
    MODEL -->|"Appels d’outils"| MCP
    MCP --> CORE
    CORE --> DATA
    CORE --> KM
    CORE --> DOC
    DATA --> CONNECT
    CONNECT --> SOURCES
    TURN --> STORE
    CORE --> STORE
    DATA --> STORE
    KM --> STORE
    DOC --> STORE
```

Le schéma représente des responsabilités, pas obligatoirement des processus
distincts. Le serveur peut réunir API et exécution ou les répartir entre rôles
`api` et `worker`. Chaque worker ouvre son MCP privé local. La passerelle API
éventuelle et les systèmes du client ont leur propre cycle de vie.

## Lire les communications

| Document | Question couverte |
|---|---|
| [Flux de bout en bout — vue 1](EXECUTION.md) | Comment une question devient-elle une tâche, des appels contrôlés puis une réponse publiée ? |
| [Investigation outillée — vue 2](INVESTIGATION_OUTILLEE.md) | Comment les outils, reçus, contrôles préparés, documents et connaissances coopèrent-ils dans un périmètre borné ? |
| [Auditabilité et qualité](AUDITABILITE_QUALITE.md) | Comment le runtime écrit-il une preuve, puis vérifie-t-il son intégrité et une assertion sur ses faits ? |
| [Interfaces](INTERFACES.md) | Qui parle à qui, par quel protocole, avec quelle autorité ? |
| [Sources et graphe](SOURCES.md) | Comment les connecteurs transforment-ils les signaux en objets communs ? |
| [Connaissances et documents](CONNAISSANCES_DOCUMENTS.md) | Comment circulent propositions, validations, fichiers et rendus ? |
| [Persistance](PERSISTENCE.md) | Quels états sont détenus par chaque module et comment sont-ils isolés ? |
| [Exploitation et scripts](OPERATIONS.md) | Comment installation, services, migrations, sauvegardes et vérifications s’articulent-ils ? |
| [Index des communications statiques](COMMUNICATIONS.md) | Quels scripts sont présents et quelles dépendances locales déclarent-ils ? |

Les pages de flux décrivent les échanges dynamiques qui ne peuvent pas être
déduits des seuls imports : registres, callbacks, sockets, processus, HTTP et
événements. L’index fournit la couverture fichier par fichier et signale ses
limites d’analyse statique. Il ne prétend pas identifier chaque appel exécuté
pour toute configuration possible.

Chaque chapitre technique nomme les points d'entrée, les objets transférés,
les écritures et les erreurs. Les chemins et symboles de code sont relatifs à
`src/harness/`, sauf mention d'un autre répertoire. Les exemples synthétiques
illustrent les contrats ; ils ne constituent pas des résultats sur les sources
d'un client. Pour lire d'abord le parcours et sa valeur métier, partir de
l'[introduction](../INTRODUCTION/README.md).

## Frontières stables

| Frontière | Contrat et propriétaire |
|---|---|
| Interface / backend | API produit versionnée, historique de présentation, événements ordonnés ; le backend décide des accès. |
| Modèle / outils | Noms publics MCP, schémas d’entrée et de sortie, identité de tâche fixée par le serveur. |
| Noyau / source | `Connector`, capacités déclarées, identités de ressources et graphe versionné ; dialectes et formats restent dans les adaptateurs. |
| Observation / connaissance | Une observation ou une proposition n’est ni une acceptation humaine ni une certification. |
| Résultat conservé / contexte LLM | Reçu complet sous le plafond de stockage ; projection distincte bornée en tokens et lecture à la demande. |
| État / exploitation | Migrations explicites et immuables, sauvegardes vérifiées, aucune reprise silencieuse d’une écriture incertaine. |

Les identifiants techniques `harness` sont conservés pour les contrats, paquets,
répertoires et données existants. Le répertoire `compat/` porte des contrats
publics conservés et leurs adaptateurs actuels ; il ne signifie pas que le
produit recharge un ancien export de code à l’exécution. Les fixtures de
compatibilité et la provenance T3 restent des références de vérification.

## Repères dans le code

- Composition : `harness.product.app.create_product_app`,
  `harness.product.runtime_bridge.RuntimeBridge`, `harness.app`.
- Autorité : `ProductStore`, `AdminService`, `ProductKnowledge`, `MCPActionGate`.
- Exécution : `ProductDispatcher`, `turn_execution`, `Runtime` et `CapabilityPipeline`.
- Adaptation : `provider_registry`, `connectors.registry`, contrats de `graph/`.
- Contrats maintenus : `product_manifest.json`, `product/manifests/components.json`,
  `product/manifests/functions.json`, `product/schemas/permission-inventory.json`.

Une modification d’interface doit mettre à jour son contrat, ses consommateurs,
ses tests et ces pages. `tools/documentation_inventory.py --check` détecte la
dérive des scripts ; les tests de contrat et la revue humaine restent nécessaires
pour juger la justesse des descriptions et des responsabilités.
