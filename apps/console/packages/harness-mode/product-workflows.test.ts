import { test } from "node:test";
import assert from "node:assert/strict";
import { ProductClient } from "./client";
import {
  KnowledgeClient,
  knowledgeQuery,
  knowledgeStatusLabel,
  knowledgeTitle,
  type KnowledgeItem,
} from "./knowledge";
import { readProductRoute, productRouteHash } from "./navigation";
import { documentValidation, safeArtifactPath } from "./documents";
import { objectReferencePath, sourceReferenceUrl } from "./object-references";

test("imported observed relations keep their name when descriptions are empty", () => {
  const observed: KnowledgeItem = {
    id: "observed-relation",
    version_id: "observed-version",
    revision: 1,
    state_revision: 1,
    policy_revision: 1,
    kind: "relation",
    status: "historical",
    legacy_review_required: true,
    content: { description: "", name: "Relation observée fournisseur/contrat" },
    scope: { source: "contrats", target: "fournisseurs" },
    sources: ["business"],
    requester_id: "legacy-unassigned:fixture",
    certification_status: "none",
    capabilities: {
      can_verify: true,
      can_accept: false,
      can_certify: false,
      can_exploit: false,
    },
  };
  assert.equal(
    knowledgeTitle(observed),
    "Relation observée fournisseur/contrat",
  );
  assert.equal(
    knowledgeTitle({
      ...observed,
      content: { text: " \n", description: "\t", name: "Lien observé" },
    }),
    "Lien observé",
  );
  assert.equal(
    knowledgeTitle({ ...observed, content: { description: " ", name: "" } }),
    "Jointure",
  );
  assert.equal(knowledgeTitle({ ...observed, content: "\n" }), "Jointure");
  assert.equal(
    knowledgeTitle({ ...observed, kind: "annotation", content: "" }),
    "Annotation",
  );
  assert.equal(
    knowledgeTitle({
      ...observed,
      kind: "annotation",
      content: { text: " ", description: "", name: "\t" },
    }),
    "Annotation",
  );
  assert.equal(
    knowledgeTitle({
      ...observed,
      content: { text: "Texte utile", description: "Autre titre" },
    }),
    "Texte utile",
  );
});

test("knowledge commands bind exact version/state revision and stable operation key", async () => {
  const requests: { url: string; init: RequestInit }[] = [];
  const fetcher = (async (url, init) => {
    requests.push({ url: String(url), init: init! });
    if (String(url).endsWith("/verify"))
      return Response.json({
        operation_id: "operation",
        session_id: "linked",
        status: "queued",
      });
    return Response.json(
      String(url).includes("?")
        ? { items: [], total: 0, next_cursor: null }
        : { item: { id: "knowledge" } },
    );
  }) as typeof fetch;
  const api = new KnowledgeClient(
    new ProductClient("", fetcher),
    "workspace/one",
  );
  const item = {
    id: "knowledge:one",
    version_id: "exact-version",
    state_revision: 4,
    policy_revision: 2,
  } as KnowledgeItem;
  await api.mutate(item, "certify", "stable-key");
  assert.equal(
    requests[0]!.url,
    "/api/v1/workspaces/workspace%2Fone/knowledge/knowledge%3Aone/certification",
  );
  assert.deepEqual(JSON.parse(String(requests[0]!.init.body)), {
    action: "certify",
    version_id: "exact-version",
    expected_revision: 4,
    idempotency_key: "stable-key",
  });
  await api.policy(
    item,
    { consult: ["person"], exploit: ["person"] },
    "policy-key",
  );
  assert.deepEqual(JSON.parse(String(requests[1]!.init.body)), {
    policy: { consult: ["person"], exploit: ["person"] },
    version_id: "exact-version",
    expected_revision: 4,
    idempotency_key: "policy-key",
  });
  await api.list({
    view: "proposals",
    session_id: "conversation",
    category: "warning",
    q: "danger & null",
    limit: 1,
  });
  const query = new URL(requests[2]!.url, "https://local.test").searchParams;
  assert.equal(query.get("q"), "danger & null");
  assert.equal(query.get("session_id"), "conversation");
  await api.correction(item, "Clarifier les limites", "correction-key");
  assert.deepEqual(JSON.parse(String(requests[3]!.init.body)), {
    reason: "Clarifier les limites",
    version_id: "exact-version",
    expected_revision: 4,
    idempotency_key: "correction-key",
  });
  assert.equal((await api.get(item.id)).id, "knowledge");
  assert.equal(
    (await api.verify(item, "verification-key")).session_id,
    "linked",
  );
  assert.deepEqual(JSON.parse(String(requests.at(-1)!.init.body)), {
    version_id: "exact-version",
    expected_revision: 4,
    idempotency_key: "verification-key",
  });
  await api.members();
  assert.equal(
    requests.at(-1)!.url,
    "/api/v1/workspaces/workspace%2Fone/directory",
  );
  await api.mutate(item, "archive", "archive-key", "Règle remplacée");
  assert.equal(
    requests.at(-1)!.url,
    "/api/v1/workspaces/workspace%2Fone/knowledge/knowledge%3Aone/decisions",
  );
  assert.deepEqual(JSON.parse(String(requests.at(-1)!.init.body)), {
    action: "archive",
    version_id: "exact-version",
    expected_revision: 4,
    idempotency_key: "archive-key",
    reason: "Règle remplacée",
  });
  const historical = {
    ...item,
    id: "legacy:one",
    status: "historical",
    legacy_review_required: true,
    version_id: "original-legacy-version",
    state_revision: 7,
    requester_id: "unassigned:legacy",
    capabilities: {
      can_verify: true,
      can_accept: false,
      can_certify: false,
      can_exploit: false,
    },
  } as KnowledgeItem;
  assert.equal(knowledgeStatusLabel(historical), "À réexaminer");
  assert.equal(knowledgeStatusLabel({ status: "archived" }), "Archivée");
  await api.verify(historical, "historical-review-key");
  assert.equal(
    requests.at(-1)!.url,
    "/api/v1/workspaces/workspace%2Fone/knowledge/legacy%3Aone/verify",
  );
  assert.deepEqual(JSON.parse(String(requests.at(-1)!.init.body)), {
    version_id: "original-legacy-version",
    expected_revision: 7,
    idempotency_key: "historical-review-key",
  });
  assert.equal(historical.requester_id, "unassigned:legacy");
  assert.equal(historical.capabilities.can_exploit, false);
});

