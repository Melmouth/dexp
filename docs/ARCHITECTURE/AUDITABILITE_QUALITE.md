# Comment les contrôles s'appuient sur les preuves

[Architecture](README.md) · [Investigation outillée](INVESTIGATION_OUTILLEE.md) · [Parcours d'exécution](EXECUTION.md) · [Comprendre la confiance](../INTRODUCTION/CONFIANCE_ET_PREUVES.md) · [Interpréter les rapports](../FUNCTIONNALS/EVIDENCE.md)

L'auditabilité repose sur des écritures et des vérifications déterministes du
backend. La réduction des erreurs analytiques ajoute une seconde couche :
observations typées, contrôles applicables et assertions portant sur des faits
précis. Le texte produit par le modèle n'est pas utilisé comme preuve de sa
propre exactitude.

## 1. Journaliser les opérations exécutées et leurs échecs

Le point d'entrée est `Runtime.call` dans `src/harness/core/runtime.py`.
La capacité est un objet `Capability` enregistré dans `Registry` ; il contient
notamment `handler`, `input_schema`, `output_schema`, `permission`, `read_only`,
`execution_role` et les règles de cache. Le noyau applique ce parcours :

| Opération réelle | Données utilisées ou écrites | Effet sur l'analyse |
|---|---|---|
| `_prepare_action` | Nom enregistré, arguments validés et copiés, droits, empreinte d'entrée ; clé d'idempotence pour les mutations | Un outil inconnu, des arguments hors contrat ou une permission absente échouent avant le handler. |
| `Store.claim_call` | Réservation de `call_id` dans `run_id`, arguments et rôle d'exécution ; reçu antérieur si applicable | Les appels acceptés ont une identité serveur. Une reprise idempotente peut relire un effet déjà enregistré. |
| `capability.handler(arguments, ExecutionContext)` | Accès autorisé aux services ; `record_evidence` peut conserver des observations intermédiaires | Les mesures sont produites par les adaptateurs et services, pas par un champ déclaratif du modèle. |
| Validation de `Result.data` | `output_schema`, lorsque déclaré, puis sérialisation et plafond de stockage | Un backend qui viole son contrat retourne `invalid_output_contract`. Un résultat trop grand retourne `result_storage_limit`, sans se prétendre complet. |
| `result_metadata` | `assessment.collectors.fact_references`, installé par `harness.app.create_app` | Les faits scalaires déjà observés deviennent adressables pour une évaluation ultérieure. L'absence d'instrumentation reste une limite. |
| `Store.record_evidence` puis `Store.finish_call` | Enveloppe terminale, références des preuves, résultat, statut ; échec de mutation marqué incertain | Un échec source reste consultable comme échec. Il n'est pas transformé en résultat vide ni rejoué comme une écriture sûre. |
| `_delivery_result` | Projection publique du reçu | La limite de contexte du modèle ne remplace pas le reçu conservé ; la lecture différée suit ses propres droits. |

Un refus antérieur à la réservation passe par `_reject` et un événement
`call.rejected`. Ce n'est pas une mesure source effectuée. Les retours de cache
et reprises sont identifiés par `cached` et `replayed` ; ils ne créent pas une
nouvelle date de mesure pour les observations empruntées.

Il existe aussi des refus avant l'entrée dans `Runtime.call`, par exemple quand
la porte MCP ne peut pas admettre la livraison sous le budget de contexte. Un
retour `delivery.mode="admission_refused"` peut donc ne porter aucun identifiant
de call ni preuve runtime : le handler n'a pas été exécuté. Le diagnostic de
transport ne doit pas être présenté comme une mesure enregistrée.

Le contrat `Result` est défini dans `src/harness/core/contracts.py` :
`ok`, `data`, `error`, `evidence_ids`, `run_id`, `call_id`, `cached`, `replayed`,
`warnings`, et éventuellement `methodology` et `delivery`. `Failure` porte un
`code`, un `message`, `retryable` et `details`. `to_dict()` exclut le champ privé
`backend_diagnostic` ; seul `to_journal_dict()` peut le conserver pour l'opérateur.
Les exceptions non qualifiées exposent leur type, pas leur texte potentiellement
porteur d'identifiants de connexion.

## 2. Ce qui est effectivement vérifié dans le journal

`Store.record_evidence` sérialise l'observation avec `encode` : JSON UTF-8,
clés triées, séparateurs fixes, valeurs non finies refusées. Il enregistre dans
`evidence` l'identifiant de preuve, `run_id`, `call_id`, `source`, `resources`,
les octets JSON, leur SHA-256 et l'heure. L'ordre est conservé dans
`evidence_order`. Le résultat terminal référence les preuves qui lui appartiennent.

`Store.evidence_snapshot` lit ces éléments dans une transaction. Il récupère
également les appels antérieurs nécessaires aux références de cache et de
reprise. Les limites par défaut sont 1 000 appels, 5 000 preuves, 10 000 événements
et 8 000 000 octets ; `truncated=true` signifie une couverture incomplète, pas
une autorisation de généraliser les comptes partiels.

`plugins.evidence.assess_snapshot` applique notamment les contrôles suivants :

- recalcul de SHA-256 sur les octets conservés ; JSON ambigu ou non fini refusé ;
- correspondance preuve → appel → exécution et présence de la référence dans le résultat ;
- cohérence du statut terminal avec `ok`, `error` et `finished_at` ;
- égalité entre l'enveloppe terminale enregistrée et le résultat annoncé ;
- pour une preuve empruntée au cache : même capacité, mêmes arguments, données
  compatibles et vérification de l'appel d'origine ;
- détection de référence manquante, de cycle ou de profondeur excessive ;
- comptabilisation distincte des refus, reprises, échecs, travaux en cours et
  mutations dont l'issue reste incertaine.

La formule de `traceability_score` est le nombre d'appels traçables divisé par
le nombre d'appels observés hors évaluations, multiplié par 100. Elle n'est
calculée que si le dénominateur existe et si l'instantané n'est pas tronqué.
Un appel échoué peut être parfaitement traçable : `traceable_with_failures`
est donc un résultat normal. Les refus et demandes de reprise sont présentés
séparément du dénominateur.

**Portée de SHA-256 :** détecter une divergence entre octets et empreinte dans le
journal contrôlé. Ce mécanisme n'est ni une signature d'un tiers, ni un stockage
WORM, ni une protection contre un opérateur capable de réécrire données et
empreintes. L'authenticité indépendante de la source nécessite une autre autorité.

## 3. Transformer des mesures en faits vérifiables

Le rapport d'intégrité ne suffit pas à vérifier une conclusion. Dans
`src/harness/assessment/collectors.py`, `sql_observation` construit un reçu
technique de la requête réellement exécutée :

```text
schema_version, kind="sql", query_index, source,
query_sha256, parameters_sha256, execution_status,
facts, coverage, checks, freshness, limits
```

La couverture distingue `returned_rows`, `total_result_rows`,
`source_population`, `truncated`, `receipt_truncated` et `read_snapshot`.
Une ligne retournée par `SUM(...)` n'est pas assimilée à une ligne source étudiée.
Les montants `Decimal` et les dates conservent leur représentation publique ;
une chaîne numérique n'est pas convertie implicitement pour prouver une inégalité.

`collect_observations` relit les preuves du snapshot et construit les faits
avec leurs `fact_evidence`. Pour plusieurs requêtes d'un même outil, les
préfixes `query_0.`, `query_1.`, etc. gardent des portées distinctes. Les tailles
ne sont pas additionnées comme si toutes les requêtes partageaient une population
ou une transaction. Les sorties typées de profilage, relation, métadonnées,
document, connaissance et artefact disposent aussi de collecteurs adaptés.

`fact_references` fournit au consommateur les références déjà disponibles dans
`assessment_facts`. Il ne lance pas une requête supplémentaire. Une référence
contient le chemin exact du fait et l'identifiant de preuve à réutiliser ; le
modèle ne peut pas rendre une valeur vraie en inventant un identifiant.

## 4. Une assertion fermée, pas un jugement du modèle sur lui-même

L'outil public `evidence_assess` correspond à la capacité `evidence.assess`.
Son handler prend l'instantané, calcule la traçabilité, puis appelle
`assessment.engine.evaluate(snapshot, traceability, claims=..., policy=...)`.
La politique provient de la configuration opérateur ; les arguments MCP ne
permettent pas de désactiver un contrôle d'intégrité.

Exemple de **construction** d'assertion, adapté du test d'intégration cité plus
bas. `measurement` et `ref` représentent un résultat et sa référence réels ;
ce bloc explique l'API interne et n'est pas un script à faire écrire au modèle :

```python
claim = {
    "id": "total",
    "kind": "value",
    "call_id": measurement.call_id,
    "evidence_id": ref["evidence_id"],
    "fact": ref["fact"],
    "operator": "eq",
    "expected": 35,
}
```

Le contrat de `assessment/contracts.py` admet au plus 100 assertions :
`value` avec opérateur fermé `eq/ne/lt/le/gt/ge`, ou `no_violations` avec
`population_fact`. Aucun SQL, expression Python ou programme n'est exécuté à
partir de ces champs ; `fact` est une clé de recherche opaque.

`_claim` vérifie successivement la présence de l'appel et de la preuve,
l'intégrité de l'instantané, le rattachement direct ou le cache admissible,
la fin effective de l'opération et l'existence du fait dans cette preuve.
Il compare ensuite la valeur avec les types admis. Pour `no_violations`, le
nombre de violations et la population doivent être des entiers dans la même
preuve, avec `0 <= violations <= population` et `population > 0`.

| Situation | Statut de l'assertion | Lecture métier |
|---|---|---|
| Valeur conforme, référence intègre et contrôles requis satisfaits | `supported` | L'assertion scalaire correspond à l'observation contrôlée. |
| Valeur conforme mais cache historique, couverture ou contrôle requis limité | `partially_supported` | Le fait correspond au reçu, avec une limite qui affecte son usage. |
| Valeur observée contraire à l'attendu | `contradicted` | La mesure contredit l'assertion. |
| Référence absente, opération inachevée, fait inconnu ou population non établie | `unsupported` | Le système ne dispose pas du soutien demandé. |

Le retour contient `assessment` pour le journal et `assurance` pour les
contrôles et assertions. `assurance.status=ready` signifie que le rapport est
calculé ; ses assertions peuvent encore être contredites. `policy_id`, `scope_id`
et `report_id` lient le rapport à la politique, au périmètre, aux résultats et aux
empreintes des preuves. `business_correctness_certified` reste explicitement faux.

## 5. Appliquer les bons contrôles sans créer une boucle d'audit

`_observation_checks` adapte les contrôles à `kind`, aux sous-portées et à
l'état d'exécution. Un contrôle peut être réussi, violé ou inconnu ; son
applicabilité et son caractère requis restent séparés. `_freshness` utilise
les horloges pertinentes et la politique configurée : observation du catalogue,
artefact ETL et mesure SQL ne sont pas la même date.

Le snapshot distingue `execution_role="assessment"` de `"operation"`.
L'évaluation en cours est exclue de son propre dénominateur métier ; les autres
audits restent des diagnostics séparés. Un véritable calcul encore actif rend
l'assurance `in_progress`, prioritaire dans le statut global. En l'absence de
travail encore actif, un journal non intègre rend l'assurance `unavailable`.
Dans les deux cas, l'intégrité non établie empêche de soutenir les assertions.
Aucune nouvelle requête source n'est exécutée par l'évaluateur pour embellir le
rapport. Une observation manquante doit être produite par une opération distincte.

La revue de méthode du produit est une autre couche, décrite dans
[Exécution](EXECUTION.md). `MethodologyReview.evaluate` exploite les reçus de la
demande pour déterminer les obligations et actions pertinentes. Le plan et ses
contrôles suivent les mesures identifiables : ils ne démontrent pas tous les
énoncés libres du candidat. L'interprétation de la demande utilise aussi des
règles de reconnaissance bornées, notamment pour les périodes et les intentions ;
elle n'est pas un parseur universel de toutes les demandes métier.

## 6. Comment vérifier ces garanties dans le dépôt

Ces tests utilisent des fixtures ou états locaux. Leurs noms indiquent un
contrat contrôlé, pas une recette de toutes les configurations client.

| Test ou groupe | Observation contrôlée |
|---|---|
| `tests/test_contextual_assessment_integration.py::test_sql_receipt_supports_claim_in_one_assessment_without_any_source_requery` | Une source SQLite contenant 10 et 25 donne 35 ; l'assertion 35 est soutenue, 36 est contredite. Les accès source sont remplacés par des fonctions qui font échouer le test pendant l'évaluation. |
| `tests/test_contextual_assessment_integration.py::test_operator_assessment_policy_is_closed_and_not_a_model_argument` | La politique ne peut pas être modifiée dans un appel d'évaluation. |
| `tests/test_assessment_context_engine.py::test_no_violations_needs_positive_exact_population_in_the_same_receipt` | Zéro violation sur une population vide, absente ou invalide ne prouve pas l'absence d'anomalie. |
| `tests/test_assessment_context_engine.py::test_cross_run_or_unrecorded_fact_cannot_become_evidence` | Un fait sans rattachement admissible ne devient pas une preuve. |
| `tests/test_assessment_context_engine.py::test_real_pending_measurement_is_not_hidden_by_concurrent_audits` | Les audits n'occultent pas un calcul métier réellement en cours. |
| `tests/test_evidence_assessment.py` | Intégrité, cache, reprises, corruption, refus et bornes du journal. |
| `tests/product/test_methodology_finalization.py` | Revue interne et publication de la réponse ; ces tests ne certifient pas le sens du texte produit. |

Pour reproduire la partie preuve, sans modèle ni source cliente :

```sh
uv run pytest tests/test_evidence_assessment.py \
  tests/test_assessment_context_engine.py \
  tests/test_contextual_assessment_integration.py
```

Les [critères de recette](../INSTALLATION/RECETTE.md) ajoutent les vérifications
propres à l'installation, aux identités et aux sources réellement configurées.
