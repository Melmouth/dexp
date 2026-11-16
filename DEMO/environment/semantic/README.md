# Modèle sémantique Achats

[Environnement](../README.md) · [Démonstration](../../README.md) · [Connecteur sémantique](../../../docs/INSTALLATION/CONNECTORS.md#modèle-sémantique-power-bi-et-composition)

`Procurement.SemanticModel/model.bim` est une définition TMSL native. Le projet
PBIP la référence avec un rapport vide : les mesures et relations s'inspectent
dans le modèle, sans inventer de visuels ni de résultats. Les fichiers de
structure PBIP/PBIR/PBISM doivent être vérifiés contre leurs schémas JSON
Microsoft lors de la recette de publication.
L'ouverture Desktop, l'import PostgreSQL et l'exécution DAX restent des recettes
opérateur distinctes ; aucun moteur Power BI n'est fourni par l'environnement.

Le modèle déclare les partitions PostgreSQL `gold.pbi_schema`, onze tables,
huit mesures et un KPI de consolidation. Les relations fournisseur utilisent
`supplier_sk` pour respecter les versions SCD2. Les snapshots mensuels sont
filtrés à la dernière clôture du contexte sélectionné. Les trois mesures
principales sont `Invoiced Net EUR`, `Open Commitments EUR` et
`Outstanding Balance EUR`. Elles retournent `BLANK()` quand un montant EUR
nécessaire manque ; une absence de taux ne devient pas zéro.

Le nom réseau `gold` appartient à la définition source. Une utilisation Desktop
externe demande d'adapter la connexion et d'apporter des identifiants de lecture
via le gestionnaire de secrets de Power BI. Les identifiants ne sont jamais
enregistrés dans le modèle ou le bundle.

Après publication réelle des tables, `export_metadata.py` assemble les deux
manifestes dbt, leurs run-results facultatifs, les transferts enregistrés et le
modèle TMSL. Le bundle et son reçu sont les seuls fichiers nécessaires au
connecteur `composite`. Le programme n'exécute ni SQL, ni dbt, ni DAX et ne produit
aucune valeur métier. Un échec de collecte ou un artefact manquant interrompt
l'assemblage ; le produit conserve son catalogue précédent.

Références : [projet Power BI](https://learn.microsoft.com/en-us/power-bi/developer/projects/projects-overview),
[modèle sémantique](https://learn.microsoft.com/en-us/power-bi/developer/projects/projects-dataset),
[rapport PBIR](https://learn.microsoft.com/en-us/power-bi/developer/projects/projects-report),
[DAX](https://learn.microsoft.com/en-us/dax/dax-syntax-reference).
