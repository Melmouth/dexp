# Interfaces, messages et frontières de processus

[Architecture](README.md) · [Exécution](EXECUTION.md) · [Persistance](PERSISTENCE.md) · [Accès](../INSTALLATION/ACCESS.md)

Les imports de [COMMUNICATIONS](COMMUNICATIONS.md) montrent les dépendances de
code. Cette page décrit ce qui traverse réellement les frontières : trames HTTP,
objets Python, messages de processus et événements persistés. Le même mot
« session » peut désigner trois choses distinctes : conversation produit,
session native du fournisseur ou session de transport MCP.

## 1. Client métier → API produit

La console appelle le backend avec `packages/harness-mode/client.ts`. Les types
et la projection sont partagés entre web et bureau. L’identité provient de la
session authentifiée ; une propriété JSON envoyée par le navigateur ne lui donne
pas le rôle d’un autre utilisateur.

`IdentityService` possède le mode admis, les credentials locaux et les liens
OIDC vers les identifiants internes. Le login local et le login OIDC convergent
vers la même identité produit et les mêmes contrôles métier. Un changement de
nom de login ne change pas `user_id`. L'administration des credentials est
globale et exige une autorité distincte de l'administration d'un espace.
Les sessions locales sont opaques et révocables ; aucun hash ni secret n'est
renvoyé aux clients ou transmis aux workers modèles. Le handoff bureau conserve
sa preuve à usage unique. Les routes historiques `/auth/demo/login` et
`/api/v1/demo/identity` ne permettent plus d'ouvrir ou changer une identité.

| Route | Entrée et effet | Contrôle important |
|---|---|---|
| `POST /api/v1/sessions/{id}/messages` | Texte, `idempotency_key`, `document_ids` ; retourne HTTP 202 avec `task_id`, `status`, `replayed`. | Accès conversation, connexion admise, pièces jointes visibles, concurrence ; voir le déroulé [Exécution](EXECUTION.md). |
| `POST /api/v1/sessions/{id}/title` | Titre, `expected_revision`, `idempotency_key`. | Renommage contrôlé par `store.rename_session()` ; une réponse tardive ne doit pas écraser une révision plus récente. |
| `GET /api/v1/sessions/{id}/history` | Curseur opaque, limite entre 1 et 200 ; retourne les éléments de présentation. | `PresentationHistory.page()` travaille sous l’acteur courant, après récupération de la projection. |
| `GET /api/v1/sessions/{id}/events` | Séquence `after` ; compatibilité de l’historique d’événements. | `collect_events()` conserve le contrat de forme existant ; ce n’est pas l’API de pagination de présentation. |
| `GET /api/v1/sessions/{id}/stream` | SSE, séquence `after`, éventuellement `Last-Event-ID`. | Relecture autorisée du journal, réauthentification et contrôle de documents avant livraison. |

Exemple de forme de requête, à utiliser dans une session autorisée et avec ses
propres identifiants ; il ne constitue pas une recette exécutée :

```json
{
  "text": "Quels objets portent les montants facturés ?",
  "idempotency_key": "message-exemple-1",
  "document_ids": []
}
```

Les autres routes métier sont composées par `product/app.py` et les modules
`*_routes.py` : documents, KM, décisions, administration et connexions ont leurs
propres permissions. Une permission de discuter ne vaut pas permission de
certifier une connaissance ou d’administrer une connexion.

## 2. Journal produit → SSE → présentation

`ProductStore.event()` persiste l’événement ; `event_repository.append_event()`
alloue sa `sequence` dans la base. PostgreSQL utilise la séquence de la table
`events`, SQLite son allocation `INTEGER PRIMARY KEY`. Les notifications mémoire
ne transportent pas la vérité durable : elles réveillent le lecteur, qui relit
le journal par `history.stream_events(session_id, cursor, actor_id=...)`.

La route SSE choisit le plus grand de `after` et `Last-Event-ID`, rejette un
curseur invalide puis appelle `history.validate_event_cursor()`. Chaque lot est
soumis à `authorize_reader()` avant et après sa lecture. Tout `ProductError` de
statut HTTP 401 produit `authentication.expired`, y compris pour une révocation
ou un changement d’identité ; les autres statuts produisent
`presentation.invalidated`. Dans les deux cas, ce flux se ferme.

La forme transportée est celle-ci, avec des valeurs illustratives :

```text
id: 42
event: assistant.delta
data: {"sequence":42,"type":"assistant.delta","payload":{...}}
```

Un commentaire `: keepalive` est émis après quinze secondes sans heartbeat ; il ne
compte pas comme activité analytique ni comme preuve de progrès du modèle.
`X-Accel-Buffering: no` est renvoyé au proxy. Le client reprend par curseur :
rafraîchir l’écran ne rejoue ni une requête SQL ni une proposition KM.

