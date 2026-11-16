# D’une question métier à une analyse étayée

[Introduction](README.md) · [Confiance et preuves](CONFIANCE_ET_PREUVES.md) · [Exécution technique](../ARCHITECTURE/EXECUTION.md)

Prenons une demande : « Quel montant avons-nous facturé par client en septembre,
et comment les factures sont-elles reliées au référentiel client ? »

Cet exemple est fictif. Les objets et règles ci-dessous servent à expliquer le
fonctionnement ; aucun montant ni contrôle réel n’est revendiqué. Le parcours
ne suppose pas une organisation Bronze/Silver/Gold ni un ETL particulier.

## 1. Transformer la demande en critères de réponse

« Montant facturé » peut désigner un montant net ou TTC, une date de facture ou
de comptabilisation, des devises séparées ou converties. « Septembre » peut ne
pas suffire à déterminer l’année. Le modèle doit résoudre ces ambiguïtés avec
les définitions accessibles ou demander une précision lorsqu’elles affectent
le résultat.

Le serveur ajoute une structure exploitable à cette intention. La classification
de demande et le contrat analytique enregistrent les familles d’affirmations à
soutenir, la période quand elle peut être déterminée et les livrables demandés.
Une période non résolue reste non résolue. Cette classification guide le travail ;
elle ne certifie pas que le serveur comprend toutes les nuances du métier.

**Ce que cela change :** un calcul ne devient pas complet simplement parce qu’une
requête a retourné un nombre. Il doit correspondre à la population et à la période
sur lesquelles porte la demande.

## 2. Identifier les objets et comprendre leur sens

Le modèle interroge le catalogue, les schémas et les connaissances autorisées.
Il peut ensuite consulter les transformations et remonter le lignage. Ces lectures
peuvent révéler que la table d’exposition résulte de plusieurs rapprochements,
de filtres et d’une conversion de devise.

Les noms ne suffisent pas à décider. Deux tables `client` dans deux sources ne
sont pas nécessairement le même référentiel. Une clé technique de version n’a
pas le même rôle qu’un identifiant métier. Une dépendance de lignage indique
qu’un objet contribue à un autre ; elle n’établit pas à elle seule une jointure
utilisable pour calculer un montant.

**Ce qui est produit :** des ressources identifiées, des transformations observées,
des conditions et des connaissances avec leur portée. Le connecteur fournit le
signal de son application ; le noyau le relit sous une forme commune.

## 3. Décrire entièrement le rapprochement

Supposons que la transformation observée rattache une facture à une version client
avec les conditions suivantes :

- même `client_id` et même `organisation_id` ;
- `debut_validite ≤ date_comptable < fin_validite`, avec une fin éventuellement ouverte ;
- version client non supprimée.

Enregistrer seulement `client_id → client_id` perdrait une partie de la règle.
Le modèle de relation du produit conserve les clés, les conditions, les bornes
temporelles et les grains des deux côtés. Le grain précise ce qu’est une ligne
unique : par exemple une facture d’un côté, une version client de l’autre.

Un petit cas fictif montre l’effet : une facture de 100 € référence un client
ayant deux versions historiques. Joindre sur le seul identifiant produit deux
lignes de 100 €, donc un total apparent de 200 €. Si une seule version satisfait
la condition complète d’organisation et de validité à la date retenue, le même
rapprochement conserve une ligne de 100 €. Le SQL peut s’exécuter sans erreur
dans les deux cas ; c’est le contrôle de correspondances qui révèle le problème.

Une déclaration de clé n’est pas encore une preuve d’unicité. Si le grain manque
ou si une condition n’est pas représentable par le contrat disponible, l’outillage
conserve cette limite au lieu d’inventer une définition simplifiée.

## 4. Expérimenter avec des contrôles préparés

`validate_join` prend une définition de relation et la fait vérifier par le backend.
Le compilateur de relations résout les colonnes et construit les requêtes de
mesure prises en charge. Le modèle n’a pas à réécrire chaque requête technique
de comptage pour ce parcours.

| Contrôle effectué | Question concrète à laquelle il répond |
|---|---|
| Nombre de correspondances par ligne physique | Une facture trouve-t-elle zéro, une ou plusieurs versions client ? |
| Grain déclaré | Les colonnes présentées comme identifiantes contiennent-elles des valeurs nulles ou des doublons ? |
| Conditions temporelles représentées | Les dates et périodes sont-elles exploitables selon la définition ? Les contrôles de chevauchement sont-ils applicables ? |
| Définition et schémas utilisés | Le rapport porte-t-il bien sur les objets et conditions soumis, avec les mêmes références ? |

