# Orchestrateur

[Documentation](../README.md) · [Architecture](../ARCHITECTURE/README.md)

Le modèle interprète la demande et les choix métier ; les outils préparent les
lectures, mesures et suites contrôlées. Le serveur possède le plan, les droits,
les observations, les décisions humaines et la publication de la réponse.

## Un seul point d’accès

Le modèle utilise les outils nommés du MCP `harness`. Les connecteurs restent
côté serveur : ils traduisent les sources vers le catalogue, le graphe et les
signaux versionnés communs. Leur nombre ne correspond pas au nombre de serveurs
MCP. Natif Codex/Claude et API, dont LiteLLM, partagent cette autorité ; aucun accès
direct aux sources ni repli de fournisseur n’est déduit d’un outil indisponible.

`harness_capabilities` fournit un index versionné. `names` et `details=true`
chargent les contrats utiles à la demande. Un nom d’outil ou une configuration
présente ne prouve ni son autorisation effective ni la disponibilité de sa source.
Voir [le catalogue des outils](TOOLS.md) et [les connecteurs](../INSTALLATION/CONNECTORS.md).

Une capacité déclare son rôle, ses arguments et son contrat de résultat. Les
producteurs exposent des observations structurées avant leur rendu. Le plan,
les revues et l’évaluation des preuves exploitent ces mêmes observations, y
compris celles des fichiers ou des sources sans SQL. Le modèle ne peut pas
déclarer lui-même qu’une mesure a eu lieu. Un échec, une absence de mesure et une
anomalie constatée restent trois états différents.

## Catalogue et signaux source

Le connecteur décrit les objets, opérations, conditions, transformations, états
et mesures qu’il connaît. Le noyau valide et exploite ces signaux sans dépendre
de l’application d’origine. Les champs non interprétés, conflits et références
non résolues restent visibles. Le même signal peut être relu sous forme d’export.

Une observation obtenue pendant une lecture ETL peut enrichir une vue temporaire
et être conservée comme preuve. Elle ne publie pas implicitement un catalogue
et ne modifie pas le KM. Une source protégée fermée fournit seulement les
observations enregistrées autorisées, avec leur provenance et leurs limites.
L’actualisation persistante est une opération distincte, autorisée et idempotente.

La maintenance serveur peut actualiser les observations sans modèle. Sa politique
distingue tentative, publication et contrôle autoritaire réussi. Le retour
`methodology.catalog_freshness` décrit les sources effectivement utilisées :
`verified`, `stale` ou `unknown`. Une version ancienne confirmée inchangée peut
rester courante. Sans maintenance et contrôle confirmé, aucune fraîcheur n’est
promise. Date de collecte, date de l’artefact et fraîcheur des lignes restent
séparées. Les sources ne partagent pas automatiquement une transaction.

## Adapter le travail à la question

| Demande | Parcours |
|---|---|
| Trouver ou décrire une donnée | Rechercher les objets, lire le schéma et ses annotations ; aucune mesure SQL imposée à une recherche documentaire seule |
| Calculer un résultat | Déterminer population, grain, période, unités et exclusions ; vérifier les conditions nécessaires, puis calculer |
| Expliquer ou utiliser un rapprochement | Consulter le KM et les transformations ; conserver les clés et conditions, puis contrôler la relation pertinente sur les données |
| Expliquer une origine ou un impact | Parcourir le lignage et inspecter les opérations ; conserver branches, frontières et limites d’observation |
| Contrôler la qualité | Appliquer les contrôles utiles et les seuils configurés ; distinguer anomalie, mesure absente et résultat nul |
| Capitaliser | Comparer l’existant, puis proposer les faits durables ou relations complètes autorisés ; laisser les décisions humaines en attente |
| Lire ou produire un fichier | Utiliser les formats et opérations déclaratives du périmètre autorisé, puis publier le livrable contrôlé |
| Évaluer une analyse | Attendre les observations nécessaires et les travaux délégués, puis évaluer leurs preuves |

Un catalogue vide peut appeler une actualisation autorisée ; il ne prouve pas
l’absence d’une table. Les objets doivent être identifiés sans ambiguïté. Un
même nom dans deux couches ne suffit pas à établir leur identité physique.

Le serveur conserve un plan versionné par demande : objectifs, livrables,
périmètre, contrôles nécessaires et opportunités utiles. Les arguments et reçus
alimentent ce plan. La découverte d’une branche de lignage ne rend pas obligatoire
l’audit de tout le traitement. Les contrôles portent sur les affirmations de la
réponse et leur population, pas sur chaque possibilité rencontrée.

## Préparer et exécuter les suites

Les outils fournissent des suites structurées dans `methodology.next_actions`.
Lorsqu’elles sont entièrement préparées, le serveur peut regrouper comparaison,
lecture, mesure et proposition derrière la même porte d’exécution, avec les mêmes
droits, gardes et clés d’idempotence. Il ne transforme pas une recommandation
textuelle en programme arbitraire.

Les décisions sémantiques manquantes restent à compléter par le modèle. Pour une
relation sélectionnée, un grain absent doit être déterminé avant son contrôle.
Une clé physique ou une unicité déclarée non ambiguë peut préparer une hypothèse
à vérifier ; elle ne constitue pas une preuve de cardinalité. Le serveur ne
fabrique pas un grain à partir d’un nom de colonne ni un SQL pour combler un manque.

