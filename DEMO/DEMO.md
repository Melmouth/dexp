# Data Explorer 0.9.0 — parcours de démonstration

[Installer la démonstration](README.md) · [Environnement](environment/README.md) · [Méthodologie](../docs/FUNCTIONNALS/ORCHESTRATOR.md) · [Recette produit](../docs/INSTALLATION/RECETTE.md)

Une entreprise, trois bases PostgreSQL (`bronze`, `silver`, `gold`) et un connecteur ETL. Les vingt clôtures couvrent mars 2025 à octobre 2026.

Chaque public utilise une conversation distincte et enchaîne ses trois questions. Modèle : **GPT-6.1 Sol**, effort **medium**. Les contrôles attendus restent privés : seul le texte de la question est transmis au modèle. Les propositions de connaissances restent soumises à leur validation humaine.

Ces questions évaluent l’autonomie : l’agent choisit les vérifications, les outils utiles et les connaissances à réutiliser ou proposer. Aucun nombre minimal de propositions ni catalogue d’outils à appeler ne lui est imposé. Une connaissance équivalente retrouvée évite une nouvelle proposition.

## Modélisateur

### S-M1 — Référentiel fournisseur et historisation

Comment le référentiel fournisseur est-il modélisé et relié aux factures ? Identifiants, organisations et points importants… Montre-moi le schéma en Mermaid.

### S-M2 — Contrôle empirique de la qualité du modèle

Peut-on faire confiance à ce modèle pour analyser les factures ? Où sont ses points faibles ?

### S-M3 — Règles de contrôle et documentation réutilisable

Le référentiel fournisseur est critique pour la facturation et son identifiant doit toujours être renseigné. Formalise ces règles de contrôle et fais-moi une fiche courte.

## Product Owner

### S-PO1 — Extraction facturation et commandes par acheteur

Sors-moi les factures et commandes de mai 2026 par acheteur, avec les fournisseurs, les organisations et les montants en devise et en euros. Un Excel avec un onglet par acheteur et une synthèse, plus les deux CSV.

### S-PO2 — Contrôle et consolidation de fichiers

Rapproche les factures et commandes de ces fichiers. Ajoute au classeur un onglet de contrôle où les écarts ressortent clairement.

### S-PO3 — Livrable métier PDF et Markdown

Fais-moi une synthèse courte pour le comité achats, avec un schéma des flux. Je veux le PDF et le Markdown.

## Développeur

### S-D1 — Impact d'une évolution du KPI

Avant de changer les règles de date et de conversion du KPI de dépenses facturées en euros dans Power BI, j’ai besoin de comprendre d’où il vient et ce que cela impacterait.

### S-D2 — Exploitation des traitements et actualisation

Comment se sont passés les chargements des données de mars 2025 à octobre 2026 ? Y a-t-il des incidents à traiter ?

### S-D3 — Observabilité des usages et barèmes explicites

Combien consomme Data Explorer, combien cela nous coûte et quelle est son empreinte environnementale estimée ?

## Client interne

### S-C1 — Comprendre et contrôler un indicateur de dépenses

Quel est le montant net de nos factures fournisseurs en euros pour mai 2026, par organisation ?

### S-C2 — Acheteurs et contrats en cours

Quel acheteur avait le plus de contrats en cours en février 2026 ?

### S-C3 — Retards de paiement et action métier

Au 31 octobre 2026, quels fournisseurs et organisations concentrent les factures échues encore impayées ? Pour quels montants en euros ?

## Business Analyst

### S-BA1 — Contrat de données Silver pour une application

Mon application suit les achats par mois, organisation et centre de coût. Prépare-moi les données Silver de mai 2026 en CSV, avec un contrat de données court.

### S-BA2 — Factures multi-commandes et relations réutilisables

Une facture peut-elle couvrir plusieurs commandes et inversement ? Comment les rapprocher ?

### S-BA3 — Réconciliation entre couches et livrable d'analyse

Y a-t-il des écarts entre les factures Silver et Gold pour mai 2026 ? Fais-moi une réconciliation et un PDF explicatif.

## Exécution et preuves

Installer et démarrer selon [README.md](README.md). Les scripts de cette installation démarrent, arrêtent et vérifient le produit ; la réinitialisation explicite conserve les comptes et les bases métier.

`acceptance/run.py` utilise par défaut les quinze intentions simples de
[acceptance/scenarios.json](acceptance/scenarios.json). Lancer ce programme
uniquement avec l'autorisation d'utiliser le compte modèle et les sources de recette. Il conserve les événements, le modèle et l’effort confirmés, les échecs, les documents téléchargés et les traces dans un dossier opérateur privé. Les contrôles métier demandent une relecture : un appel terminé ne prouve pas sa justesse. Aucun reset, changement des sources ou repli vers une API n’est implicite.

La recette technique `acceptance/capabilities.json` couvre séparément les 77 outils publics. Elle s’exécute avec `--scenarios DEMO/acceptance/capabilities.json`. Ses consignes explicites et ses mutations autorisées servent à qualifier les capacités ; elles ne constituent pas une preuve d’autonomie sur les questions ci-dessus.

Les données sont déterministes. Les durées et heures réelles des traitements restent des observations distinctes des périodes métier. Les artefacts Power BI permettent de lire le DAX et de remonter ses dépendances ; sans moteur Power BI, le contre-calcul SQL ne vaut pas exécution DAX.
