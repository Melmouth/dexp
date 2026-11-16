# Connaissances et documents : conserver, valider, réutiliser

[Architecture](README.md) · [Investigation outillée](INVESTIGATION_OUTILLEE.md) · [Sources et mesures](SOURCES.md) · [Persistance](PERSISTENCE.md) · [Parcours métier](../FUNCTIONNALS/USAGE.md)

Le KM et les documents partagent l'identité du produit, mais n'ont pas le même
cycle. Une connaissance possède des versions et des décisions humaines ; un
fichier possède des octets immuables, une provenance et un droit de lecture.
Ni une notification ni un lien de téléchargement ne remplace ces autorités.

## 1. Installer une autorité KM que le modèle ne peut pas fournir

`ProductKnowledge.context()` dans `product/knowledge_authority.py` construit un
`KnowledgeContext` depuis le principal, l'espace et les droits réévalués par le
serveur. Il contient `tenant_id`, `workspace_id`, `actor_id`, `sources`,
`permissions`, `session_id`, `task_id`, `shared`, `authz_revision` et `caller`.
`knowledge.context` le transporte par `ContextVar`. Sans contexte authentifié,
`current_context()` refuse la lecture avec `knowledge_context_required`.

Le `KnowledgeService` reçoit ce contexte et une fonction `revalidate`. `_db()` et
`_recheck()` servent aux accès sous autorité courante. Les paramètres d'un outil
peuvent décrire la connaissance ; ils ne peuvent pas choisir l'acteur qui la
certifiera. `knowledge_capabilities.py` adapte les capacités existantes à ce
service et à `knowledge.propose`. L'acceptation et la certification exigent
`caller="human"`, alors que la proposition exige `caller="model"`.

| Table KM | Ce qui est conservé | Pourquoi la séparation existe |
|---|---|---|
| `knowledge_objects` | Identité logique, demandeur, origine, cycle, `state_revision`, pointeurs de version | Un objet reste accessible dans le menu personnel après suppression de sa conversation. |
| `knowledge_versions` | Contenu, portée, catégorie, provenance, sources et révision | Le contenu examiné ne se transforme pas lorsque son statut change. |
| `knowledge_version_states` | Acceptation, certification, auteurs, dates, motif | Une validation est une décision distincte du texte. |
| `knowledge_policies` | Révisions d'audiences `consult` et `exploit` | L'accès évolue sans réécrire le fait capitalisé. |
| `knowledge_events`, `knowledge_receipts` | Historique et résultat idempotent de commande | Relecture d'une décision sans répéter son effet. |
| `knowledge_outbox`, `knowledge_validations` | Notifications à projeter ; contrôles et leur périmètre | La livraison UI et la mesure ne sont pas le statut de certification. |

## 2. Comparer avant de proposer

Le chemin normal est `KnowledgeService.propose()` → `_normalize()` → `_write()`
→ `_create_proposal()`. La normalisation valide catégorie, portée, sources et
contenu. Les titres et synthèses métier passent par les contraintes de texte ;
les preuves restent séparées du résumé réutilisable.

`knowledge/identity.py` calcule une identité métier canonique. Pour une relation,
les ressources, rôles, clés simultanées, conditions, bornes temporelles, grains
et cardinalité participent à la définition. Pour une annotation de données, la
population participe à sa portée : deux règles identiques appliquées à deux
populations ne deviennent pas la même règle globale.

`knowledge/comparison.py:candidates()` compare seulement les versions visibles
sous l'autorité courante. `_create_proposal()` traite trois cas :

| Cas | Résultat serveur | Écriture autorisée |
|---|---|---|
| Identité exacte déjà présente | `outcome="already_exists"`, `created=false` | Pas de nouvel objet, version ni notification ; la décision humaine existante reste inchangée. |
| Versions proches visibles | `outcome="comparison_required"`, `compared_versions`, `requires_arguments` | Aucun nouveau dépôt tant que les versions comparées et le `novelty_reason` requis ne sont pas fournis. |
| Fait distinct après comparaison | Création de l'objet et de sa version `proposed` | Proposition privée du demandeur ; aucune acceptation ou certification automatique. |