Les lignes physiques restent distinctes pendant le comptage. Regrouper d’emblée
sur une prétendue clé métier pourrait masquer précisément les doublons recherchés.
Quand le connecteur le permet, les mesures partagent une session de lecture cohérente.
Des sources différentes ne deviennent pas pour autant une transaction unique.

Un contrôle de relation répond à la question de cette relation. Pour affirmer que
le montant total est conservé après toute la transformation, il faut aussi traiter
les autres jointures, les exclusions et les règles de conversion qui influencent
ce montant. Le plan doit correspondre à la portée de l’affirmation finale.

## 5. Calculer le montant sur la population retenue

Une relation vérifiée ne fournit pas encore le montant demandé. Le modèle prépare
ensuite le calcul avec `execute_sql`, ou un lot compatible via `execute_sql_batch`.
La requête doit appliquer la date et la période convenues, le montant retenu,
les rapprochements complets et les exclusions nécessaires. Le regroupement utilise
les identifiants clients pertinents, pas seulement un nom affiché susceptible
d’être partagé ou de changer.

Les devises restent séparées tant qu’une règle de conversion n’est pas établie.
Le résultat peut réunir montant, nombre de factures et lignes exclues lorsque ces
informations sont nécessaires à son interprétation. Le nombre de lignes retournées
par un `GROUP BY` mesure le nombre de groupes, pas le nombre de factures couvertes :
la population source doit être établie par les contrôles et agrégats appropriés.

Le connecteur exécute le SQL admis en lecture ; le résultat et sa couverture sont
enregistrés dans le reçu. C’est cette observation, avec ses conditions, qui peut
soutenir le montant final. Le contrôle précédent du rapprochement ne la remplace
pas et un appel SQL techniquement réussi ne certifie pas son sens métier.

## 6. Concentrer l’effort sur la réponse attendue

Les résultats des outils alimentent la revue méthodologique. Celle-ci distingue
les vérifications nécessaires à la réponse des découvertes utiles à conserver.
Les suites dont les arguments sont entièrement préparés peuvent être exécutées
par le serveur, derrière le même contrôle d’accès et le même runtime.

Par exemple, un contrôle peut préparer une proposition de relation complète.
Une comparaison avec le KM peut établir qu’elle existe déjà. Le modèle n’a pas
à reformuler chaque transition entre ces opérations. En revanche, choisir ce
que signifie « montant facturé » demeure une décision sémantique qui ne doit
pas être remplacée par un automatisme technique.

La proactivité reste ciblée : une branche découverte dans le lignage ne déclenche
pas l’audit de tout le système. Une opération échouée n’est pas rejouée en boucle.
Quand la réponse est étayée, la préparation fige le périmètre facultatif avant
la synthèse. Les opportunités retenues restent suivies sans produire une succession
de réponses complètes réécrites.

## 7. Livrer une réponse vérifiable et exploitable

La réponse peut réunir le montant demandé, sa définition, un schéma Mermaid du
rapprochement, les contrôles pertinents et les limites qui affectent le résultat.
Les sources sont présentées sous des noms lisibles ; les identifiants des appels
et preuves restent consultables dans les détails techniques.

Les documents générés réutilisent le parcours de publication du produit. Un export
CSV ou Excel, un Markdown et un PDF sont des objets rattachés à la conversation,
avec leurs contrôles d’accès. La mise en forme ne constitue pas une nouvelle
validation des calculs.

Une conclusion durable peut enfin être proposée au KM : par exemple « Le client
doit être identifié avec son organisation et sa période de validité ». La mesure
du jour reste dans les preuves ; l’annotation exprime la règle réutilisable et
sa portée. L’acceptation et la certification suivent leur propre parcours humain.

## Où ce parcours est réalisé

| Passage | Implémentation à consulter |
|---|---|
| Demande → obligations | `product/methodology_intent.py:classify_intent`, `product/analytical_contract.py` |
| Résultats → plan et suites | `product/methodology_review.py:MethodologyReview`, `product/investigation_plan.py:partition_work` |
| Suites préparées → exécution | `product/investigation_execution.py:InvestigationExecution.prepare` |
| Définition de jointure → mesures | `relations/validation.py:compile_validation`, `relations/compiler.py:SQLBuilder` |
| Appel → reçu | `core/runtime.py:Runtime.call` |
| Découverte → proposition versionnée | `knowledge/service.py:KnowledgeService.propose`, `propose_assisted` |

Les choix exacts dépendent des capacités disponibles et de la demande. Le
[guide d’orchestration](../FUNCTIONNALS/ORCHESTRATOR.md) précise ces variantes ;
la [documentation technique des sources](../ARCHITECTURE/SOURCES.md) décrit le
passage du signal source au graphe et aux mesures.
