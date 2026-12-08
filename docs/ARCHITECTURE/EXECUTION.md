# Exécution d’une question et composition de la réponse

[Architecture](README.md) · [Investigation outillée](INVESTIGATION_OUTILLEE.md) · [Interfaces](INTERFACES.md) · [Orchestrateur fonctionnel](../FUNCTIONNALS/ORCHESTRATOR.md) · [Preuves](../FUNCTIONNALS/EVIDENCE.md)

Cette page suit le chemin `POST messages → tâche → modèle → MCP → capacité →
revue → événement final`. Les noms Python sont relatifs à `src/harness/`, sauf
mention contraire. Les objets d’identité et les callbacks décrits ci-dessous
sont construits par le backend ; ce ne sont pas des paramètres fournis par le LLM.

## Vue 1 — De la question à la réponse publiée

Ce diagramme décrit le **serveur produit** et ses clients web/bureau. Le noyau
MCP utilisé seul ne possède pas ces routes HTTP ni cette orchestration de tâches.
Les boîtes représentent des responsabilités ; elles ne désignent pas toutes un
processus distinct. Bleu : client ; gris : backend ; violet : modèle ; orange :
décision ou contrôle. Les traits pointillés portent des événements ou des suites
conditionnelles, pas une étape obligatoire de chaque appel.

```mermaid
flowchart TD
    U(["Utilisateur"])
    subgraph S1["1 · Réception et création de la tâche"]
        A["Interface web / Electron<br/>Question et références documentaires"]
        B["POST messages<br/>Identité, accès et binding modèle"]
        C["Résolution des documents<br/>Versions fixées dans message_context"]
        D["ProductStore.create_task<br/>Idempotence et task_id durable"]
        E["HTTP 202<br/>task_id, status, replayed"]
        A --> B --> C --> D --> E
    end
    subgraph S2["2 · Attribution et préparation"]
        F["Combiné : tâche asyncio<br/>Distribué : claim_dispatch et bail renouvelé"]
        G["TurnExecutor<br/>Réadmission, permissions, classify_intent"]
        H["Contexte modèle<br/>Historique, ancre, documents, outils, budget tokens"]
        F --> G --> H
    end
    subgraph S3["3 · Investigation par le MCP unique"]
        I["Modèle IA<br/>Interprétation et choix des outils"]
        J["MCP privé · MCPActionGate<br/>Autorité et admission de livraison"]
        K["Runtime.call → Store.claim_call<br/>Contrats, permissions, idempotence"]
        L["Handler composé<br/>Catalogue, mesures, KM ou documents"]
        M["Résultat / échec conservé<br/>Reçus canoniques et empreintes SHA-256"]
        N["Projection sous budget<br/>Lecture différée : harness_read_result"]
        I --> J --> K --> L --> M --> N
        N --> I
    end
    subgraph S4["4 · Préparation et revue méthodologique"]
        P["InvestigationExecution / MethodologyReview<br/>Reçus autorisés, plan et actions préparées"]
        R{"Décision sur les<br/>obligations suivies"}
        T["Composition admise<br/>Gel des opportunités : scope_frozen"]
        P --> R
        R -- "complete" --> T
    end
    subgraph S5["5 · Composition et publication"]
        V["Modèle IA<br/>Une synthèse finale admise"]
        X{"Revue du candidat<br/>Composition encore valide ?"}
        Z["Résultat partiel explicite<br/>Pas de nouvelle synthèse en boucle"]
        W["Commit serveur<br/>Droits, identité, binding, échéance,<br/>garde documentaire et bail si applicable"]
        Y["Événement assistant.final<br/>methodology_status : complete ou partial"]
        AB["Interface<br/>Réponse, outils et documents autorisés"]
        V --> X
        X -- "Oui" --> W
        X -- "Non" --> Z
        Z --> W --> Y --> AB
    end
    STREAM["GET stream<br/>SSE autorisé, reprise par curseur"]
    ERROR["Refus, échec ou interruption<br/>Pas de publication réussie inventée"]
    U --> A
    D -- "Tâche neuve" --> F
    E -. "SSE séparé" .-> STREAM
    H --> I
    N -. "Résultat éligible" .-> P
    I -- "Préparer / revoir" --> P
    P -. "Suite préparée" .-> J
    R -- "continue" --> I
    R -- "partial" --> Z
    T --> V
    M -. "Outils" .-> STREAM
    Y -. "Réponse finale" .-> STREAM
    STREAM -. "Événements" .-> AB
    W -- "Refus" --> ERROR
    ERROR -. "Erreur autorisée" .-> AB

    classDef client fill:#dbeafe,stroke:#2563eb,color:#1e3a8a
    classDef backend fill:#f1f5f9,stroke:#475569,color:#0f172a
    classDef ai fill:#f3e8ff,stroke:#9333ea,color:#581c87
    classDef gate fill:#fef3c7,stroke:#d97706,color:#78350f
    class U,A,AB client
    class B,C,D,E,F,G,H,J,K,L,M,N,P,T,Y,STREAM backend
    class I,V ai
    class R,X,Z,W,ERROR gate
```