La ressemblance sert à demander une comparaison, pas à fusionner deux règles.
La recherche de doublons peut voir un brouillon autorisé pour cette finalité,
sans le rendre exploitable dans un calcul. Les résultats de découverte indiquent
`usage="duplicate_prevention_only"` et `exploitable=false` lorsqu'ils servent
uniquement à ce contrôle.

`_write()` calcule l'empreinte de `{operation, payload}` et recherche un reçu par
`(tenant_id, workspace_id, actor_id, idempotency_key)`. Un même appel restitue le
reçu après les contrôles applicables ; une clé réutilisée pour un autre contenu
produit `idempotency_conflict`. Une préparation `comparison_required` rejouée
reconstruit la découverte avec les droits actuels, sans déposer silencieusement
un contenu nouveau.

## 3. Annoter une population, pas seulement une table

Le service conserve les portées source existantes et accepte des portées de
schéma, table, colonne ou données. Les outils MCP publics de proposition exposent
les portées documentées dans [Outils](../FUNCTIONNALS/TOOLS.md) ; la présence d'une
portée source historique ne crée pas un nouveau paramètre de proposition.

Exemple synthétique d'objet `scope`, tel que normalisé par le noyau KM :

```json
{
  "scope": "data",
  "resource": "data://finance/curated/entries",
  "column": "amount",
  "conditions": {
    "op": "eq",
    "left": {"side": "source", "column": "status"},
    "right": {"type": "string", "value": "posted"}
  }
}
```

`normalize_annotation_scope()` réutilise le langage de prédicats des relations,
mais interdit tout `side` différent de `source`. Les coordonnées source/namespace
éventuellement fournies doivent correspondre à l'URI. Des `conditions` sur une
portée autre que `data` sont refusées avec `knowledge_scope_invalid` : elles ne
peuvent pas être perdues pour transformer une règle locale en règle de table.

Ce scope décrit **où la conclusion s'applique** ; il ne prouve ni l'existence des
colonnes ni une mesure de cette population. `scope_discovery_metadata()` cache
les valeurs du prédicat dans une découverte partagée et indique
`conditions_requires_authorized_read=true`. Même un hash de petites valeurs
énumérées n'y est pas exposé, pour éviter leur reconstruction par essai.

## 4. Valider une version précise et choisir celle qui sera exploitée

```mermaid
flowchart LR
    P["Version proposée<br/>latest_version_id"] --> A["Acceptation du demandeur<br/>personal_version_id"]
    A --> C["Certification steward<br/>published_version_id"]
    P --> R["Refus"]
    C --> W["Retrait explicite"]
    C --> N["Nouvelle version proposée"]
    N --> A
```

Les trois pointeurs de `knowledge_objects` permettent de garder une version
publiée pendant qu'une nouvelle version est en examen.

- `decide(..., decision="accept", expected_revision, version_id, ...)` exige
  `knowledge.accept`, le demandeur exact et une version encore `proposed`.
  L'update conditionnel transforme son acceptation en `accepted`, sa
  certification en `pending` et la désigne comme `personal_version_id`.
- `certify()` exige `knowledge.certify`, `knowledge.review`, l'acceptation exacte
  et la révision courante. Il désigne la version acceptée comme
  `published_version_id`. Un rejet d'une nouvelle version ne détruit pas une
  publication antérieure ; retirer une certification publiée est une action
  explicite.
- `change_policy()` conserve une politique versionnée `{consult: [...],
  exploit: [...]}`. `validate_policy()` impose que l'exploitation inclue aussi
  le droit de consultation ; `*` est une audience générale explicite.

