# Comment la confiance est construite

[Introduction](README.md) · [Parcours d’analyse](PARCOURS_ANALYSE.md) · [Évaluation des preuves](../FUNCTIONNALS/EVIDENCE.md)

Une analyse fiable demande de répondre à trois questions différentes :
**l’action était-elle autorisée ? Qu’a-t-elle réellement produit ? Ce résultat
soutient-il la conclusion formulée ?** Data Explorer traite ces questions par
des mécanismes distincts. Cela évite de confondre un appel réussi, une trace
complète et une affirmation métier correcte.

## 1. L’autorité ne vient pas du texte du modèle

Dans le produit, le backend fixe l’utilisateur, l’espace, les sources accessibles
et les permissions de la tâche. Le MCP unique expose les outils autorisés ;
les connecteurs restent côté serveur. Le modèle ne reçoit pas les identifiants
des sources pour ouvrir une autre connexion et ne peut pas ajouter une permission
dans les arguments d’un outil.

Le runtime vérifie le contrat d’entrée et les conditions de l’action avant son
exécution. Une action modifiante utilise une permission dédiée et une clé
d’idempotence. Cette clé relie un effet à sa demande exacte : la réutiliser avec
d’autres arguments provoque un conflit, et un reçu existant peut être restitué
sans effectuer une nouvelle écriture.

Le contexte des connaissances est également apporté par le serveur. Le modèle
peut proposer lorsqu’il en a le droit ; il ne peut ni se donner le rôle de steward
ni certifier sa propre proposition. Ces règles sont des contrôles de code, pas
des invitations à bien se comporter.

## 2. Une observation reste distincte de son commentaire

Les outils produisent des données structurées. Un schéma décrit des colonnes ;
une lecture de transformation décrit une logique ; une mesure décrit une
observation effectuée sur une population. La revue exploite ces objets et les
reçus d’exécution, plutôt que la seule phrase « j’ai vérifié » du modèle.

| Confusion possible | Mécanisme qui la réduit |
|---|---|
| « La colonne existe, donc la règle est appliquée » | Séparation entre métadonnées et mesures ; une lecture de schéma ne remplit pas à elle seule une obligation empirique. |
| « La requête a réussi, donc elle répond à la question » | Contrat analytique et contrôles de portée : population, période, grain et type d’affirmation doivent correspondre aux observations. |
| « Cette jointure marche sur un exemple, donc elle est sûre » | Contrôles de correspondances et de grains sur la définition complète ; couverture et éventuelles limites sont conservées. |
| « Aucun résultat signifie zéro » | Erreur, absence de mesure, résultat vide et mesure égale à zéro restent des états différents. |
| « Ce résultat date de maintenant » | Cache, rejeu, date d’observation et état de fraîcheur du catalogue sont conservés séparément. |
| « Tout le résultat est dans le message de l’outil » | Le stockage conserve le résultat admis ; la projection destinée au modèle indique ses limites et donne des références de lecture à la demande. |

La classification d’intention et certains rapprochements sémantiques restent
des aides. Une formulation inhabituelle peut être mal comprise ; le modèle peut
encore choisir une hypothèse inadéquate. Le harnais réduit les possibilités de
présenter cette hypothèse comme une mesure acquise, sans promettre un détecteur
universel de fausses phrases.

## 3. Reconstituer ce qui s’est passé

Pour un appel exécuté, `Runtime.call` conserve les arguments, l’état final, le
résultat ou l’erreur et les références de preuve. Il ajoute une preuve terminale
qui reprend le résultat réellement journalisé. La durée et le recours au cache
font également partie de cette trace. Une sortie qui ne respecte pas le contrat
déclaré est refusée comme telle.

Les preuves stockées portent une empreinte SHA-256. L’évaluation de traçabilité
recalcule les empreintes et vérifie les liens entre preuves, appels et résultats :
un identifiant cité doit correspondre au bon appel ; un résultat terminal doit
avoir sa preuve cohérente ; un rejeu doit référencer son exécution d’origine.

Cette chaîne répond à des questions concrètes :

- Quelle requête ou quel contrôle a fourni cette observation ?
- L’appel a-t-il réussi, échoué ou laissé un effet incertain ?
- Le résultat a-t-il été mesuré, repris du cache ou relu depuis un reçu ?
- Quelles preuves et quelles versions de connaissances ont été utilisées ?

Le registre est une autorité interne au produit. Ses empreintes détectent les
incohérences vérifiables dans ce registre ; elles ne constituent ni une signature
indépendante du système source ni une preuve contre un administrateur capable
de réécrire simultanément données et empreintes. Les sauvegardes et droits
d’exploitation restent nécessaires.

## 4. Évaluer la bonne chose

La traçabilité et l’évaluation contextuelle ont des objets différents :

| Évaluation | Ce qu’elle établit | Ce qu’elle n’établit pas |
|---|---|---|
| Traçabilité du journal | Cohérence des appels, états, résultats et références de preuve ; présence d’échecs ou d’opérations incomplètes. | La justesse du sens métier d’une requête ou de chaque phrase finale. |
| Contrôles contextuels | Couverture connue, fraîcheur selon la politique, instrumentation, contrôles applicables et cohérence des assertions structurées avec les faits enregistrés. | Une vérification universelle du texte libre ou des données absentes des sources accessibles. |
| Validation d’une relation | Effets mesurés de la définition et des grains soumis, dans les conditions enregistrées. | Les effets de toutes les autres jointures et de tous les filtres d’un traitement entier. |
| Décision humaine KM | Acceptation ou certification d’une version, avec une politique d’exploitation. | Une nouvelle mesure automatique des données au moment de chaque réutilisation. |

Un score de traçabilité élevé peut donc accompagner une requête échouée : l’échec
est alors correctement enregistré. Inversement, une belle réponse sans mesures
pertinentes ne devient pas fiable parce qu’elle cite un identifiant de preuve.

L’évaluation contextuelle vérifie des assertions structurées rattachées à des
faits du registre. Elle ne crée pas de nouvelles mesures pour améliorer son
verdict. Un contrôle manquant reste inconnu ; un contrôle non applicable reste
distinct d’un contrôle réussi. Ces états permettent de dire précisément ce
qu’il reste à établir.

## 5. Réduire l’hallucination sans masquer l’incertitude

La réduction des hallucinations résulte ici d’une chaîne : fournir des objets
réels au modèle, conserver les conditions exactes, mesurer les affirmations qui
le nécessitent, rattacher les observations à leurs reçus, puis limiter la réponse
à la portée soutenue. Le modèle garde le travail de raisonnement et d’explication ;
il ne possède pas l’autorité de déclarer une mesure comme exécutée.

Pour le lecteur métier, cela doit se traduire par une réponse claire : résultat,
définition retenue, source lisible, contrôles utiles et réserve pertinente. Les
détails d’audit restent accessibles sans transformer la réponse en journal technique.

Les mécanismes sont implantés dans `core/runtime.py:Runtime.call`,
`plugins/evidence.py:assess_snapshot`, `assessment/engine.py:evaluate` et
`product/methodology_review.py:MethodologyReview`. Les
[mécanismes techniques d’audit et de qualité](../ARCHITECTURE/AUDITABILITE_QUALITE.md)
décrivent les données enregistrées et les contrôles qui les relisent. Les
[interfaces techniques](../ARCHITECTURE/INTERFACES.md) précisent les frontières
d’autorité ; le [guide de recette](../INSTALLATION/RECETTE.md) donne les contrôles
à effectuer sur une installation réelle.
