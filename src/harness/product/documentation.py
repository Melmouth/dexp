"""Explicit reader documentation shared by core and complete product bundles."""

DOCUMENTATION_FILES = (
    'README.md',
    'INTRODUCTION/README.md',
    'INTRODUCTION/PARCOURS_ANALYSE.md',
    'INTRODUCTION/CONFIANCE_ET_PREUVES.md',
    'INTRODUCTION/CAPITALISATION_ET_ADAPTATION.md',
    'INSTALLATION/CONNECTORS.md',
    'INSTALLATION/IDENTITY.md',
    'INSTALLATION/DEPLOY.md',
    'INSTALLATION/RECETTE.md',
    'INSTALLATION/ACCESS.md',
    'INSTALLATION/OPERATIONS.md',
    'FUNCTIONNALS/TOOLS.md',
    'FUNCTIONNALS/ORCHESTRATOR.md',
    'FUNCTIONNALS/USAGE.md',
    'FUNCTIONNALS/KNOWLEDGE.md',
    'FUNCTIONNALS/EVIDENCE.md',
    'ARCHITECTURE/README.md',
    'ARCHITECTURE/EXECUTION.md',
    'ARCHITECTURE/INVESTIGATION_OUTILLEE.md',
    'ARCHITECTURE/AUDITABILITE_QUALITE.md',
    'ARCHITECTURE/INTERFACES.md',
    'ARCHITECTURE/SOURCES.md',
    'ARCHITECTURE/CONNAISSANCES_DOCUMENTS.md',
    'ARCHITECTURE/PERSISTENCE.md',
    'ARCHITECTURE/OPERATIONS.md',
    'ARCHITECTURE/COMMUNICATIONS.md',
)


BUNDLE_README = """# Data Explorer

Harnais d’analyse de données : interfaces web et bureau, backend commun,
outils gouvernés par un MCP unique et connecteurs côté serveur.

- [Documentation](docs/README.md)
- [Comprendre le parcours d'analyse](docs/INTRODUCTION/README.md)
- [Architecture et communications](docs/ARCHITECTURE/README.md)
- [Déployer](docs/INSTALLATION/DEPLOY.md)
- [Recette](docs/INSTALLATION/RECETTE.md)

Ce paquet est une distribution installable. Les commandes de contribution et
la démonstration séparée sont documentées dans le dépôt source.
"""


CORE_BUNDLE_README = """# Data Explorer — Runtime MCP autonome

Ce paquet installe le noyau et ses outils MCP avec `install.py`. Il ne contient
ni interface métier ni installateur du serveur collaboratif ; ceux-ci sont livrés
dans la distribution produit complète.

- [Installer le runtime autonome](docs/INSTALLATION/DEPLOY.md#runtime-mcp-autonome)
- [Documentation](docs/README.md)
- [Comprendre le parcours d'analyse](docs/INTRODUCTION/README.md)
- [Architecture et communications](docs/ARCHITECTURE/README.md)
- [Recette](docs/INSTALLATION/RECETTE.md)

Les guides communs décrivent aussi les composants de la distribution complète.
Sélectionner les sections correspondant au mode installé.
"""
