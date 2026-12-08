import { test } from "node:test";
import assert from "node:assert/strict";
import { ProductClient } from "./client";
import {
  KnowledgeClient,
  knowledgeBusinessContent,
  knowledgeVerificationLabel,
  knowledgeAudienceLabel,
  knowledgeExcerpt,
  knowledgeProofs,
  knowledgeQuery,
  knowledgeTitle,
  knowledgeSummaryExcerpt,
  newKnowledgeNotifications,
  type KnowledgeInbox,
  type KnowledgeItem,
} from "./knowledge";
import { productRouteHash, readProductRoute } from "./navigation";

const annotation = {
  id: "private-object",
  version_id: "private-version",
  revision: 1,
  state_revision: 1,
  policy_revision: 1,
  status: "proposed",
  certification_status: "none",
  requester_id: "requester",
  scope: {},
  sources: ["db"],
  capabilities: {},
  kind: "annotation",
  content: {
    title: "Comparer hors taxes",
    text: "Les montants sont comparés hors taxes. ".repeat(20),
  },
  provenance: {
    evidence: {
      observation: "TVA exclue du total",
      sql: "SELECT total_ht FROM contrats",
      score: 0.99,
    },
    _harness_origin: {
      session_id: "private-conversation",
      task_id: "private-task",
    },
    version_id: "private-version",
    sha256: "a".repeat(64),
  },
} satisfies KnowledgeItem;

test("repeated inbox polls cannot restore a dismissed notice while new versions remain visible", () => {
  const presented = new Map<string, Set<string>>();
  const notification = {
    id: "stable-object-version",
    workspace_id: "space",
    object_id: "object",
    version_id: "version",
    change: "knowledge.proposed",
  };
  const inbox: KnowledgeInbox = {
    workspace_id: "space",
    pending_count: 7,
    items: [],
    notifications: [notification, notification],
  };
  assert.deepEqual(newKnowledgeNotifications(inbox, "alice", presented), [
    notification,
  ]);
  // Dismissing the banner does not remove the presentation receipt.
  assert.deepEqual(
    newKnowledgeNotifications(structuredClone(inbox), "alice", presented),
    [],
  );
  const revised = {
    ...notification,
    id: "stable-object-new-version",
    version_id: "new-version",
  };
  assert.deepEqual(
    newKnowledgeNotifications(
      { ...inbox, notifications: [notification, revised] },
      "alice",
      presented,
    ),
    [revised],
  );
  assert.equal(inbox.pending_count, 7);
});

test("notification presentation deduplication is scoped to the current actor and workspace", () => {
  const presented = new Map<string, Set<string>>();
  const inbox: KnowledgeInbox = {
    workspace_id: "space",
    pending_count: 1,
    items: [],
    notifications: [
      {
        id: "stable-id",
        workspace_id: "space",
        object_id: "object",
        version_id: "version",
        change: "knowledge.proposed",
      },
    ],
  };
  assert.equal(newKnowledgeNotifications(inbox, "alice", presented).length, 1);
  assert.equal(newKnowledgeNotifications(inbox, "bob", presented).length, 1);
  const other = {
    ...inbox,
    workspace_id: "other-space",
    notifications: [
      { ...inbox.notifications[0]!, workspace_id: "other-space" },
    ],
  };
  assert.equal(newKnowledgeNotifications(other, "alice", presented).length, 1);
  assert.equal(newKnowledgeNotifications(inbox, "alice", presented).length, 0);
  assert.deepEqual(newKnowledgeNotifications(inbox, "", presented), []);
  assert.deepEqual(
    newKnowledgeNotifications(
      {
        ...inbox,
        notifications: [
          { ...inbox.notifications[0]!, workspace_id: "foreign-space" },
        ],
      },
      "alice",
      new Map(),
    ),
    [],
  );
});

test("personal inbox uses the workspace server authority independently of conversations", async () => {
  let requested = "";
  let signal: AbortSignal | null | undefined;
  const controller = new AbortController();
  const api = new KnowledgeClient(
    new ProductClient("", (async (url, init) => {
      requested = String(url);
      signal = init?.signal;
      return Response.json({
        workspace_id: "one/two",
        pending_count: 7,
        items: [],
        notifications: [],
      });
    }) as typeof fetch),
    "one/two",
  );
  const inbox = await api.inbox(controller.signal);
  assert.equal(requested, "/api/v1/workspaces/one%2Ftwo/knowledge/inbox");
  assert.equal(signal?.aborted, false);
  controller.abort();
  assert.equal(signal?.aborted, true);
  assert.equal(inbox.pending_count, 7);
  assert.equal(
    knowledgeQuery({ view: "personal_history", status: "refused" }),
    "?view=personal_history&status=refused",
  );
});