Le détail de la boucle, les familles d'outils et les écritures documentaires/KM
sont dans la [vue 2 — investigation outillée](INVESTIGATION_OUTILLEE.md).
`evidence_assess` et `demonstrability_score` sont des capacités que cette boucle
peut appeler ; ce ne sont pas deux étapes imposées entre chaque résultat et la
revue. Les fichiers et propositions KM sont produits par des appels d'outils
pendant le travail, et non par une procédure lancée après `assistant.final`.

La branche partielle reste soumise aux mêmes droits de publication. Un refus
d'autorité peut donc empêcher de livrer même une réponse partielle. Le contrôle
`X` représente la revue analytique et le protocole de composition ; la transaction
`W` ne réexécute pas les sources et ne constitue pas un audit cryptographique
exhaustif de toutes les preuves.

## Repères de lecture du flux

| Frontière | Entrée → sortie concrète | Autorité et persistance |
|---|---|---|
| Admission HTTP | `MessageCreate` → `task_id`, `status`, `replayed` | Session et binding autorisés ; versions documentaires dans le contexte de tâche. |
| Attribution | Tâche → `TurnExecutor.run()` | Le mode distribué réserve propriétaire/génération et renouvelle le bail ; le mode combiné utilise une coroutine locale. |
| Appel d'outil | Nom public + arguments → `Result` | Le MCP transmet une identité serveur ; le runtime conserve appel, statut et preuves. |
| Préparation analytique | Reçus + question + permissions → plan et suites préparées | `internal.methodology.review` et `internal.investigation.action` conservent les décisions ; aucun champ libre du modèle ne vaut mesure. |
| Composition | Verdict + candidat → texte complet ou partiel | Le protocole suit la composition admise et l'empreinte analytique ; il ne fait pas du champ `complete` une certification métier. |
| Publication | Texte final + précondition → événement durable | `ProductStore.event` applique la garde de transaction avant l'insertion ; SSE et historique relisent ensuite cet événement. |

## 1. Transformer un message en travail durable

Dans `product/app.py`, la route
`POST /api/v1/sessions/{session_id}/messages` reçoit un `MessageCreate` : texte,
clé d’idempotence et références documentaires. Elle effectue, dans cet ordre :

1. `owned_session(..., execute=True)` autorise l’usage de la conversation.
2. `store.binding(session['binding_id'])` retrouve la sélection de connexion,
   modèle et options. `providers.authorize_binding(binding)` la réadmet ; une
   continuité native non vérifiée peut imposer une nouvelle conversation.
3. `documents.resolve_references()` résout les références saisies ;
   `documents.prepare_message()` fixe les versions visibles des pièces jointes.
4. `store.create_task()` enregistre le travail avec la clé de requête, l’acteur,
   le contexte documentaire et les plafonds de concurrence configurés.
5. La route renvoie HTTP 202 avec `task_id`, `status` et `replayed`. Un nouvel
   envoi de même identité ne signifie pas une nouvelle inférence.

