# Pourquoi un harnais d’analyse de données ?

[Documentation](../README.md) · [Architecture détaillée](../ARCHITECTURE/README.md) · [Parcours d’analyse](PARCOURS_ANALYSE.md)

Data Explorer relie une question métier à une chaîne de travail contrôlée :
retrouver les objets concernés, comprendre leurs transformations, mesurer les
effets utiles à la question, expliquer le résultat et conserver les connaissances
réutilisables. Le modèle formule des hypothèses et orchestre des outils ; le
backend possède les accès, les exécutions, les observations et les décisions.

Cette répartition est déterminante. Une requête SQL peut être valide et retourner
un montant faux pour le besoin métier : mauvaise période, double comptage après
jointure, devises mélangées ou exclusion de certains clients. Le produit donne
aux outils les moyens de décrire et de vérifier ces conditions. La qualité d’une
réponse ne repose donc pas uniquement sur la consigne « sois rigoureux ».

## Ce que le produit ajoute à un modèle et un exécuteur SQL

La comparaison ci-dessous prend comme référence un agent disposant seulement
d’un accès SQL et de son historique de conversation. Elle décrit les responsabilités
prises en charge par Data Explorer ; elle ne prétend pas évaluer tous les autres
produits du marché.

| Besoin | Avec un exécuteur SQL seul | Dans Data Explorer |
|---|---|---|
| Trouver la bonne donnée | Le modèle doit découvrir les objets et interpréter leurs noms. | Catalogue, schémas, transformations, lignage et connaissances accessibles fournissent plusieurs moyens de retrouver et qualifier les objets. |
| Comprendre un calcul | Le modèle lit ou reconstruit une requête. | Les connecteurs exposent les opérations et conditions observées ; le graphe relie les objets d’entrée et de sortie. Le SQL et les métadonnées restent consultables. |
| Éviter une jointure trompeuse | Le modèle doit penser à écrire tous les contrôles. | Une relation déclarative conserve clés composites, conditions, période et grains. Le backend compile les mesures de correspondance et d’unicité prises en charge. |
| Savoir ce qui a réellement été fait | L’historique contient ce que le modèle raconte et les retours disponibles. | L’appel est inscrit dans le registre serveur ; résultat, échec ou état inachevé restent distingués, avec les preuves disponibles. Cache et rejeu restent identifiables. |
| Adapter la vérification | Une consigne peut provoquer trop peu de contrôles ou une exploration sans fin. | Le plan serveur distingue soutien nécessaire de la réponse, opportunités utiles et livrables explicitement demandés. Les suites préparées réutilisent les outils existants. |
| Retenir une découverte | Elle reste dans la conversation ou dans une note libre. | Le KM compare l’existant, conserve une version et sa portée, puis sépare proposition du modèle, acceptation personnelle et certification humaine. |
| Changer de modèle ou de source | Les comportements peuvent être liés à l’intégration choisie. | Les adaptateurs de modèles rejoignent le même MCP ; les connecteurs traduisent les sources vers des contrats communs. |

L’élément différenciant est la coopération de ces mécanismes. Le contrôle d’une
relation réutilise les ressources du catalogue ; ses mesures alimentent la revue
de réponse ; la même définition peut préparer une proposition KM ; sa réutilisation
ultérieure conserve les versions et les droits. Ce sont des échanges d’objets et
de reçus entre modules, pas seulement une succession de recommandations au modèle.

## Comment les responsabilités s’articulent

```mermaid
flowchart LR
    Q["Question métier"] --> I["Interprétation<br/>Objets, population, période"]
    I --> C["Compréhension<br/>Catalogue, KM, transformations"]
    C --> M["Expérimentation<br/>Mesures et rapprochements"]
    M --> R["Revue<br/>Preuves et portée de la réponse"]
    R --> L["Livraison<br/>Réponse, schéma, document"]
    M --> K["Capitalisation<br/>Proposition pertinente"]
    K --> H["Décision humaine<br/>Acceptation et certification"]
    H --> C
```

Ce parcours s’adapte au besoin. Décrire le schéma d’une table ne nécessite pas
un audit complet de ses données. En revanche, affirmer qu’un rapprochement
conserve les montants demande davantage que la présence de deux colonnes de
même nom. La méthode distingue les niveaux de preuve nécessaires.

| Responsabilité | Qui la porte concrètement ? |
|---|---|
| Comprendre une intention, choisir une hypothèse métier, formuler une explication | Le modèle, à partir de la demande et des éléments accessibles ; il peut demander une précision. |
| Autoriser une action, valider ses arguments, exécuter un contrôle préparé, conserver son résultat | Le backend et le runtime. Le texte du modèle ne peut pas remplacer leurs décisions. |
| Observer une application source et traduire son signal | Le connecteur backend, dans les limites de ses capacités et de ses accès. |
| Accepter une connaissance, certifier sa généralisation et définir son audience | Les utilisateurs habilités et le steward, dans leurs écrans de décision. |

Le résultat attendu est un assistant capable de mener une démarche d’analyste :
comprendre, expérimenter, confronter et expliquer. Le harnais rend cette démarche
observable et outillée. Il ne transforme pas toute phrase du modèle en théorème
vérifié et ne remplace pas l’expertise métier lorsque les sources sont ambiguës.

## Lire cette introduction

1. [Suivre une question de bout en bout](PARCOURS_ANALYSE.md) : un exemple montre
   les choix, contrôles et résultats intermédiaires attendus.
2. [Comprendre la confiance et les preuves](CONFIANCE_ET_PREUVES.md) : ce qui
   réduit les erreurs, ce qui est vérifié automatiquement et ce qu’un score ne prouve pas.
3. [Comprendre la capitalisation et l’adaptation](CAPITALISATION_ET_ADAPTATION.md) :
   comment les analyses suivantes bénéficient des précédentes, avec des sources
   et des modèles différents.

Les [guides fonctionnels](../FUNCTIONNALS/ORCHESTRATOR.md) décrivent les parcours
et outils disponibles. L’[architecture](../ARCHITECTURE/README.md) descend jusqu’aux
fonctions, contrats, transactions et communications qui réalisent ces parcours.
