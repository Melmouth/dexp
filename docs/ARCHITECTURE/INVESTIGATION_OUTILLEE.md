# Investigation outillée, revue et capitalisation

[Architecture](README.md) · [Flux complet d’une question](EXECUTION.md) · [Auditabilité et qualité](AUDITABILITE_QUALITE.md) · [Catalogue des outils](../FUNCTIONNALS/TOOLS.md)

Cette vue détaille la partie centrale du [flux d’exécution](EXECUTION.md) : comment
un appel choisi par le modèle devient une observation, comment les observations
déclenchent des vérifications ciblées et comment le serveur autorise la composition
de la réponse. Les groupes d’outils sont des capacités du **même MCP** ; ils ne sont
ni des agents indépendants, ni des connexions source exposées au modèle.

## Diagramme 2 — De l’appel d’outil à une conclusion publiable

Les flèches pleines représentent les chemins d’exécution. Les flèches pointillées
représentent les callbacks conditionnels, la lecture d’un état conservé ou un cycle
humain séparé. Le routage sélectionne les services nécessaires à l’outil appelé ;
il ne lance pas toutes les branches.

```mermaid
flowchart TD
    START["Contexte du tour admis<br/>Identité, droits, intention et budget de contexte"]
    MODEL["MODÈLE<br/>Interpréter la demande et sélectionner un outil"]

    subgraph CALL["3 · Appel par le MCP unique"]
        GATE["MCPActionGate<br/>Admission de livraison et autorité courante"]
        RUNTIME["Runtime.call<br/>Contrat, permissions, idempotence<br/>Store.claim_call"]
        HANDLER["Handler de capacité composé<br/>Services choisis selon le besoin"]
        DATA["Sources et observations<br/>Découverte · SQL · qualité · relations · lignage"]
        CONNECT["Catalogue et graphe conservés<br/>ou connecteur backend autorisé"]
        FILE["Documents et fichiers<br/>Lecture, transformation et publication versionnée"]
        KM["Connaissances gouvernées<br/>Lecture, comparaison, propositions privées"]
        EVAL["Évaluations, si appelées<br/>evidence_assess · demonstrability_score"]
        OPS["Autres capacités admises<br/>Usage, coûts, infrastructure, configuration"]
        RECEIPT["Runtime et Store<br/>Contrat de sortie, reçu terminal et preuves<br/>JSON canonique, empreintes SHA-256"]
        DELIVERY["Projection autorisée et bornée en tokens<br/>Références de lecture : harness_read_result"]

        GATE --> RUNTIME --> HANDLER
        HANDLER --> DATA --> CONNECT --> RECEIPT
        HANDLER --> FILE --> RECEIPT
        HANDLER --> KM --> RECEIPT
        HANDLER --> EVAL --> RECEIPT
        HANDLER --> OPS --> RECEIPT
        RECEIPT --> DELIVERY
    end

    subgraph REVIEW["4 · Revue du travail nécessaire"]
        SNAPSHOT["Reçus autorisés du tour<br/>Observations typées et dépendances KM"]
        METHOD["MethodologyReview.evaluate<br/>Couverture, période, population, relations,<br/>documents et capitalisation selon la demande"]
        DECISION{"Décision de revue"}
        PREPARED["InvestigationExecution.prepare<br/>Exécuter les actions entièrement préparées<br/>Dédupliquer et suivre les tentatives"]
        MISSING["Choix encore nécessaires<br/>Arguments, interprétation ou clarification"]
        FROZEN["Composition admise<br/>Gel des opportunités préparées<br/>status: scope_frozen"]
        PARTIAL["Portée partiellement vérifiée<br/>Conserver les observations et les limites"]

        SNAPSHOT --> METHOD --> DECISION
        DECISION -- "Action préparée" --> PREPARED
        DECISION -- "Choix nécessaire" --> MISSING
        DECISION -- "complete" --> FROZEN
        DECISION -- "partial" --> PARTIAL
    end

    subgraph FINAL["5 · Composition et publication"]
        ANSWER["MODÈLE<br/>Une synthèse après les contrôles ciblés"]
        COMMIT["Revue finale et garde de publication<br/>Preuves de composition, identité, droits,<br/>bail et versions documentaires"]
        UI["INTERFACE<br/>Réponse admise, réserves et livrables accessibles"]
        ANSWER --> COMMIT --> UI
    end

    HUMAN["DÉCISIONS HUMAINES KM<br/>Acceptation d’une version puis certification<br/>par un steward autorisé"]
    START --> MODEL --> GATE
    DELIVERY --> MODEL
    RECEIPT -. "Relecture autorisée" .-> SNAPSHOT
    RECEIPT -. "Résultat éligible" .-> PREPARED
    PREPARED -. "Suite préparée" .-> GATE
    PREPARED --> METHOD
    MODEL -. "Préparer / revoir" .-> METHOD
    MISSING --> MODEL
    FROZEN --> ANSWER
    PARTIAL --> COMMIT
    KM -. "Cycle humain" .-> HUMAN

    classDef ai fill:#f3e8ff,stroke:#9333ea,color:#581c87
    classDef backend fill:#e2e8f0,stroke:#64748b,color:#1e293b
    classDef tool fill:#dbeafe,stroke:#2563eb,color:#1e3a8a
    classDef proof fill:#dcfce7,stroke:#16a34a,color:#14532d
    classDef gate fill:#fef3c7,stroke:#d97706,color:#78350f
    classDef human fill:#fce7f3,stroke:#db2777,color:#831843
    class MODEL,ANSWER ai
    class START,HANDLER,CONNECT,DELIVERY,METHOD,PREPARED,MISSING,FROZEN backend
    class DATA,FILE,KM,EVAL,OPS tool
    class RECEIPT,SNAPSHOT proof
    class GATE,RUNTIME,DECISION,PARTIAL,COMMIT gate
    class HUMAN,UI human
```