Le flux SSE est une **autre requête**, `GET /api/v1/sessions/{session_id}/stream`.
Il peut déjà être ouvert lorsque le message est envoyé. Il transporte des
événements autorisés et accepte un curseur de reprise (`after` ou
`Last-Event-ID`) ; le POST n'ouvre pas lui-même ce flux. La création de tâche
idempotente et la relecture SSE évitent deux rejeux différents : refaire la
demande métier et réexécuter le travail pour restaurer l'affichage.

En exécution locale combinée, une tâche neuve démarre par
`asyncio.create_task(run_task(...))`. En mode distribué, `ProductDispatcher`
acquiert le travail via `store.claim_dispatch()`. Le claim porte une génération
et un propriétaire ; `renewed_dispatch_lease()` renouvelle le bail toutes les
`max(1, ttl / 3)` secondes. Si le renouvellement ou la réadmission échoue, il
annule la coroutine. `execution_lease()` transmet l’identité de propriétaire aux
écritures protégées. Le dispatcher ne déduit pas la fin du travail d’une socket
fermée : le statut dans le store est l’autorité.
Le mode combiné peut aussi utiliser le dispatcher pour l’extraction documentaire
en arrière-plan ; cela ne change pas l’attribution locale du tour conversationnel.

## 2. Construire le contexte du tour

`context/contracts.py` définit la projection des contrats réellement présentés
au modèle : nom, description et schéma d’entrée. Les schémas de sortie et les
métadonnées MCP restent disponibles sur le transport, sans être comptés comme
entrée LLM. Le calcul conserve une estimation prudente quand le moteur n’a pas
encore fourni de mesure. Les réservations pour les résultats restent distinctes.

Les observations natives de consommation portent tâche, binding, modèle,
génération et séquence ; une observation étrangère ou tardive ne libère pas de
réserve. Ces identifiants de contrôle sont retirés de la projection utilisateur.
Pour une ancienne liaison sans sélection explicite, `effective_context_model_id`
provient du profil résolu par le serveur, jamais de l’observation reçue. Après
la première observation qualifiée, une valeur inférieure ne libère de place
qu’après une frontière de compaction explicite ; un précontrôle API portant sur
la requête complète peut également recalculer son propre budget.
`context_recovery.py` autorise au plus une continuation par tâche après un refus
de contexte prouvé antérieur à l’allocation/exécution et une observation plus
récente ayant corrigé le budget. La capacité de livraison doit alors atteindre
`MINIMUM_DELIVERY_TOKENS`, soit 4 096 tokens ; les réservations et la marge du
modèle restent déduites. Le reçu `internal.context.recovery` consomme
durablement cette possibilité, y compris après redémarrage. L’action conserve
ses arguments, son run et sa clé d’idempotence. Aucun appel SDK bloquant n’est
attendu à l’intérieur du MCP, aucun effet exécuté n’est rejoué et aucun modèle
n’est substitué. L’interface présente ce refus comme un incident, sans l’ajouter
au compteur des consultations exécutées.

`TurnExecutor.run()` appelle `_execute()` puis ferme le MCP de la tâche dans son
`finally`. Avant l’envoi au modèle, `_execute()` réalise les opérations suivantes.

| Appel réel | Objet préparé ou contrôle |
|---|---|
| `admit_turn(store, config, user)` | Vérifie révocation et expiration de l’identité ; fixe `principal_issued_at`, `principal_expires_at` et `turn_expires_at`. |
| `admin.effective(user_id, workspace.id)` | Fixe les permissions effectives du tour ; les arguments d’un outil ne peuvent pas ajouter un droit. |
| `classify_intent(task['text'])` | Prépare les revendications/livrables suivis, la famille analytique et l’éventuelle interdiction de capitaliser. Cette classification n’est pas une compréhension sémantique exhaustive. |
| `history.model_messages(..., exclude_task=tid)` | Assemble l’historique visible ; conserve la couverture de lecture séparément des messages. |
| `build_anchor(messages, text)` et `ContextPolicy.from_binding()` | Préparent l’ancre de travail, la fenêtre modèle et la réserve de contexte configurée. |
| `documents.prepare_message()` puis comparaison au contexte enregistré | Refuse `document_version_changed` si une pièce jointe a changé depuis l’admission. |
| `broker.public_catalog(context)` puis `prepare_model_context()` | Donnent les outils admis et le raccordement au MCP privé de ce tour. |

