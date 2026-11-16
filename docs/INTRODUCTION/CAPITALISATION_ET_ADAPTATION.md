# Ce que les analyses suivantes peuvent réutiliser

[Introduction](README.md) · [Confiance et preuves](CONFIANCE_ET_PREUVES.md) · [Connaissances métier](../FUNCTIONNALS/KNOWLEDGE.md)

Une analyse peut produire deux résultats de nature différente : une mesure
valable pour la population observée et une règle réutilisable pour travailler
sur ces données. Data Explorer conserve les preuves de la première et propose
de capitaliser la seconde dans le KM. Cette distinction évite de remplir la
base de connaissances avec des comptes rendus de conversation ou des chiffres
qui vieillissent immédiatement.

## De la mesure à une connaissance exploitable

Reprenons la relation fictive entre factures et versions client. Un contrôle peut
établir que le rapprochement soumis n’introduit pas de correspondances multiples
sur la population mesurée. Le constat chiffré appartient à son reçu. La définition
réutilisable peut conserver le couple identifiant/organisation, les conditions
temporelles et les règles de suppression.

Une annotation complète cette relation lorsqu’une conclusion doit être formulée
en langage métier. Elle doit être brève, utile et porter sur des éléments établis.
« À vérifier plus tard » décrit un travail à faire ; ce n’est pas une découverte
à réutiliser comme règle.

| Élément conservé | Pourquoi il est nécessaire |
|---|---|
| Nature et catégorie | Distinguer une relation d’une annotation, puis une règle, un conseil ou un point de vigilance selon la taxonomie admise. |
| Objet et portée | Savoir à quelles ressources, colonnes ou données la conclusion s’applique. |
| Définition complète | Réutiliser les conditions effectives d’une relation, pas une paire de colonnes appauvrie. |
| Version et origine | Identifier le contenu accepté ou certifié et la tâche qui l’a proposé. |
| Preuves séparées | Retrouver les observations qui soutiennent la conclusion sans allonger son résumé métier. |
| Politique de consultation et d’exploitation | Déterminer qui peut voir la connaissance et qui peut s’en servir dans une analyse. |

## La portée peut viser des données, pas seulement une table

Une règle peut être vraie uniquement pour une population : une organisation,
un type d’opération ou une combinaison de valeurs. La portée `data` contient
alors une ressource exacte et des conditions typées. Elle fait partie de
l’identité de la connaissance.

Dans un exemple fictif, « Les avoirs de l’organisation A utilisent cette convention
de signe » ne doit pas devenir « Toutes les lignes de la table utilisent cette
convention ». Les conditions de population doivent rester attachées à la règle.
Le service refuse des conditions de données glissées dans une portée globale
qui les ferait disparaître. Conserver cette portée ne signifie toutefois pas
exécuter un filtre automatiquement à chaque usage : l’analyse doit encore appliquer
la règle au bon périmètre et vérifier ses conditions.

## Éviter que chaque conversation recrée la même règle

Le service compare les propositions aux connaissances visibles et aux brouillons
que l’acteur est autorisé à consulter. Un doublon exact renvoie l’objet existant.
Des variantes proches déclenchent une demande de comparaison des versions et
de justification de nouveauté ; elles ne sont pas fusionnées automatiquement.

Cette comparaison est aussi appliquée au dépôt. Elle ne dépend donc pas uniquement
du souvenir du modèle d’avoir lancé une recherche au début de la conversation.
Des règles portant sur le même objet peuvent néanmoins rester distinctes : une
population différente ou une condition supplémentaire peut changer leur sens.

La comparaison porte sur le périmètre autorisé. Elle ne donne pas accès aux
propositions privées d’autres personnes et ne transforme pas une similarité
textuelle en preuve d’équivalence métier.

## Trois étapes humaines et techniques distinctes

```mermaid
flowchart LR
    O["Découverte étayée"] --> D["Comparaison<br/>Connaissances accessibles"]
    D --> P["Proposition privée<br/>Modèle autorisé"]
    P --> A["Acceptation<br/>Demandeur"]
    A --> U["Exploitation personnelle<br/>Selon les droits"]
    A --> C["Certification<br/>Steward"]
    C --> E["Exploitation partagée<br/>Selon la politique et les accès source"]
```

La proposition privée ne demande pas de validation supplémentaire dans le chat
lorsque le modèle dispose de `knowledge.propose`. Le demandeur accepte ensuite
la version présentée depuis son espace KM, même si la conversation d’origine
a été supprimée. Le steward décide de la certification et de la politique de
diffusion. Être certifié ne signifie pas devenir visible à une personne privée
d’accès aux sources concernées.

Les décisions visent une version et une révision attendue. Si le contenu a changé
depuis son affichage, le serveur refuse d’appliquer une décision sur une base
périmée. Lorsqu’une analyse utilise une connaissance, ses dépendances enregistrent
les versions exploitées et la livraison recontrôle leur visibilité.

Cette mémoire est gouvernée. Elle améliore les analyses suivantes en donnant
accès à des conclusions réutilisables, mais ne transforme pas automatiquement
une règle certifiée en vérité éternelle : un changement de source peut nécessiter
son réexamen et une nouvelle mesure.

## Le même mécanisme avec d’autres applications et modèles

L’agnosticité repose sur deux frontières séparées.

**Côté sources**, un connecteur backend traduit ce qu’il sait observer vers le
contrat commun : ressources, colonnes, opérations, transformations, dépendances
et conditions. Il déclare ses capacités. Un connecteur qui fournit du lignage
sans pouvoir exécuter une mesure reste utile pour expliquer une origine ; le
noyau ne lui invente pas une capacité SQL. Le registre valide ce contrat avant
son utilisation.

**Côté modèles**, les adaptateurs natifs ou API relient le fournisseur au même
MCP et aux mêmes autorités du produit. Le modèle choisi peut modifier la qualité
de l’interprétation, la latence ou la consommation ; il ne change pas qui certifie
une connaissance, qui autorise une source ou qui écrit le reçu d’un outil.

Le modèle ne doit donc pas apprendre un nouveau protocole métier pour chaque
ETL. Les adaptations spécifiques restent dans les connecteurs. Cette promesse
a une condition concrète : le connecteur doit conserver les informations nécessaires
au contrat commun. Une fonctionnalité absente, une expression non traduisible ou
une source inaccessible doit rester déclarée comme telle, puis être qualifiée
avant de promettre le parcours correspondant.

Les implémentations clés sont `knowledge/service.py` pour les versions, comparaisons
et décisions, `knowledge/scopes.py:normalize_annotation_scope` pour les populations,
`product/knowledge_delivery.py` pour la restitution et `connectors/base.py:Connector`
pour les capacités source. Les [contrats des sources](../ARCHITECTURE/SOURCES.md)
et le [parcours KM technique](../ARCHITECTURE/CONNAISSANCES_DOCUMENTS.md) décrivent
leurs échanges exacts.