Les branches « Action préparée » et « Choix nécessaire » correspondent au verdict
`continue` ; `complete` autorise la composition, `partial` conserve les limites.
Ces statuts portent sur les obligations suivies, pas sur une certification de
l'exactitude métier de toute la réponse.

Le diagramme condense les chemins d’erreur : un refus peut arriver avant
`claim_call`, une exécution peut échouer, et une livraison peut être refusée alors
que son reçu existe déjà. Une revue `partial` ne contourne jamais la garde de
publication. Le [flux complet](EXECUTION.md) décrit ces frontières et les
événements visibles. L’exécution d’une capacité n’implique pas que son résultat
soit une mesure empirique : lire un schéma, un document ou un score est une autre
nature d’observation.

## 1. Une autorité commune, plusieurs services d’exécution

Le nom public, par exemple `validate_join`, est traduit vers la capacité enregistrée
par `src/harness/transports/tool_names.py`. La sélection des
services est déjà composée côté serveur ; le modèle n’injecte ni module Python ni
handler. `ProductCapabilityComposer` (`src/harness/product/capability_pipeline.py`)
ajoute les contrats de connaissance, les interceptions documentaires, les
observations méthodologiques et le suivi des dépendances à la capacité d’origine.

| Frontière | Traitement effectif | État ou résultat transmis |
|---|---|---|
| `MCPActionGate.execute` (`src/harness/transports/approval.py`) | Réserve la place de livraison, construit l’autorité serveur, contrôle l’action et délègue au runtime. | Arguments métier séparés de l’identité et de l’idempotence du tour. |
| `Runtime.call` (`src/harness/core/runtime.py`) | Valide le contrat et les permissions, réserve par `Store.claim_call`, exécute le handler, valide la sortie. | `Result` typé : `ok`, données ou erreur, identités d’exécution et références de preuves. |
| Services du handler | Lisent le catalogue/graphe, appellent un connecteur, accèdent aux fichiers, au KM ou aux journaux selon la capacité. | Observations, mesures, propositions ou artefacts ; aucun service universel « connecteur » derrière toutes les fonctions. |
| Store du runtime | Conserve le résultat terminal et ses preuves avant de livrer la projection. | Octets JSON canoniques et SHA-256 ; succès, échec, cache et reprise restent distingués. |
| Porte de livraison | Réadmet l’accès au résultat puis applique la projection autorisée sous le budget de contexte. | Résultat compact, limites et références de relecture sans réexécution de la source. |

La lecture seule concerne les accès source des outils de consultation. Les appels
écrivent néanmoins leurs journaux ; `file_write`, `km_add` et les capacités de
configuration ont des effets explicites. Une mutation exige sa permission et son
idempotence ; son éventuelle préautorisation vient du serveur. Le fonctionnement
des [connecteurs](SOURCES.md) et les [règles documentaires/KM](CONNAISSANCES_DOCUMENTS.md)
restent séparés de cette chaîne commune.

SHA-256 permet de comparer les octets conservés à leur empreinte. Ce journal
n’est ni un stockage WORM ni une attestation indépendante de la source : un acteur
capable de réécrire à la fois les données et les empreintes est hors de cette
garantie. Les contrôles d’intégrité sont décrits dans
[Auditabilité et qualité](AUDITABILITE_QUALITE.md).