`_select(..., purpose="exploit")` choisit les versions admissibles en appelant
`_can()` pour contrôler les sources et l'autorité :
version personnelle acceptée du demandeur, avec `knowledge.exploit.personal`
et hors contexte partagé ; ou version publiée certifiée, audiences applicables
et `knowledge.exploit.certified`. Une permission de revue ne devient pas une
permission d'exploitation. Les droits de sources continuent de s'appliquer.

Une réanalyse possède un `VerificationTarget` serveur : `object_id`, `version_id`,
`state_revision`, révision de contenu, kind, catégorie, scope, sources et rôles.
`_normalize()`/`_reassess()` vérifient cette cible. Changer la nature ou élargir
la population au passage n'est pas une correction innocente. Un contenu obsolète
ou une révision différente provoque un conflit au lieu de valider la mauvaise fiche.

## 5. Relier mesures, capitalisation et restitution

Après `RelationshipService.validate()`, `validation_assistance()` retourne la
définition complète, les mesures et l'assistance au dépôt. `propose_assisted()`
utilise un `assistance_id` serveur ; la validité du contexte, de la comparaison et
des preuves est revérifiée. Le modèle n'a pas à recopier manuellement toutes les
conditions d'une jointure pour faire circuler ce résultat entre modules.

Les lectures exploitées produisent des `knowledge_dependencies` vers les versions
réellement utilisées. `ProductKnowledge.record_dependencies()` les rattache au
travail ; `knowledge_delivery.py` réévalue leur visibilité avant restitution,
y compris pour un résultat imbriqué. Retirer un droit après le calcul peut donc
empêcher de relivrer un contenu devenu inaccessible.

`ProductKnowledge.flush()` lit l'outbox, écrit un reçu `knowledge.projected` et
une notification `knowledge.inbox.projected` dans `frontend_commands`, puis
acquitte l'événement KM. Si la conversation existe encore, il émet aussi
`knowledge.changed` pour son destinataire. Sinon, la fiche personnelle reste
projetable. Cette outbox ne matérialise pas le graphe des sources : ce parcours
est distinct, décrit dans [Sources](SOURCES.md).

## 6. Téléverser, référencer et extraire un document

`DocumentRepository.upload(session_id, actor, name, data, key)` effectue :

1. Contrôle `document.upload`, session, nom, encodage, signature de format et
   limite ; calcul du SHA-256 des octets.
2. Réservation dans `conversation_documents`, avec unicité de
   `(session_id, receipt_key)` et détection d'un SHA déjà présent dans cette
   conversation, même sous un autre nom.
3. Écriture immuable via le backend d'objets et matérialisation de la copie privée.
4. Nouveau contrôle d'accès, création de la tâche `document.extract`, publication
   de l'entrée prête. Une panne intermédiaire garde un état récupérable explicite.

Les limites de format de `documents.py` sont CSV 50 Mio, XLSX 30 Mio, Markdown
8 Mio et PDF 64 Mio, auxquelles peuvent s'ajouter des limites de déploiement.
`DocumentProcessor` utilise le dispatcher durable puis un sous-processus
`python -I -m harness.product.documents --parse`. Il conserve le texte dans
`document_segments` avec `ordinal` et `locator_json` ; le parseur borne segments,
texte, cellules et pages. `extraction_status` distingue l'entrée reçue de son
extraction réussie. Une extraction ratée ne détruit pas l'original.

`resolve_references()` résout `@{nom}` et les identifiants sélectionnés dans la
conversation ; un nom ambigu est refusé. `prepare_message()` prépare des
références et versions autorisées, pas tout le document dans le prompt. Les
outils de recherche/lecture récupèrent ensuite les segments nécessaires avec
leurs localisateurs. Les formules importées ne sont pas exécutées comme du code.

## 7. Produire un livrable et publier ses octets

Les outils de fichiers passent par `files/service.py`, `files/execution.py` et
les commandes déclaratives. `spreadsheet-plan-1`, validé par
`spreadsheets/contracts.py`, décrit transformations, jointures, feuilles et
exports. Il ne constitue pas un interpréteur Python général. La disponibilité
d'une formule écrite dans Excel ne prouve pas qu'un moteur serveur l'a évaluée.