test("navigation roundtrips deep links without interpreting encoded data as route", () => {
  const route = {
    page: "chat" as const,
    sessionId: "a/b ?#",
    workspaceId: "private & one",
  };
  assert.deepEqual(readProductRoute(productRouteHash(route)), route);
  assert.deepEqual(readProductRoute("#/chat/%not-valid"), { page: "home" });
  assert.equal(readProductRoute("#/knowledge?workspace=one").page, "knowledge");
});

test("documents reject unsupported or oversized files before upload and obey configured lower limit", () => {
  assert.match(
    documentValidation({ name: "file.exe", size: 1 })!,
    /Formats acceptés/,
  );
  assert.ok(documentValidation({ name: "file.md", size: 8 * 1024 ** 2 + 1 }));
  assert.equal(documentValidation({ name: "file.pdf", size: 12 }), null);
  assert.ok(
    documentValidation({ name: "file.pdf", size: 12 }, [
      { format: "pdf", max_bytes: 10, notes: [] },
    ]),
  );
  assert.equal(safeArtifactPath("https://outside.test/file"), null);
  assert.equal(
    safeArtifactPath("/api/v1/artifacts/" + "a".repeat(32) + "/content"),
    "/api/v1/artifacts/" + "a".repeat(32) + "/content",
  );
});

test("object citations only intercept canonical same-server references", () => {
  const origin = "https://enterprise.test";
  assert.equal(
    objectReferencePath(
      "https://outside.test/api/v1/object-references/a",
      origin,
    ),
    null,
  );
  assert.equal(objectReferencePath("javascript:alert(1)", origin), null);
  assert.equal(sourceReferenceUrl({ url: "javascript:alert(1)" }), undefined);
  assert.equal(
    sourceReferenceUrl({ url: "https://secret:password@example.com" }),
    undefined,
  );
  assert.equal(objectReferencePath("/api/v1/admin/state", origin), null);
  assert.equal(
    objectReferencePath("/api/v1/object-references/observed", origin),
    "/api/v1/object-references/observed",
  );
  assert.equal(
    sourceReferenceUrl({
      reference_id: "observed",
      url: "https://outside.test",
    }),
    "/api/v1/object-references/observed",
  );
  assert.equal(
    sourceReferenceUrl({ resource: "source://db/schema/table" }, "one"),
    "/api/v1/sessions/one/object-references/inspect?resource=source%3A%2F%2Fdb%2Fschema%2Ftable",
  );
  assert.equal(knowledgeQuery({ view: "personal", q: "" }), "?view=personal");
  assert.equal(
    new URLSearchParams(
      knowledgeQuery({ view: "personal", created_before: "2026-11-09" }).slice(
        1,
      ),
    ).get("created_before"),
    new Date("2026-11-09T23:59:59.999").toISOString(),
  );
});

test("certification can atomically bind its audience without changing the legacy request", async () => {
  const bodies: unknown[] = [];
  const fetcher = (async (_url, init) => {
    bodies.push(JSON.parse(String(init?.body)));
    return Response.json({ item: { id: "knowledge" } });
  }) as typeof fetch;
  const api = new KnowledgeClient(new ProductClient("", fetcher), "space");
  const item = {
    id: "knowledge",
    version_id: "version",
    state_revision: 9,
  } as KnowledgeItem;
  await api.mutate(item, "certify", "certify-audience", "Analyse relue", {
    consult: ["*"],
    exploit: [],
  });
  assert.deepEqual(bodies, [
    {
      action: "certify",
      version_id: "version",
      expected_revision: 9,
      idempotency_key: "certify-audience",
      reason: "Analyse relue",
      policy: { consult: ["*"], exploit: [] },
    },
  ]);
});