## 2. Les familles d’outils alimentent la même revue

Les noms ci-dessous sont les noms publics MCP. Les droits, le profil et les
sources peuvent réduire ce catalogue : `harness_capabilities` donne les outils
effectivement admis, leurs paramètres et leurs contrats détaillés. Le
[catalogue fonctionnel](../FUNCTIONNALS/TOOLS.md) garde la liste complète et les
permissions de modification ; cette table explique la circulation des résultats.

| Famille | Outils caractéristiques | Service et portée des observations |
|---|---|---|
| Découverte et métadonnées | `harness_capabilities`, `catalog_status`, `describe_schema`, `search_columns`, `search_columns_batch`, `find_columns`, `column_index_stats` | Registre des capacités et catalogue des sources autorisées. Les types, commentaires et relations déclarées ne sont pas une mesure des données. |
| Relations et jointures | `find_join_columns`, `validate_join`, `check_cardinality`, `check_orphans` | Candidats de rapprochement puis mesures sur une définition précise : clés, conditions, filtres, grains et temporalité. Une mesure binaire ne démontre pas la conservation de toute la population d’un traitement ETL. |
| SQL et échantillons | `execute_sql`, `execute_sql_batch`, `smart_sample` | Exécution via le backend de la source. `returned_rows` est distinct de `source_population` ; troncature, échantillonnage et limites de couverture restent explicites. |
| Qualité | `profile_table`, `profile_column`, `audit_table`, `check_duplicates`, `check_nulls`, `check_scd2_consistency`, `value_distribution`, `check_freshness` | Contrôles adaptés à la cible. Les résultats conservent les mesures et populations observées ; la fraîcheur d’une table n’est pas la fraîcheur de son catalogue. |
| Lignage et transformations | `etl_search`, `etl_lineage`, `etl_trace_column`, `etl_trace_data`, `etl_impact`, `etl_inspect_flow`, `etl_inspect_processor`, `etl_get_sql`, `etl_search_sql` | Graphe et transformations issus des connecteurs. Une dépendance n’est pas une jointure ; un lignage de tables ne prouve pas un lignage de colonnes. Une expression DAX observée n’est pas un calcul DAX exécuté. |
| Code et documents existants | `repository_list`, `repository_read`, `repository_search`, `file_inspect`, `file_read`, `file_search` | Périmètre documentaire autorisé et versions accessibles. Lire du code établit une intention de transformation ; vérifier ses effets exige une mesure adaptée. |
| Livrables | `file_write`, `file_join`, `export_query_to_file`, `document_render` | Transformation de fichiers, export ou rendu par les services documentaires. Publication versionnée et contrôles d’empreintes ; les documents peuvent être produits pendant le tour avant la réponse finale. |
| Connaissances | `km_lookup`, `km_list`, `km_stats`, `km_find_path`, `doc_lookup`, `doc_search`, `doc_search_batch`, puis `km_add`, `doc_add` | Lecture gouvernée, comparaison avec l’existant et propositions privées. Une proposition n’est ni une acceptation ni une certification. |
| Évaluation et observabilité | `evidence_assess`, `demonstrability_score`, `usage_session_cost`, `usage_report`, `usage_top_sessions`, `usage_compare_codeburn`, `cost_lookup`, `cost_rse_report`, `perf_report`, `infra_check` | Lecture des preuves, registres et paramètres disponibles. Ces rapports ont leurs propres portées ; ils ne sont pas des étapes systématiques entre chaque outil et la réponse. |

Les outils complémentaires de maintenance, de qualité, de contexte protégé et de
configuration figurent dans le catalogue fonctionnel. Leur présence ne constitue
pas une autorisation de démarrer l’infrastructure d’un client ou d’élargir les
droits du modèle.

## 3. Comment un résultat devient du travail ciblé

`tool_methodology.wrap` (`src/harness/product/tool_methodology.py`) enrichit les
sorties par des observations structurées. Il ne demande pas au modèle de valider
son propre texte. Les ressources, relations, mesures, couverture et suites
possibles sont portées par le résultat et relues depuis les reçus autorisés.

Dans `src/harness/product/turn_execution.py`,
`observe_investigation` intervient pour le rôle principal après un résultat réussi
de rôle `metadata`, `measurement`, `knowledge_read`, `proposal` ou `artifact`,
hors découverte seule. Il appelle `InvestigationExecution.prepare(execute,
seal=False)` avant de rendre le résultat au modèle. L’observateur fournit ainsi
le travail préparé par les outils sans attendre une nouvelle consigne rédigée par
le modèle. Il ne s’applique pas à tous les appels sans distinction.