`DocumentOutputs.wrap_write()` et `publish_file()` relient ces sorties à
`ArtifactRepository.publish()`. Le dépôt reçoit notamment `session_id`, acteur,
nom, octets, `receipt_key`, `path`, provenance et `previous_sha256` :

| Contrôle de publication | Effet |
|---|---|
| Session et permission réévaluées | Une tâche n'écrit pas pour un utilisateur révoqué. |
| Octets écrits sous une clé d'objet privée | Un chemin visible n'est pas un chemin libre sur le serveur. |
| `previous_sha256` comparé à la tête du chemin | Un remplacement concurrent produit `file_version_conflict`. |
| Reçu existant avec même contenu et provenance | Retour du même artefact ; autre contenu sous cette clé : `artifact_conflict`. |
| `path_version` incrémentée et référence `ready` enregistrée | Les versions précédentes restent identifiables ; l'événement `artifact.ready` peut être émis. |

Les objets précèdent leur référencement transactionnel. Si le commit a une issue
incertaine, le code conserve les octets vérifiés pour la réconciliation ; il ne
les détruit pas en prétendant que la publication a forcément échoué.
`ArtifactRepository.read()` vérifie accès, taille et SHA-256 puis recontrôle
l'accès. Une carte ou un lien de chat passe par cette route, jamais par une URL
publique déduite du nom. Les exports de conversation autorisés n'exigent pas un
second accord dans le chat ; ils n'autorisent pas d'écritures générales.

L'inventaire serveur conserve toutes les publications. Les vues utilisateur
projettent les sorties par chemin logique, avec la plus grande `path_version`
comme version courante ; elles ne dédupliquent ni par nom ni par date d'horloge.
Le panneau Documents expose l'historique sous chaque sortie. Les cartes du chat
appliquent ce regroupement aux seuls artefacts du tour concerné. Le PDF expose le
Markdown identifié par `source_artifact_id`, jamais la dernière version supposée
du même nom. Une version Markdown plus récente reste distincte du PDF déjà produit.
Les URL des anciennes publications et les contrôles d'accès restent inchangés.

Pour le PDF, `DocumentOutputs.render_capability()` appelle le rendu isolé de
`product/pdf/`. `mermaid.py` fait tourner les assets locaux dans QuickJS, vérifie
le SVG et le rasterise avec resvg ; `layout.py` compose texte, couverture,
tableaux et pages orientées avec ReportLab. Le rendu de la prévisualisation chat
est un autre chemin. Une erreur de diagramme est une erreur de rendu explicite.

## Contrats de non-régression

| Test existant | Garantie vérifiée |
|---|---|
| `tests/test_knowledge_relation_comparison.py::test_exact_duplicate_keeps_original_definition_and_creates_no_new_ledger_record` | Déduplication sans nouvelle décision ou notification. |
| `tests/test_knowledge_data_scopes.py::test_bad_or_widened_populations_fail_before_persistence` | Refus d'une population invalide avant dépôt. |
| `tests/test_knowledge_governance.py::test_three_heads_keep_published_version_until_atomic_replacement` | Une révision privée ne remplace pas la version certifiée. |
| `tests/product/test_documents.py::test_equal_bytes_cannot_be_uploaded_twice_even_with_another_name` | Déduplication à la conversation, pas au nom. |
| `tests/product/test_documents.py::test_revocation_during_parse_prevents_publication` | L'autorité est encore vérifiée après extraction. |
| `tests/product/test_documents.py::test_real_parser_subprocess_handles_untrusted_markdown_as_text` | Le document reste un contenu à lire, pas une instruction du parseur. |

La portée fonctionnelle complète et les actions humaines sont décrites dans
[Connaissances](../FUNCTIONNALS/KNOWLEDGE.md) et [Usage](../FUNCTIONNALS/USAGE.md).