Le contexte contient notamment `tenant_id`, `workspace_id`, `session_id`,
`binding_id`, `task_id`, `permissions`, `sources` et le rôle. Les services
`ProductStore`, `AdminService` et `MCPBroker` restent dans `TurnDependencies` ;
ils ne sont pas sérialisés dans le prompt. Les adaptateurs reçoivent aussi des
callbacks de confiance : `review_final`, `prepare_answer`, `await_children` et
les checkpoints lorsque le travail possède un bail.

`providers.send(context, prompt, emit)` est borné par le temps restant jusqu’à
`turn_deadline(context)`. Une expiration déclenche `providers.cancel(tid)`, un
événement d’erreur puis `task_state(..., 'interrupted', 'deadline_exceeded')`.
Une révocation est recontrôlée pendant l’exécution ; l’admission initiale n’est
pas un droit permanent.

## 3. Exécuter un outil par la même chaîne d’autorité

```mermaid
sequenceDiagram
    participant M as Adaptateur modèle
    participant G as MCPActionGate
    participant R as Runtime
    participant H as Handler composé
    participant S as Stores et services
    M->>G: Nom public et arguments
    G->>G: Réserver la livraison et réadmettre l’identité
    G->>R: call(nom interne, arguments, contexte serveur)
    R->>R: Valider contrat, permissions et idempotence
    R->>S: claim_call
    R->>H: handler(arguments, ExecutionContext)
    H-->>R: Result typé
    R->>R: Valider output_schema et plafond de stockage
    R->>S: record_evidence puis finish_call
    R-->>G: Reçu conservé
    G->>G: Suites préparées puis projection autorisée
    G-->>M: Résultat livré et références de lecture
```

`RuntimeBridge.inspect_scope()` refuse notamment un état partagé entre deux
espaces, un répertoire public contenant un état privé, une différence entre les
sources déclarées de l’espace et celles de sa configuration, ou des permissions
non explicites. `MCPBroker` compose ensuite le runtime de l’espace avec
l’autorité du tour. Le nom public est traduit vers le nom de capacité enregistré
par `transports/tool_names.py` ; il n’autorise aucun import à la demande.

Dans `transports/approval.py`, `MCPActionGate.execute()` enchaîne :

```text
result_delivery.begin()
→ _execute(...)                       # contrôle et Runtime.call
→ result_observer(...)                # travail backend préparé, si applicable
→ _authorized_projection(...)          # droits courants et matérialisation
→ runtime.model_delivery(...)          # projection sous budget de contexte
→ result_delivery.end(...)
```

`Runtime.call()` appelle `_prepare_action()`, réserve le call avec
`Store.claim_call()`, puis exécute le handler sous `execution_guard`. Il valide
`Result.data` contre `Capability.output_schema`. Une sortie invalide devient
`invalid_output_contract`, avec diagnostic privé séparé ; elle ne traverse pas
le MCP comme donnée métier. `record_evidence()` et `finish_call()` conservent
le résultat avant la livraison au modèle. Une erreur d’adaptateur non typée est
rendue comme `execution_failed`, avec son type d’exception mais sans son texte
potentiellement secret.

Deux formes de réutilisation sont distinctes : `replayed=true` signifie qu’une
action idempotente retrouve son reçu ; `cached=true` signifie qu’une lecture
retrouve une entrée de cache autorisée. Une mutation tentée invalide ses tags
même en cas d’échec. Une mutation échouée est terminée comme incertaine, pas
rejouée automatiquement.

## 4. Ajouter les comportements produit sans créer un second moteur