La revue `MethodologyReview.evaluate` (`src/harness/product/methodology_review.py`)
met en regard la demande et les observations : les affirmations impliquées
requièrent-elles une mesure, sur quelles ressources et quelle période, avec quel
grain ou quelles relations ? Elle produit `pending`, `advisory`, la couverture
et un `investigation_plan` versionné. `partition_work` sépare les obligations
nécessaires des opportunités de capitalisation. Une demande explicite de
capitalisation peut rendre ce travail nécessaire ; une opportunité facultative
ne retient pas une réponse métier déjà vérifiée.

`InvestigationExecution.prepare` (`src/harness/product/investigation_execution.py`)
n’exécute que les actions préparées dont le nom est admis et les arguments sont
complets. Les lectures admissibles sont déclarées par `_READ_ACTIONS` ; les
propositions passent par leurs contrats dédiés. Le coordinateur ne fabrique pas
un grain, du SQL ou une conclusion pour compléter un argument manquant.

```text
revue des reçus sous les droits courants
→ sélection d’une action préparée non tentée
→ événement internal.investigation.action : started
→ même MCPActionGate, mêmes permissions et même runtime
→ événement completed ou failed avec références du reçu
→ nouvelle revue des dépendances
```

L’identité de l’action et celle de l’opportunité empêchent les dépôts en double
liés au renouvellement d’un jeton d’assistance. Une tentative dont l’issue est
incertaine après interruption n’est pas rejouée aveuglément. Les appels préparés
utilisent `_execute_prepared`, qui ne réinvoque pas l’observateur : les suites ne
s’auto-appellent pas récursivement.

Le retour au modèle reste nécessaire pour les choix sémantiques non résolus.
Une revue sans progrès ou sans action applicable peut produire `partial` ; elle
ne convertit pas une absence de contrôle en succès. Le plan porte explicitement
`semantic_completeness_certified=false` et `business_correctness_certified=false` :
il mesure les obligations instrumentées, pas la vérité de toute phrase possible.

## 4. Trois contrôles distincts, pas trois étapes obligatoires

| Mécanisme | Déclenchement | Ce qu’il vérifie |
|---|---|---|
| `MethodologyReview` | Callbacks serveur pendant la préparation et à la finalisation. | Couverture des obligations analytiques du tour à partir de la demande, des observations typées et des permissions courantes. |
| `evidence_assess` | Appel de capacité MCP. | Intégrité et traçabilité du périmètre de preuves demandé ; évaluation des assertions fermées fournies contre les faits enregistrés. |
| `demonstrability_score` | Appel de capacité MCP. | Diagnostic historique à cinq dimensions : provenance, qualité des mesures, perte d’information, fraîcheur, reproductibilité. Une couverture insuffisante peut rendre le score global non calculable. |

Il n’existe pas de chaîne systématique
`MethodologyReview → evidence_assess → demonstrability_score` dans la revue
produit. Le passage de la revue ne suppose donc pas qu’un score ait été calculé,
et un score élevé ne remplace pas les mesures nécessaires à la question.

Dans `assessment/contracts.py` (`src/harness/assessment/contracts.py`), une
assertion `value` lie un fait conservé à une valeur attendue avec l’opérateur
`eq`, `ne`, `lt`, `le`, `gt` ou `ge`. Une assertion `no_violations` lie le nombre
d’anomalies à son `population_fact`. Le
`moteur d’évaluation` (`src/harness/assessment/engine.py`) exige, pour cette
dernière, des comptes entiers de la même preuve, une population strictement
positive et `0 ≤ anomalies ≤ population` avant de conclure à l’absence d’anomalie.
Cela n’interdit pas une requête retournant zéro ligne ou un constat de population
vide ; cela interdit de transformer ce vide en contrôle positif de conformité.

L’évaluation relie `call_id`, `evidence_id` et la clé du fait. Aucun de ces champs
n’est une expression Python ou SQL à exécuter. Le résultat distingue notamment
une assertion étayée, contredite, partiellement étayée ou non prise en charge.
Les chaînes numériques ne deviennent pas implicitement des décimaux exacts pour
valider une comparaison. Voir les exemples et limites dans
[Auditabilité et qualité](AUDITABILITE_QUALITE.md) et
[Évaluation fonctionnelle des preuves](../FUNCTIONNALS/EVIDENCE.md).