`RuntimeProjection.attach()` observe les événements du runtime et produit les
activités métier. `recover()` répare une projection à partir des reçus conservés.
Le coordinateur marque les événements d’outils provenant du fournisseur
`authority='transport'` et `counts_as_operation=false` : un accusé de transport
ne devient pas une seconde consultation. `ProviderMessages.normalize()` conserve
les identités de messages ; `timeline.ts` peut ainsi garder l’ordre
avancement → groupe d’outils → avancement → groupe suivant.

Le client n’établit pas de WebSocket métier parallèle. La présence d’un état
« terminé » dans l’interface signifie une opération reçue/terminée selon son
contrat, pas une conclusion métier prouvée.

## 3. Adaptateurs modèles → MCP unique

`app.py` configure les adaptateurs avec l’URL privée
`http://127.0.0.1:<port>/internal/mcp`. `MCPBroker._key()` lie chaque identité au
quadruplet `(user_id, workspace_id, binding_id, task_id)`. Le broker génère un
jeton privé avec `secrets.token_urlsafe(48)` ; la route `/internal` est réservée
aux pairs loopback et ne doit pas être publiée par l’ingress.

`MCPBroker._authorize_request()` revérifie le binding courant, les droits de
conversation, la politique de workspace, l’échéance et, lorsqu’il existe, le bail
de dispatch. Sa factory `caller_context()` produit un `ActionContext` dont le
scope est une empreinte de tenant/espace/binding/tâche/action. Le modèle ne choisit
ni ce scope ni son acteur via `_meta.client_id`.

| Adaptateur | Protocole concret | Ce qu’il reçoit et ne possède pas |
|---|---|---|
| `CodexDriver` | `NativeRPC`, dans `native_process.py`, lance `app-server --stdio --strict-config` ; initialisation JSON-RPC puis notifications/requêtes. | Profil natif contrôlé, modèle et `model_reasoning_effort`, accès MCP de la tâche. Pas d’instance de `Runtime` ni de DSN source. |
| `ClaudeDriver` | Processus `--input-format stream-json --output-format stream-json`, événements partiels, permissions sur stdio ; `--strict-mcp-config`. | Vérifie que `.mcp.json` ne déclare que `harness`, désactive les outils natifs non admis et applique les options du profil. |
| `APIEngine` | `MCPConnection` ouvre `streamable_http_client` puis un `ClientSession` MCP standard. | Appelle `list_tools()` et `call_tool()` ; pas de branche Python qui invoque directement un service métier. |

`MCPConnection.tools()` suit les curseurs de catalogue et refuse un cycle de
curseurs ou plus de 512 entrées. `APIEngine` ne peut exécuter qu’un nom de
l’inventaire admis. Ce plafond protège la découverte ; ce n’est pas un quota de
mesures imposé à l’investigation.

Le noyau autonome utilise aussi `transports/mcp.make_server(..., transport='stdio')`.
Il partage les capacités et `MCPActionGate`, mais son contexte d’hôte n’est pas
une conversation du produit collaboratif. Le mode HTTP de cette factory exige
un bind IP concret, un jeton Bearer, des contrôles Host/Origin et une session MCP
avec état pour les échanges d’autorisation.

## 4. Enveloppe d’outil et séparation des autorités

`transports/mcp.result_wire_payload()` sérialise **le même** `Result.to_dict()`
en `structuredContent` et en bloc texte JSON MCP ; `isError = not result.ok`.
Un client peut utiliser l’une des représentations sans réinterpréter un message
humain pour déterminer le succès.

Champs du contrat `core/contracts.py` :

| Champ | Signification et producteur |
|---|---|
| `ok`, `data`, `error` | Résultat validé ; `Failure` porte `code`, `message`, `retryable`, `details`. |
| `run_id`, `call_id`, `evidence_ids` | Références attribuées par le runtime ; elles ne prouvent pas seules la justesse métier. |
| `cached`, `replayed`, `warnings` | Provenance de réutilisation et limites, distinctes d’une nouvelle observation. |
| `methodology` | Observations/revue/suites construites par les services de confiance. |
| `delivery` | État de la projection et références de lecture lorsque le résultat complet n’est pas livré d’un bloc. |

`backend_diagnostic` est réservé à `to_journal_dict()`. `to_dict()` l’exclut avant
la copie récursive : un diagnostic privé du driver ne devient pas un champ MCP.
Si la projection échoue **après** exécution, `MCPActionGate._delivery_failure()`
renvoie, quand disponible, une référence au reçu conservé avec
`source_reexecuted_on_read=false`. Il n’envoie pas le résultat brut en secours.
La bonne reprise consiste à lire ce reçu sous les droits courants.

