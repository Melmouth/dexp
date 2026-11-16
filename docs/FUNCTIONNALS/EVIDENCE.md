# Preuves et limites des conclusions

[Documentation](../README.md) · [Mécanismes techniques](../ARCHITECTURE/AUDITABILITE_QUALITE.md) · [Comprendre les garanties](../INTRODUCTION/CONFIANCE_ET_PREUVES.md)

Le journal conserve les opérations, observations, résultats et échecs. La présence
d’une preuve ne garantit pas à elle seule le raisonnement ou la règle métier.
L’évaluation qualifie ce qui a été observé, sans fabriquer les mesures manquantes.

## Évaluation courante

Après une analyse SQL ou un profilage substantiel, le parcours utilise
`evidence_assess` lorsque les mesures et délégations nécessaires sont revenues.
Une recherche documentaire seule n’impose ni mesure SQL ni score supplémentaire.

| Partie du rapport | Ce qu’elle évalue | Ce qu’elle ne prouve pas |
|---|---|---|
| `assessment` | Intégrité et traçabilité du journal | Exactitude métier du résultat |
| `assurance` | Contrôles applicables et assertions structurées sur les observations | Validation universelle du texte libre ou du sens d’un SQL arbitraire |

`ready` signifie que le rapport est disponible. Des conclusions peuvent rester
partiellement étayées, non étayées ou contredites. Une opération techniquement
réussie peut constater une anomalie ; une opération échouée laisse sa mesure
inconnue. Une traçabilité de 100 ne transforme pas cet échec en succès.

Le rapport distingue les contrôles réussis, échoués, inconnus et non applicables.
Il n’exige pas de vérifier des dimensions sans rapport avec la demande. Ses
assertions structurées ne couvrent pas automatiquement toutes les formulations
d’une réponse. La clôture du plan méthodologique ne vaut pas certification du texte.

Les appels d’évaluation eux-mêmes ne sont pas des analyses métier en attente :
ils ne créent pas une boucle où une évaluation attend sa propre fin. Un véritable
travail métier encore actif reste signalé. Un audit n’est pas rejoué pour améliorer
le bilan et une analyse n’est pas répétée pour fabriquer une preuve. Si l’évaluation
échoue, la réponse précise la vérification manquante.

## Portée des observations

- La demande, la période, les filtres, le grain et les droits du rôle source
  définissent la population observée ; les lignes invisibles ne sont pas couvertes.
- Un échantillon ou un résultat tronqué reste partiel. Une ligne d’agrégat ne donne
  pas, à elle seule, le nombre de lignes sources examinées.
- Un résultat vide ne prouve pas l’absence d’anomalies sur une population inconnue.
- Une preuve en cache ou rejouée reste historique, sans nouvelle mesure implicite.
- La validation d’une relation porte sur ses clés, conditions, grains, population
  et révision. Elle ne valide pas tous les autres filtres et jointures d’un ETL.
- Plusieurs sources ou lectures distinctes ne partagent pas automatiquement un
  instantané transactionnel.

Les observations détaillées restent accessibles par `harness_read_result` sous
les droits actuels et dans les limites de conservation. Les détails limités d’un
rapport sont signalés ; ils ne suppriment pas l’exigence de consulter les preuves
nécessaires à une affirmation. Voir [les outils](TOOLS.md).

## Fraîcheur

L’âge du catalogue, celui des artefacts ETL, la date d’une mesure et la période
métier sont distincts. Seuls les seuils configurés sont appliqués. Une mesure SQL
récente ne rend pas tout le catalogue récent ; un ancien catalogue ne rend pas
fausse une mesure faite directement sur la source.

La fraîcheur du catalogue repose sur les preuves serveur enregistrées lors des
appels, pour les sources et versions utilisées. Une version ancienne confirmée
inchangée peut rester courante après contrôle de son head. Une date de génération
ancienne ne suffit donc pas à déclarer le catalogue périmé. Une preuve absente,
expirée ou liée à une autre version ne garantit pas la fraîcheur courante.

L’évaluation ne relit pas les sources pour améliorer rétrospectivement une analyse.
Un domaine SQL couvrant plusieurs alias requiert les contrôles correspondants.
Ces preuves ne certifient ni les chargements de données, ni les règles KM.
La politique de maintenance relève des [connecteurs](../INSTALLATION/CONNECTORS.md)
et de [l’exploitation](../INSTALLATION/OPERATIONS.md).

## Connaissances et décisions humaines

Une annotation de données déclare son périmètre par des conditions ; cette
expression ne constitue pas une mesure. Une relation de catalogue peut être
une hypothèse de contrôle sans être une cardinalité démontrée. Les preuves
accompagnent la conclusion ou la relation, sans remplacer leurs conditions.

L’acceptation personnelle et la certification du steward sont des décisions de
gouvernance. Elles ne transforment pas une mesure absente en contrôle réussi et
n’autorisent pas de nouvelles sources. Le lecteur doit pouvoir distinguer une
règle acceptée, un constat observé et une limite. Voir [le KM](KNOWLEDGE.md).

## Diagnostic historique et restitution

`demonstrability_score` conserve son diagnostic à cinq dimensions. Il sert à une
demande explicite de diagnostic, pas à un second score systématique après chaque
analyse. Un score historique non calculable n’invalide pas, à lui seul, une
conclusion étayée par des observations courantes. Sa fraîcheur est limitée aux
preuves de la fenêtre évaluée, pas à l’âge global de l’index.

La réponse présente faits, sources lisibles et réserves qui changent leur
interprétation. Elle ne récite pas les identifiants d’exécution ni les dimensions
sans objet. L’évaluation ne démarre aucune base, aucun ETL ou modèle, ne refait
aucune mesure et n’autorise aucune écriture.

Voir [le parcours de l’orchestrateur](ORCHESTRATOR.md), [l’usage](USAGE.md)
et [les contrôles de recette](../INSTALLATION/RECETTE.md).