`ProductCapabilityComposer.build()` applique à la `Capability` d’origine les
intercepteurs suivants lorsqu’ils sont pertinents. `CapabilityPipeline.build()`
refuse un intercepteur qui change son nom public interne.

| Ordre de composition | Effet concret |
|---|---|
| `knowledge.read_contract` → `knowledge.authority` → `knowledge.proposal_contract` | Adapter les lectures/propositions au KM gouverné ; l’interception reçoit le binding serveur et la clé d’idempotence. |
| `documents.read` → `documents.collection` → `documents.publish` | Résoudre les documents de conversation et publier les sorties par les services produit. |
| `methodology.observe` | Enrichir le résultat par des observations méthodologiques structurées via `tool_methodology.wrap()`. |
| `knowledge.dependencies` | Enregistrer les versions de connaissances réellement exploitées dans la sortie. |
| `knowledge.cache_scope` | Désactiver le cache de capacité dans cette composition gouvernée. |
| `result.output_contract` | Rattacher le schéma de sortie commun si la capacité n’en déclare pas déjà un. |

Les wrappers de handler s’exécutent de l’extérieur vers l’intérieur, donc dans
l’ordre inverse de leur ajout ; les transformations de contrat ne sont pas des
appels métier. Le runtime conserve l’autorisation, l’idempotence et le journal
pour le handler résultant. La chaîne décrite passe par `Runtime.call()` ; une
extension backend de confiance doit respecter cette frontière. Ces wrappers ne
constituent pas un confinement de tout code Python ajouté par un opérateur.

## 5. Déterminer les vérifications à effectuer

`MethodologyReview.evaluate(records, permissions=..., available_tools=...,
candidate=..., preflight=...)` travaille sur les reçus autorisés relus par
`broker.methodology_snapshot()`. Il rapproche leur sémantique déclarée, la
question et les ressources observées. `partition_work()` sépare les obligations
nécessaires des opportunités utiles. `build_plan()` produit un plan versionné,
conservé dans l’événement privé `internal.methodology.review`.

Extrait illustratif de la **forme réelle**, sans résultat de recette :

```json
{
  "schema_version": 1,
  "authority": "authenticated_request_and_authorized_receipts",
  "question": {
    "text": "Comment ces objets sont-ils reliés ?",
    "authority": "authenticated_user_request",
    "semantic_decomposition": "orchestrator_responsibility",
    "semantic_completeness_certified": false
  },
  "scope": {"resources": [], "operations": []},
  "required": [],
  "opportunities": [],
  "readiness_scope": "bounded_necessary_investigation",
  "readiness": "collecting",
  "answer_composition_allowed": false,
  "business_correctness_certified": false
}
```

Une obligation complète possède notamment `id`, `kind`, `priority`, `basis`,
`blocking_business`, `dependencies`, `actions` et `requires_arguments`. Le plan
porte aussi couverture de période, population, données, fichiers et
capitalisation. Son `fingerprint` dépend de son contenu ; une revue identique
n’incrémente pas `revision`. Le texte d’un modèle affirmant « vérifié » ne
remplace pas un reçu de mesure.

Les décisions de revue sont `continue`, `complete` ou `partial`. `complete`
signifie que les obligations suivies sont résolues ; les deux champs
`*_certified=false` indiquent explicitement cette portée. Ils n'imposent pas à
eux seuls la sémantique de tout texte libre rédigé ensuite. Un grain, une période
ou une interprétation absents peuvent encore
exiger une décision sémantique du modèle ou de l’utilisateur.

## 6. Faire le travail préparé côté backend

`observe_investigation()` intervient après une sortie réussie de rôle metadata,
measurement, knowledge_read, proposal ou artifact, hors découverte seule. Il
appelle `InvestigationExecution.prepare(execute, seal=False)`. Cette méthode :

1. relit la revue sous un verrou `asyncio.Lock` ;
2. prend les actions à arguments complets de `prepared_actions()` ;
3. inscrit `started` dans `internal.investigation.action` **avant** l’appel ;
4. exécute avec la clé `investigation:<task_id>:<action_key>` ;
5. inscrit `completed` ou `failed`, le code d’erreur et les références de reçu ;
6. réévalue les dépendances avant l’action suivante.