## 5. Adaptateur API → fournisseur ou passerelle

`APITransport.payload()` délègue au codec de protocole la sérialisation du
modèle, des options, messages et outils. `APITransport._frames()` réalise le POST
vers `connection.endpoint` avec `httpx.AsyncClient(trust_env=False,
follow_redirects=False)`. Les codecs `chat`, `responses` et `anthropic` décodent
les trames ; ils n’exécutent pas les outils retournés par le fournisseur.

| Événement réseau | Traitement |
|---|---|
| HTTP 401/403 | `api_credentials_rejected`. |
| HTTP 429 | `api_rate_limited`. |
| HTTP 404 | `api_model_or_endpoint_unavailable`. |
| HTTP ≥ 500 | `api_unavailable`. |
| Réponse dépassant `max_response_bytes`, trame SSE > 2 Mio, flux incomplet | Erreur typée, sans donner un statut de succès à une réponse tronquée. |

Le corps d’erreur fournisseur n’est pas recopié dans l’erreur publique. Un cas
particulier est reconnu avant génération : HTTP 400/413 avec le code JSON exact
`context_length_exceeded`. Il autorise une réparation contrôlée du contexte ;
une simple déconnexion, un texte similaire ou un 413 générique ne prouvent pas
l’absence de génération et ne sont pas traités comme ce cas.

LiteLLM est une connexion API optionnelle. `gateway.py` lance
`gateway_worker.py` dans une installation séparée ; la clé amont est lue côté
passerelle. Le modèle demandé peut être un alias : seule une confirmation
fournisseur observée renseigne le modèle effectivement servi. Un modèle absent
ou refusé ne sélectionne pas automatiquement un autre fournisseur ni une autre
source de facturation.

## 6. Processus backend spécialisés

Ces protocoles ne sont pas des outils supplémentaires du modèle. Leurs clients
sont du code backend de confiance, lancé pour une opération autorisée.

| Émetteur → destinataire | Encodage et durée de vie | Protection concrète |
|---|---|---|
| Worker de traitement → `compat/query_broker.serve()` | Messages encadrés `{'token', 'query'}` ; `QueryClient` utilise socket Unix, ou TCP loopback sur Windows. | Répertoire temporaire 0700, socket Unix 0600, jeton comparé par HMAC, échéance du dispatcher, sémaphore de 10 traitements et tailles de trames bornées. Les identifiants SQL restent côté dispatcher. |
| Worker de compatibilité → `persistence/broker.serve_storage()` | Socket Unix ; `connect`, `execute`, `begin`, `commit`, `rollback`, `close`. | Jeton privé et liste fermée de chemins logiques enregistrés ; `RemoteConnection` n’obtient pas le mot de passe PostgreSQL. Ce protocole puissant n’est pas exposé au LLM. |
| `DocumentProcessor` → parseur | Sous-processus `python -I -m harness.product.documents --parse`. | Entrées/fichiers temporaires, taille et temps bornés ; échec d’extraction distinct d’un document vide. |
| Publication PDF → rendu | Sous-processus `python -I -m harness.product.pdf`. | Markdown/Mermaid rendu avec assets locaux ; résultat ensuite publié par le service d’artefacts. |
| Service d’artefacts → filesystem ou S3 | Octets et métadonnées d’objet, puis référence publiée. | Taille/empreinte et droits de téléchargement vérifiés ; le client ne reçoit pas une autorité générale sur le bucket. |
| Collecteur de catalogue → backend | Processus de maintenance, factory de connecteur déclarée et canal privé. | Le collecteur de confiance peut recevoir la configuration source ; il n’est pas un worker modèle. Publication de génération distincte de la tentative de collecte. |

Les connecteurs effectuent leurs lectures SQL, REST ou de fichiers selon leurs
contrats : [Sources](SOURCES.md). Le protocole de traitement n’élargit pas la
permission de la capacité qui l’a créé.

## 7. Electron → hôte et vérifications

Le preload expose seulement `version()`, `login()` et `openExternal(url)` via
les canaux `harness:version`, `harness:login`, `harness:open-external`. Le main
vérifie l’origine et les arguments. Il n’expose pas un terminal ni un accès
filesystem générique au renderer. La fenêtre héberge `/console/` sur le serveur
configuré ; sa fermeture ne coupe pas le backend.

Les tests `test_answer_publication_boundary.py` et
`test_file_publication_boundary.py` vérifient les frontières de restitution ;
les tests frontend de `packages/harness-mode` vérifient notamment reprise de
flux, identités d’activités et sélection. La qualification d’un vrai binaire
Codex/Claude, d’un IdP, d’un proxy ou d’une passerelle reste un contrôle séparé.
Les timeouts d’un transport ne constituent ni une transaction distribuée, ni
une permission de rejouer une écriture métier.