Les lectures compatibles peuvent partager leurs résultats dans le même instantané
connecteur. Des instantanés distincts ne deviennent pas une transaction commune.
Un contrôle de paire ne prouve pas les effets des autres jointures et filtres
d’une transformation entière. Une contre-preuve ne devient pas une relation
validée pour permettre sa proposition.

Une opération échouée ou interrompue n’est pas rejouée automatiquement. La reprise
consulte son reçu et conserve l’incertitude de toute écriture sans issue certaine.
Une demande explicite de nouvel essai ne réinterprète pas l’échec précédent comme
un succès. Les contrôles de concurrence et de source sont réappliqués.

## Capitaliser les conclusions utiles

La proactivité porte sur les faits durables et relations pertinents pour le travail.
Le parcours compare d’abord les connaissances accessibles et les propositions
privées autorisées. Un doublon exact réutilise l’existant ; une variante proche
exige comparaison des versions et motif de nouveauté. Des faits distincts sur le
même objet restent distincts, notamment lorsqu’ils concernent des populations
de données différentes.

Les suites préparées exploitent les producteurs structurés pris en charge. Le
modèle reste nécessaire pour formuler une conclusion métier qui ne découle pas
d’un tel producteur. Aucune extraction universelle de règles depuis du SQL libre
ou des statistiques n’est promise. Un constat de mesure temporaire n’est pas,
à lui seul, une annotation réutilisable.

Avec `knowledge.propose`, le dépôt privé ne demande pas d’accord dans le chat.
L’acceptation du demandeur puis la certification du steward restent distinctes.
La décision « aucune connaissance nouvelle et durable » est recevable après
comparaison. Une capitalisation facultative ne retient pas une réponse étayée,
sauf si le dépôt est lui-même demandé. Voir [le cycle KM](KNOWLEDGE.md).

## Produire une réponse stable

Chaque demande principale possède son périmètre. Les appels liés et délégations
le partagent ; une demande suivante ne transforme pas les observations précédentes
en mesures nouvelles. Les sous-agents héritent uniquement des droits autorisés.
Le parent attend leurs résultats nécessaires avant de conclure.

Avant la synthèse, une revue serveur vérifie les obligations pertinentes : mesures,
conditions, portée et capitalisation utile. Les travaux manquants nécessaires
reviennent au même moteur. Le périmètre facultatif est figé au début de la synthèse
et conservé à la reprise : une comparaison locale ne déclenche pas une nouvelle
chaîne de contrôles facultatifs. Une proposition déjà tentée n’est pas répétée
parce qu’un jeton d’assistance a changé.

Les avancements et groupes d’outils restent visibles pendant le travail. La
synthèse finale utilise une zone stable après les contrôles ciblés. Un changement
des preuves pendant sa composition laisse une limite explicite ; il ne lance pas
une boucle de réécritures complètes. Un état méthodologique terminé signifie que
les obligations suivies sont résolues, pas que tout énoncé libre a été prouvé.

La revue est un événement applicatif, pas un nouveau message métier ni un accord
utilisateur. Les cadres nécessaires au protocole du fournisseur conservent cette
origine. La réponse cite des sources lisibles et les limites qui affectent la
question ; les identifiants techniques restent dans les détails des outils.
Voir [l’interface](USAGE.md) et [l’évaluation des preuves](EVIDENCE.md).

## Contexte, conservation et reprise

La capacité de stockage d’un résultat et la fenêtre en tokens du modèle sont
distinctes. Les données typées et la méthodologie sont conservées dans la limite
de stockage déclarée, avant la projection destinée au modèle. Un dépassement
produit un échec explicite ; un rendu tronqué ne vaut pas résultat exhaustif.

Les petits résultats restent complets. Les tableaux peuvent partager colonnes et
constantes sans perte. Un grand résultat fournit un aperçu explicitement partiel
et une référence. `harness_read_result` lit sections, lignes ou champs conservés,
sans refaire l’analyse. Chaque lecture réapplique les droits ; un changement de
vue invalide sa pagination. Une preuve conservée garde sa date d’observation.

Le budget de contexte prend en compte instructions, contrats, historique et
résultats, avec une réserve pour la réponse et les retours d’outils. Une limite
inconnue reste inconnue ; une estimation ne devient pas une mesure fournisseur.
Avant une requête API, la projection peut retirer des échanges complets en gardant
objectif, demande courante, conclusions, réserves et références autorisées. Le
journal et les checkpoints restent conservés. Le moteur natif gère son historique ;
le harnais borne les nouveaux blocs et réinjecte l’ancre de travail.

Un contexte minimal trop grand est refusé explicitement, sans changement de
modèle ni rejeu d’outil. Les curseurs durables et reçus de restitution permettent
de retrouver les événements après reconnexion sans les réexécuter. Une synthèse
d’observations déjà acquises n’impose ni nouvelle mesure ni nouveau dépôt KM ;
une autre période ou une actualisation exige ses propres vérifications.

Le backend reste propriétaire des tâches et données quand un client ferme.
Les garanties de reprise, sauvegarde et restauration sont précisées dans
[l’exploitation](../INSTALLATION/OPERATIONS.md) et [l’architecture](../ARCHITECTURE/README.md).

## Implémentation des flux

Les deux vues techniques détaillent ce parcours :
[admission, exécution et publication](../ARCHITECTURE/EXECUTION.md), puis
[investigation outillée et capitalisation](../ARCHITECTURE/INVESTIGATION_OUTILLEE.md).
Elles distinguent les décisions du modèle, les contrôles du runtime et les
suites préparées par le backend, avec leurs objets persistés et leurs sorties
partielles.