test("personal proposals deep link survives workspace encoding without a conversation", () => {
  const route = {
    page: "proposals" as const,
    workspaceId: "Métier / Suisse & France",
  };
  assert.deepEqual(readProductRoute(productRouteHash(route)), route);
  assert.equal("sessionId" in readProductRoute(productRouteHash(route)), false);
});

test("list excerpts do not change saved statements or relation definitions", () => {
  assert.equal(knowledgeTitle(annotation), "Comparer hors taxes");
  assert.equal(
    knowledgeTitle({ ...annotation, title: "Titre serveur" }),
    "Titre serveur",
  );
  assert.equal(
    knowledgeSummaryExcerpt({
      ...annotation,
      title: "Titre serveur",
      summary: "Énoncé court",
    }),
    "Énoncé court",
  );
  assert.deepEqual(knowledgeBusinessContent(annotation), annotation.content);
  const full = {
    ...annotation,
    content: { text: "Une règle fonctionnelle complète. ".repeat(30) },
  };
  const before = JSON.stringify(full);
  assert.ok(knowledgeExcerpt(full).length <= 110);
  assert.match(knowledgeExcerpt(full), /…$/);
  assert.equal(JSON.stringify(full), before);
  const relation = {
    ...annotation,
    kind: "relation" as const,
    content: {
      name: "Validité fournisseur",
      source: "contrats",
      target: "fournisseurs",
      keys: [{ source: "fournisseur_id", target: "id" }],
      cardinality: "many_to_one",
      conditions: [
        {
          predicate: "date_contrat >= debut AND date_contrat < fin",
          minimum: 42,
        },
      ],
      temporal: { valid_from: "debut", valid_to: "fin" },
    },
  };
  assert.deepEqual(knowledgeBusinessContent(relation), relation.content);
});

test("dedicated evidence presentation keeps evidence while technical identifiers remain internal", () => {
  const before = JSON.stringify(annotation);
  assert.deepEqual(knowledgeProofs(annotation), {
    provenance: {
      evidence: {
        observation: "TVA exclue du total",
        sql: "SELECT total_ht FROM contrats",
      },
    },
  });
  assert.equal(JSON.stringify(annotation), before);
  const relation = {
    ...annotation,
    content: {
      name: "Contrats / fournisseurs",
      keys: [{ source: "fournisseur_id", target: "id" }],
      provenance: { method: "declared", confidence: 0.91 },
      evidence: { result: "Clés uniques observées", task_id: "private-task" },
    },
  };
  assert.deepEqual(knowledgeBusinessContent(relation), {
    name: "Contrats / fournisseurs",
    keys: [{ source: "fournisseur_id", target: "id" }],
  });
  assert.deepEqual((knowledgeProofs(relation) as any).definition_provenance, {
    method: "declared",
  });
  assert.deepEqual((knowledgeProofs(relation) as any).evidence, {
    result: "Clés uniques observées",
  });
});

test("verification completion is independent from evidence qualification and certification", () => {
  const completed = {
    operation_id: "op",
    session_id: "session",
    status: "completed",
  };
  assert.equal(
    knowledgeVerificationLabel(completed),
    "Résultat de vérification non qualifié",
  );
  assert.equal(
    knowledgeVerificationLabel({ ...completed, available: false }),
    "Conversation de vérification indisponible",
  );
  for (const [status, label] of [
    ["blocked", "Vérification bloquée"],
    ["partial", "Vérification partielle ou non concluante"],
    ["performed", "Contrôles réalisés"],
    ["contradicted", "Contrôles réalisés — écarts constatés"],
    ["interrupted", "Vérification interrompue"],
    ["unqualified", "Résultat de vérification non qualifié"],
  ] as const) {
    const outcome = { schema_version: 1 as const, status };
    assert.equal(knowledgeVerificationLabel({ ...completed, outcome }), label);
    assert.equal(
      knowledgeVerificationLabel({ ...completed, status: "running", outcome }),
      "Vérification en cours",
    );
  }
});

test("knowledge audiences distinguish no diffusion, space membership and restricted lists", () => {
  assert.equal(knowledgeAudienceLabel(undefined), "Aucune diffusion");
  assert.equal(knowledgeAudienceLabel([]), "Aucune diffusion");
  assert.equal(knowledgeAudienceLabel(["*"]), "Membres autorisés de l’espace");
  assert.equal(
    knowledgeAudienceLabel(["private-id"]),
    "Audience restreinte (1 compte)",
  );
  assert.equal(
    knowledgeAudienceLabel(["private-id", "private-id2"]),
    "Audience restreinte (2 comptes)",
  );
});