`MCPActionGate._execute_prepared()` utilise `_execute()` et la projection
autorisée, mais ne réinvoque pas l’observateur : pas de récursion de suites
préparées. Le résultat complet reste journalisé ; le résumé retourné au LLM
contient des références `harness_read_result`. Les appels sont séquentiels à ce
niveau ; les outils composites peuvent paralléliser leurs mesures indépendantes.

L’identité d’action déduplique le travail déjà tenté ; l’identité d’opportunité
évite un nouveau dépôt du même fait lorsque son jeton d’assistance change. À la
reprise, un ancien `started` sans reçu certain ne devient pas une autorisation
de rejouer. Une exploration proactive ne peut ouvrir que les relations retenues
au début de cette préparation, pas toutes les branches qu’elle découvre.

## 7. Publier une seule synthèse, sous autorité courante

`TurnExecutor.emit()` conserve un `assistant.final` fournisseur comme candidat.
Les deltas finaux passent par `assistant.candidate.delta` ; seul le serveur
attribue `publication_ready` et l’identifiant stable `answer:<task_id>`. Un
fournisseur ne peut pas publier lui-même un événement de décision KM ou un
nouveau message utilisateur : ces trames deviennent des événements internes.

Quand la composition admise commence, `seal_scope()` persiste `scope_frozen` :
les opportunités facultatives ne peuvent plus étendre le travail. Les actions
nécessaires et les limites restent suivies. `BusinessAnswerDraft.observe()`
prépare une unique composition après les contrôles ; si les preuves changent
pendant celle-ci, il dégrade en `partial` avec
`evidence_changed_during_composition`, sans relancer des synthèses complètes.

Avant `store.event(..., 'assistant.final', ...)`, le coordinateur attend la
barrière des sous-tâches, réadmet les droits et recontrôle les versions de
fichiers. `AnswerPublicationPrecondition` vérifie **dans la transaction de
l’événement** permissions, connexion, conversation, binding, révocation,
échéance et garde documentaire. La revue analytique et cette garde de commit
ont des fonctions différentes : vérifier des preuves ne donne pas le droit de
les publier à un acteur dont l’accès vient d’être révoqué.

Le marqueur persistant est un événement d'action avec
`status="scope_frozen"`, `read_keys` et `opportunities` ; ce n'est pas un booléen
universel désactivant les outils. Le gel borne les opportunités facultatives.
Les obligations nécessaires restent admissibles, mais leur apparition après le
début de composition peut imposer un résultat partiel plutôt qu'une réécriture.

`business_evidence_fingerprint()` porte sur les reçus analytiques, les
dépendances de connaissances consommées et les permissions. Il exclut les offres
de capitalisation transitoires et les contrôles sans observation analytique.
Une nouvelle proposition KM ne suffit donc pas à invalider une réponse métier.
Cette empreinte et le contrôle SHA-256 des preuves répondent à deux questions
différentes : « la base de composition a-t-elle changé ? » et « ces octets
correspondent-ils au reçu enregistré ? ». Aucun des deux ne certifie le sens de
toute phrase libre du modèle.

Les observations restent auditables même si la livraison échoue. La reprise SSE
relit des événements ; elle n’exécute pas à nouveau le SQL. Voir les contrats
[Interfaces](INTERFACES.md), [Persistance](PERSISTENCE.md) et
[connaissances/documents](CONNAISSANCES_DOCUMENTS.md).

## Vérifications du contrat

Les assertions de `tests/product/test_investigation_execution.py` couvrent
notamment les actions préparées, le gel des opportunités, la comparaison partagée
et la capitalisation d’une relation mesurée. Les tests de
`tests/product/test_methodology_review.py` confrontent la revue aux observations.
Les tests de publication et de contexte vérifient séparément les droits, les
références conservées et les erreurs de livraison : réussir une de ces familles
ne vaut pas recette réelle d’un fournisseur ou d’une source.
