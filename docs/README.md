# Documentation Data Explorer

[Présentation du produit](../README.md)

Les guides décrivent le code livré et les contrôles à effectuer. Les résultats
d’une recette particulière restent des preuves d’exécution distinctes. Le noyau
ne suppose ni domaine métier, ni fournisseur de modèle, ni organisation des bases.

## Comprendre la solution

L'[introduction technico-fonctionnelle](INTRODUCTION/README.md) explique ce qui
transforme une succession de requêtes en une démarche d'analyse contrôlée.

| Guide | Question traitée |
|---|---|
| [Parcours d'analyse](INTRODUCTION/PARCOURS_ANALYSE.md) | Comment passe-t-on d'une question à une conclusion étayée et à un livrable ? |
| [Confiance et preuves](INTRODUCTION/CONFIANCE_ET_PREUVES.md) | Comment les contrôles réduisent-ils les erreurs et rendent-ils le travail auditable ? |
| [Capitalisation et adaptation](INTRODUCTION/CAPITALISATION_ET_ADAPTATION.md) | Comment le travail enrichit-il le KM et reste-t-il portable entre sources et modèles ? |

## Installation

| Guide | Question traitée |
|---|---|
| [DEPLOY](INSTALLATION/DEPLOY.md) | Comment installer le backend et les clients ? |
| [CONNECTORS](INSTALLATION/CONNECTORS.md) | Comment raccorder les sources et entretenir le catalogue ? |
| [ACCESS](INSTALLATION/ACCESS.md) | Comment configurer identités, permissions et comptes modèles ? |
| [IDENTITY](INSTALLATION/IDENTITY.md) | Comment adapter marque, vocabulaire et consignes au client ? |
| [OPERATIONS](INSTALLATION/OPERATIONS.md) | Comment surveiller, sauvegarder, restaurer et mettre à jour ? |
| [RECETTE](INSTALLATION/RECETTE.md) | Quels contrôles réaliser avant ouverture ? |

## Fonctionnement

| Guide | Question traitée |
|---|---|
| [USAGE](FUNCTIONNALS/USAGE.md) | Comment utiliser les conversations, modèles et documents ? |
| [TOOLS](FUNCTIONNALS/TOOLS.md) | Quelles capacités sont accessibles par le MCP ? |
| [ORCHESTRATOR](FUNCTIONNALS/ORCHESTRATOR.md) | Comment la demande devient-elle une investigation bornée ? |
| [KNOWLEDGE](FUNCTIONNALS/KNOWLEDGE.md) | Comment proposer, accepter, certifier et exploiter une connaissance ? |
| [EVIDENCE](FUNCTIONNALS/EVIDENCE.md) | Que prouvent les mesures, contrôles et scores ? |

## Architecture

L’[entrée architecture](ARCHITECTURE/README.md) relie les parcours d’exécution,
les interfaces, les sources, les connaissances et documents, la persistance et
les opérations. L’[inventaire des communications](ARCHITECTURE/COMMUNICATIONS.md)
donne la couverture des scripts et les dépendances statiquement identifiables ;
les frontières dynamiques sont expliquées dans les pages de parcours.

Deux vues structurent la lecture des flux :

1. [De la question à la réponse publiée](ARCHITECTURE/EXECUTION.md) : admission,
   tâche, modèle, MCP, revue et livraison.
2. [Investigation outillée et capitalisation](ARCHITECTURE/INVESTIGATION_OUTILLEE.md) :
   familles de capacités, contrôles préparés, preuves, fichiers et décisions KM.

Les pages techniques décrivent les fonctions appelées, les objets échangés,
les transactions et les cas d'échec. Le chapitre
[auditabilité et qualité](ARCHITECTURE/AUDITABILITE_QUALITE.md) déroule notamment
la construction d'un reçu et la vérification d'une assertion contre sa preuve.

La notice `DEMO/README.md`, dans le dépôt et le paquet de démonstration, décrit la première installation,
le démarrage, la remise à zéro des conversations et du KM, l'arrêt et la distinction
entre scripts du dépôt et scripts installés. Elle accompagne aussi son paquet
séparé. Ses trois bases et son contexte achats ne constituent pas une
contrainte du produit client.