## 5. Capitaliser et produire les livrables avant de conclure

Une relation observée dans une transformation peut alimenter un contrôle
`validate_join`. Si le contrôle et la portée le permettent, son résultat prépare
une assistance de dépôt. La suite autorisée peut comparer le KM puis appeler
`km_add` avec cette assistance ; le dépôt revérifie l’autorité et la référence
avant de créer la proposition. Une mesure négative reste une contre-preuve, pas
une relation réputée valide.

Pour les annotations, le travail préparé conserve le fait, son périmètre et ses
preuves. La comparaison utilise notamment `doc_lookup(for_proposal=true)`.
Un doublon exact retrouve la connaissance existante ; une variante proche
nécessite la comparaison des versions et une justification de nouveauté.
Les scopes schéma, table, colonne et données ne sont pas interchangeables.
Les règles complètes sont décrites dans
[Connaissances et documents](CONNAISSANCES_DOCUMENTS.md) et
[Gouvernance du KM](../FUNCTIONNALS/KNOWLEDGE.md).

La publication d’un fichier suit elle aussi son propre contrôle : source admise,
empreinte attendue, transformation, artefact privé et version publiée. Le reçu
de cet outil précède la réponse finale qui le référence. Une erreur de réponse
ou de transport ne signifie pas que le fichier déjà publié a disparu ; il faut
relire son reçu au lieu de recréer aveuglément le livrable. Le PDF conserve le
lien vers sa version Markdown ; l’interface regroupe les versions d’une même
sortie sans détruire leur historique.

Le dépôt privé autorisé et la publication documentaire admise n’exigent pas un
accord supplémentaire dans le chat. L’acceptation et la certification sont des
commandes humaines distinctes, par les routes
`POST /api/v1/workspaces/{workspace_id}/knowledge/{item_id}/decisions` et
`POST /api/v1/workspaces/{workspace_id}/knowledge/{item_id}/certification`
de `src/harness/product/knowledge_routes.py`.
Les noms de compatibilité `doc_confirm`, `doc_delete` et `km_delete` ne sont pas
des outils de certification publiés au modèle dans le parcours produit gouverné.

## 6. Terminer sans réécritures successives

À l’admission de la composition, `seal_scope()` conserve une entrée
`internal.investigation.action` portant `status="scope_frozen"`, les lectures
locales et les identités d’opportunités autorisées. Ce n’est ni un verrou des
données source ni un booléen universel prouvant que toutes les relations du
datalake ont été auditées. Les opportunités facultatives ne peuvent plus étendre
la préparation ; les obligations nécessaires restent suivies.

`BusinessAnswerDraft` (`src/harness/product/methodology_continuation.py`) lie
la composition à une empreinte des preuves analytiques et des connaissances
consommées. Un changement pertinent pendant la composition peut produire
`evidence_changed_during_composition` et une conclusion partielle ; il ne
déclenche pas une nouvelle synthèse complète en boucle. Les permissions et
versions documentaires sont ensuite recontrôlées jusqu’à la transaction de
publication décrite dans [Exécution](EXECUTION.md).

La projection compacte ne remplace pas le résultat conservé. `harness_read_result`
relit une portion autorisée du résultat, avec ses références et sa couverture,
sans rejouer la requête source. Le reçu lui-même reste soumis à une limite de
stockage : un dépassement produit `result_storage_limit`, pas la promesse d’un
résultat complet disponible ailleurs.

## Contrats de non-régression correspondants

| Contrat | Tests techniques |
|---|---|
| Préparation, périmètre, déduplication et reprise des actions | `tests/product/test_investigation_execution.py`, `tests/product/test_investigation_exploration_scope.py` |
| Passage par le MCP et contrôles méthodologiques | `tests/product/test_investigation_mcp_pipeline.py`, `tests/product/test_methodology_review.py` |
| Assertions contre les faits et populations | `tests/test_assessment_context_engine.py`, `tests/test_contextual_assessment_integration.py` |
| Livraison bornée et relecture du résultat conservé | `tests/test_stored_result_model_delivery.py`, `tests/test_runtime_delivery_incidents.py` |
| Composition unique et garde de publication | `tests/product/test_methodology_finalization.py`, `tests/product/test_answer_publication_boundary.py`, `tests/product/test_file_publication_boundary.py` |

Ces tests vérifient des contrats techniques. Ils ne remplacent pas la recette
d’une source, d’un fournisseur de modèle et d’une configuration client réels.
