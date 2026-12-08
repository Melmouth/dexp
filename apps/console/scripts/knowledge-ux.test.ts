/** Local renderer fixture only. No identity provider, source or paid model is contacted. */
import { chromium } from "playwright";
import AxeBuilder from "@axe-core/playwright";
import assert from "node:assert/strict";
import http from "node:http";
import path from "node:path";
import { readFile, mkdir, writeFile, readdir } from "node:fs/promises";
import { createHash } from "node:crypto";
import { fileURLToPath } from "node:url";
const root = fileURLToPath(new URL("../../..", import.meta.url));
const { version: productVersion } = JSON.parse(
  await readFile(path.join(root, "src/harness/product_manifest.json"), "utf8"),
);
const web = path.join(root, "apps/console/dist/web");
const out = path.join(root, "apps/console/dist/qualification/knowledge");
async function fingerprint(directory: string): Promise<Record<string, string>> {
  const files: Record<string, string> = {};
  for (const entry of (await readdir(directory, { withFileTypes: true })).sort(
    (a, b) => a.name.localeCompare(b.name),
  )) {
    const file = path.join(directory, entry.name);
    if (entry.isDirectory()) {
      for (const [name, digest] of Object.entries(await fingerprint(file)))
        files[`${entry.name}/${name}`] = digest;
    } else
      files[entry.name] = createHash("sha256")
        .update(await readFile(file))
        .digest("hex");
  }
  return files;
}
await mkdir(out, { recursive: true });
const csp = /response\.headers\['Content-Security-Policy'\]="([^"]+)"/.exec(
  await readFile(path.join(root, "src/harness/product/app.py"), "utf8"),
)![1];
const selection = {
  provider_instance_id: "native",
  model_id: "fixture",
  model_options: {},
  catalog_revision: "fixture",
};
const session = (id: string, title: string) => ({
  id,
  title,
  binding_id: `binding-${id}`,
  workspace_id: "business",
  provider: "codex",
  account_id: "personal",
  selection,
  status: "active",
  created_at: 1,
});
let sessions = [session("one", "Analyse des fournisseurs")];
let actor = "requester";
let adminAccess = true;
let workspacePermissions: string[] | undefined;
let adminReads = 0;
let directoryReads = 0;
let extraWorkspace = false;
const knowledgeReads: {
  workspace: string;
  view: string | null;
  session: string | null;
}[] = [];
let adminState: any = {
  revision: 1,
  actions: { manage_profiles: true, create_workspace: true },
  permissions: [
    { id: "admin.manage", label: "Administrer" },
    { id: "knowledge.certify", label: "Certifier" },
  ],
  profiles: [
    {
      id: "admin",
      label: "Admin",
      permissions: ["admin.manage"],
      system: true,
      revision: 1,
    },
    {
      id: "steward",
      label: "Steward",
      permissions: ["knowledge.certify"],
      system: true,
      revision: 1,
    },
  ],
  users: [
    {
      id: "requester",
      display_name: "Camille",
      status: "active",
      assignments: [
        {
          workspace_id: "business",
          profile_ids: ["admin", "steward"],
          sources: ["db"],
          connections: [],
          revision: 1,
        },
      ],
    },
  ],
  workspaces: [
    {
      id: "business",
      label: "Espace métier",
      actions: {
        manage_members: true,
        manage_workspace: true,
        manage_policy: true,
        manage_verification: true,
      },
      sources: ["db"],
      connections: [],
      managed: true,
      status: "active",
      revision: 1,
    },
  ],
  policies: [
    { workspace_id: "business", consult: ["*"], exploit: ["*"], revision: 1 },
  ],
  verification_profiles: [],
  source_catalog: [{ id: "db", label: "Source métier" }],
  connection_catalog: [],
};
const capabilities = {
  can_accept: true,
  can_refuse: true,
  can_verify: true,
  can_certify: false,
  can_edit_policy: false,
  can_exploit: false,
  can_review: true,
  can_withdraw: false,
  can_archive: false,
};
let knowledge: any[] = [
  {
    id: "note",
    kind: "annotation",
    version_id: "v-note",
    revision: 1,
    state_revision: 1,
    policy_revision: 1,
    status: "proposed",
    category: "warning",
    content: "Les montants doivent être comparés hors taxes.",
    scope: { resource: "data://db/table" },
    sources: ["db"],
    requester_id: "requester",
    certification_status: "none",
    capabilities,
    session_id: "one",
    policy: { consult: ["*"], exploit: ["*"] },
  },
  {
    id: "join",
    kind: "relation",
    version_id: "v-join",
    revision: 1,
    state_revision: 1,
    policy_revision: 1,
    status: "proposed",
    content: {
      description: "Fournisseurs et contrats",
      source: "contrats",
      target: "fournisseurs",
      keys: [{ source: "fournisseur_id", target: "id" }],
      cardinality: "many_to_one",
      temporal: { valid_from: "debut", valid_to: "fin" },
    },
    scope: { source: "contrats", target: "fournisseurs" },
    sources: ["db"],
    requester_id: "requester",
    certification_status: "none",
    capabilities,
    session_id: "one",
  },
  {
    id: "legacy",
    kind: "annotation",
    version_id: "legacy-original-version",
    revision: 1,
    state_revision: 7,
    policy_revision: 1,
    status: "historical",
    legacy_review_required: true,
    category: "warning",
    content: "Règle historique à réexaminer.",
    scope: { resource: "data://db/table" },
    sources: ["db"],
    requester_id: "unassigned:legacy",
    certification_status: "none",
    capabilities: {
      can_verify: true,
      can_accept: false,
      can_certify: false,
      can_exploit: false,
    },
  },
];
const historicalVersions = new Map<string, any[]>();
const revokedVersions = new Set<string>();
let documents: any[] = [];
const commands: any[] = [];
let failCertification = false;
const streams = new Set<http.ServerResponse>();
const reference = {
  id: "observed",
  session_id: "one",
  resource: "data://db/table",
  kind: "table",
  name: "Fournisseurs",
  source: "Source métier",
  description: "Référentiel des fournisseurs",
  comment: "Identifiant stable",
  observed_at: 1,
  status: "ready",
  columns: [{ name: "id", type: "integer" }],
  annotations: [
    { id: "n", category: "warning", content: "Vérifier les doublons." },
  ],
  annotation_counts: { warning: 1 },
  sample_available: true,
  url: "/api/v1/object-references/observed",
};
const server = http.createServer(async (req, res) => {
  try {
    const url = new URL(req.url!, "http://localhost");
    const json = (v: unknown, code = 200) => {
      res.writeHead(code, { "Content-Type": "application/json" });
      res.end(JSON.stringify(v));
    };
    const body = async () => {
      const buffers = [];
      for await (const chunk of req) buffers.push(chunk);
      return Buffer.concat(buffers);
    };
    if (url.pathname === "/api/v1/status")
      return json({
        schema_version: 1,
        presentation_version: 2,
        version: productVersion,
        status: "ready",
        authentication: {
          mode: "oidc",
          configured: true,
          login_url: "/auth/login",
        },
        providers: [{ id: "codex", status: "ready" }],
      });
    if (url.pathname === "/api/v1/me")
      return json({
        user_id: actor,
        display_name: "Camille",
        can_admin: adminAccess,
        permissions: adminAccess
          ? ["product.admin", "knowledge.certify"]
          : ["knowledge.policy.manage"],
        workspaces: [
          {
            id: "business",
            label: "Espace métier",
            permissions: workspacePermissions,
          },
          ...(extraWorkspace
            ? [
                {
                  id: "secondary",
                  label: "Autre espace",
                  permissions: workspacePermissions,
                },
              ]
            : []),
        ],
        accounts: [
          {
            account_id: "personal",
            provider: "codex",
            status: "connected",
            label: "Compte de recette",
          },
        ],
      });
    if (url.pathname === "/api/v1/sessions") return json({ sessions });
    if (url.pathname === "/api/v1/model-catalog")
      return json({
        presentation_version: 2,
        catalog_revision: "fixture",
        defaults: selection,
        instances: [
          {
            id: "native",
            driver_kind: "codex",
            label: "Compte de recette",
            connection_mode: "native_subscription",
            billing_mode: "subscription",
            status: "ready",
            models: [
              {
                id: "fixture",
                label: "Modèle de recette",
                qualified: true,
                options: [],
              },
            ],
          },
        ],
      });
    if (
      url.pathname.includes("/sessions/") &&
      url.pathname.endsWith("/history")
    )
      return json({
        presentation_version: 2,
        snapshot_sequence: 5,
        items: [
          ...(url.pathname.endsWith("/verification/history")
            ? [
                {
                  kind: "activity",
                  id: "before",
                  name: "schema",
                  label: "Inspecter le schéma",
                  task_id: "task",
                  group_id: "same-provider-group",
                  status: "completed",
                  first_sequence: 1,
                  last_sequence: 1,
                },
                {
                  kind: "activity",
                  id: "refused-before-handler",
                  name: "harness_capabilities",
                  label: "Consulter les capacités",
                  task_id: "task",
                  group_id: "same-provider-group",
                  status: "failed",
                  first_sequence: 2,
                  last_sequence: 2,
                  counts_as_operation: false,
                  admission_refused: true,
                  handler_executed: false,
                  error_code: "context_result_budget_exceeded",
                },
                {
                  kind: "message",
                  id: "progress",
                  role: "assistant",
                  task_id: "task",
                  channel: "commentary",
                  text: "Le premier contrôle est terminé.",
                  complete: true,
                  first_sequence: 3,
                  last_sequence: 3,
                },
                {
                  kind: "activity",
                  id: "after",
                  name: "lineage",
                  label: "Parcourir le lignage",
                  task_id: "task",
                  group_id: "same-provider-group",
                  status: "completed",
                  first_sequence: 4,
                  last_sequence: 4,
                },
              ]
            : []),
          {
            kind: "message",
            id: "answer",
            role: "assistant",
            task_id: "task",
            text: "Voir [Fournisseurs](/api/v1/object-references/observed).",
            channel: "final",
            sources: [{ label: "Fournisseurs", reference_id: "observed" }],
            complete: true,
            first_sequence: 5,
            last_sequence: 5,
          },
        ],
        has_more: false,
        next_cursor: null,
      });
    if (url.pathname.endsWith("/events")) return json({ events: [] });
    if (url.pathname.endsWith("/stream")) {
      res.writeHead(200, { "Content-Type": "text/event-stream" });
      res.write(": ready\n\n");
      streams.add(res);
      res.on("close", () => streams.delete(res));
      return;
    }
    if (url.pathname.endsWith("/artifacts")) return json({ artifacts: [] });
    if (url.pathname === "/api/v1/workspaces/business/directory") {
      directoryReads++;
      return json({
        members: [
          { user_id: "requester", display_name: "Camille", status: "active" },
        ],
      });
    }
    if (url.pathname === "/api/v1/admin/state") {
      adminReads++;
      return adminAccess
        ? json(adminState)
        : json({ detail: { code: "administration_denied" } }, 403);
    }
    if (url.pathname.startsWith("/api/v1/admin/") && req.method !== "GET") {
      const data = JSON.parse((await body()).toString());
      commands.push({ path: url.pathname, data });
      assert.equal(data.expected_revision, adminState.revision);
      adminState = { ...adminState, revision: adminState.revision + 1 };
      if (url.pathname.includes("/profiles/")) {
        const id = url.pathname.split("/").at(-1);
        adminState.profiles = [
          ...adminState.profiles.filter((p: any) => p.id !== id),
          { id, ...data, system: false, revision: 1 },
        ];
      }
      if (url.pathname.endsWith("/verification-profile")) {
        assert.equal("account_id" in data, false);
        adminState.verification_profiles = [
          { workspace_id: "business", ...data, revision: adminState.revision },
        ];
      }
      return json(adminState);
    }
    if (
      /^\/api\/v1\/workspaces\/(business|secondary)\/knowledge\/inbox$/.test(
        url.pathname,
      )
    ) {
      const workspace = url.pathname.split("/")[4];
      knowledgeReads.push({
        workspace,
        view: "inbox",
        session: url.searchParams.get("session_id"),
      });
      const items =
        workspace === "business"
          ? knowledge.filter(
              (k) => k.requester_id === actor && k.status === "proposed",
            )
          : [];
      return json({
        workspace_id: workspace,
        pending_count: items.length,
        items,
        notifications: items.map((item) => ({
          id: `${workspace}/${actor}/${item.id}/${item.version_id}`,
          workspace_id: workspace,
          object_id: item.id,
          version_id: item.version_id,
          change: "knowledge.proposed",
        })),
      });
    }
    if (url.pathname === "/api/v1/workspaces/secondary/knowledge") {
      knowledgeReads.push({
        workspace: "secondary",
        view: url.searchParams.get("view"),
        session: url.searchParams.get("session_id"),
      });
      return json({ items: [], total: 0, next_cursor: null });
    }
    if (url.pathname === "/api/v1/workspaces/business/knowledge") {
      knowledgeReads.push({
        workspace: "business",
        view: url.searchParams.get("view"),
        session: url.searchParams.get("session_id"),
      });
      let items = knowledge.filter(
        (k) =>
          actor === k.requester_id ||
          k.certification_status === "certified" ||
          (adminAccess && k.status === "historical"),
      );
      const view = url.searchParams.get("view");
      if (view === "proposals")
        items = items.filter((k) => k.status === "proposed");
      if (view === "personal_history")
        items = items.filter((k) => k.requester_id === actor);
      if (view === "personal")
        items = items.filter((k) => k.status === "personal");
      if (view === "review")
        items = items.filter(
          (k) =>
            k.status === "personal" && k.certification_status !== "certified",
        );
      if (view === "certified")
        items = items.filter((k) => k.certification_status === "certified");
      if (view === "historical")
        items = items.filter((k) => k.status === "historical");
      if (url.searchParams.get("session_id"))
        items = items.filter(
          (k) => k.session_id === url.searchParams.get("session_id"),
        );
      if (url.searchParams.get("kind"))
        items = items.filter((k) => k.kind === url.searchParams.get("kind"));
      if (url.searchParams.get("status"))
        items = items.filter(
          (k) => k.status === url.searchParams.get("status"),
        );
      return json({ items, next_cursor: null, total: items.length });
    }
    const match =
      /^\/api\/v1\/workspaces\/business\/knowledge\/([^/]+)(?:\/(.+))?$/.exec(
        url.pathname,
      );
    if (match) {
      const item = knowledge.find((k) => k.id === match[1]);
      if (!item) return json({ error: { message: "Absent" } }, 404);
      if (req.method === "GET") {
        if (match[2] === "history")
          return json({
            items: [item, ...(historicalVersions.get(item.id) ?? [])],
            events: [
              {
                id: "accept-event",
                actor_id: "requester",
                operation: "accept",
                reason: "Énoncé relu",
                state_revision: item.state_revision,
                version_id: item.version_id,
                created_at: 1,
              },
            ],
          });
        const version = url.searchParams.get("version_id");
        if (version) {
          const exact = [item, ...(historicalVersions.get(item.id) ?? [])].find(
            (row) => row.version_id === version,
          );
          if (!exact || revokedVersions.has(version))
            return json(
              {
                detail: {
                  code: "knowledge_not_found",
                  message: "Connaissance indisponible.",
                },
              },
              404,
            );
          return json({ item: exact });
        }
        return json({ item });
      }
      const data = JSON.parse((await body()).toString());
      commands.push({ path: url.pathname, data });
      assert.equal(data.version_id, item.version_id);
      if (match[2] === "verify") {
        assert.equal(data.expected_revision, item.state_revision);
        const linked =
          item.status === "historical"
            ? "historical-verification"
            : "verification";
        item.verification = {
          operation_id: "operation-" + item.id,
          session_id: linked,
          status: "queued",
        };
        item.capabilities = { ...item.capabilities, can_verify: false };
        if (item.relation_cardinality)
          item.relation_cardinality.can_complete = false;
        if (!sessions.some((s) => s.id === linked))
          sessions.push(
            session(
              linked,
              item.status === "historical"
                ? "Réexamen de la règle historique"
                : "Vérification de la jointure",
            ),
          );
        return json({
          operation_id: item.verification.operation_id,
          session_id: linked,
          status: "queued",
        });
      }
      assert.equal(data.expected_revision, item.state_revision);
      if (data.action === "certify") {
        // Keep the pending state observable, including a second physical click.
        await new Promise((resolve) => setTimeout(resolve, 200));
        if (failCertification)
          return json(
            {
              detail: {
                code: "certification_unavailable",
                message: "Certification temporairement indisponible.",
              },
            },
            503,
          );
      }
      item.state_revision++;
      if (data.action === "accept") {
        item.status = "personal";
        item.capabilities = {
          ...capabilities,
          can_accept: false,
          can_refuse: false,
          can_certify: true,
          can_edit_policy: true,
          can_exploit: true,
          can_archive: true,
        };
      }
      if (data.action === "refuse") {
        item.status = "refused";
        item.capabilities = {
          ...item.capabilities,
          can_accept: false,
          can_refuse: false,
        };
      }
      if (data.action === "certify") {
        const audience = data.policy ?? item.policy;
        assert.ok(
          audience?.consult?.length,
          "Certification must bind a nonempty consultation audience",
        );
        item.status = "certified";
        item.certification_status = "certified";
        item.capabilities.can_certify = false;
      }
      if (data.policy) item.policy = data.policy;
      if (data.action === "archive") {
        assert.ok(data.reason?.trim());
        item.status = "archived";
        item.capabilities = {
          ...item.capabilities,
          can_archive: false,
          can_exploit: false,
        };
      }
      return json({ item });
    }
    if (url.pathname === "/api/v1/document-formats")
      return json({
        formats: [
          { format: "csv", max_bytes: 50 * 1024 ** 2, notes: [] },
          { format: "xlsx", max_bytes: 30 * 1024 ** 2, notes: [] },
          { format: "md", max_bytes: 8 * 1024 ** 2, notes: [] },
          { format: "pdf", max_bytes: 64 * 1024 ** 2, notes: ["Sans OCR"] },
        ],
        max_files_per_message: 20,
      });
    if (url.pathname.endsWith("/documents") && req.method === "POST") {
      const bytes = await body();
      assert.ok(req.headers["idempotency-key"]);
      const doc = {
        id: "document",
        session_id: "one",
        name: url.searchParams.get("filename"),
        format: "md",
        sha256: "digest",
        bytes: bytes.length,
        version: 1,
        direction: "input",
        upload_status: "ready",
        extraction_status: "ready",
        error_code: null,
        created_at: 1,
        url: "/api/v1/documents/document/content",
        extraction_url: "/api/v1/documents/document/extraction",
      };
      documents = [doc];
      return json({ document: doc }, 201);
    }
    if (url.pathname.endsWith("/documents"))
      return json({ documents, outputs: [], next_offset: null });
    if (url.pathname.endsWith("/extraction"))
      return json({
        document_id: "document",
        status: "ready",
        error_code: null,
        parser_version: "fixture",
        segments: [
          {
            text: "# Référentiel\nTexte du document",
            locator: { kind: "line", start: 1 },
          },
        ],
        truncated: false,
        next_offset: null,
      });
    if (url.pathname.endsWith("/messages")) {
      const data = JSON.parse((await body()).toString());
      commands.push({ path: url.pathname, data });
      return json({ task_id: "task-message" }, 202);
    }
    if (url.pathname === "/api/v1/object-references/observed")
      return json({ reference });
    if (url.pathname === "/api/v1/object-references/observed/sample") {
      commands.push({ path: url.pathname });
      return json({
        reference_id: "observed",
        columns: ["id"],
        rows: [[42]],
        truncated: false,
        observed_at: 1,
      });
    }
    if (url.pathname.startsWith("/api/"))
      return json(
        { error: { message: `Fixture route absent: ${url.pathname}` } },
        404,
      );
    const pathname = url.pathname.replace(/^\/console\/?/, "") || "index.html";
    const file = path.resolve(web, pathname);
    if (!file.startsWith(web + path.sep)) return res.end();
    const data = await readFile(file);
    res.writeHead(200, {
      "Content-Type":
        (
          {
            ".html": "text/html",
            ".js": "text/javascript",
            ".css": "text/css",
            ".svg": "image/svg+xml",
            ".woff2": "font/woff2",
          } as any
        )[path.extname(file)] ?? "application/octet-stream",
      "Content-Security-Policy": csp,
    });
    res.end(data);
  } catch (e) {
    console.error(e);
    res.writeHead(500, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ error: { message: String(e) } }));
  }
});
await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
const address = server.address();
assert(address && typeof address !== "string");
const browser = await chromium.launch({ headless: true });
const browserContext = await browser.newContext({
  viewport: { width: 1440, height: 1000 },
});
const page = await browserContext.newPage();
const errors: string[] = [];
page.on("pageerror", (e) => errors.push(e.message));
const checks: string[] = [];
page.setDefaultTimeout(15000);
async function accessible(label: string) {
  const result = await new AxeBuilder({ page }).analyze();
  assert.deepEqual(
    result.violations
      .filter((v) => ["critical", "serious"].includes(v.impact ?? ""))
      .map((v) => ({ id: v.id, targets: v.nodes.map((n) => n.target) })),
    [],
    label,
  );
  checks.push(`accessibility_${label.toLowerCase().replaceAll(" ", "_")}`);
}
try {
  await page.goto(`http://127.0.0.1:${address.port}/console/`);
  await page.getByRole("heading", { name: "Accueil", exact: true }).waitFor();
  await page.getByRole("heading", { name: "Camille", exact: true }).waitFor();
  checks.push("hub_real_renderer");
  await page.getByRole("button", { name: "KM", exact: true }).click();
  await page
    .getByRole("tab", { name: "Mes propositions", exact: true })
    .click();
  await page
    .getByRole("button", {
      name: "Les montants doivent être comparés hors taxes.",
      exact: true,
    })
    .click();
  await page.getByRole("button", { name: "Accepter", exact: true }).click();
  await page.getByRole("dialog").waitFor({ state: "hidden" });
  assert.equal(knowledge[0].status, "personal");
  await accessible("KM after acceptance");
  checks.push("requester_accepts_exact_version");
  const previousViewport = page.viewportSize()!;
  await page.setViewportSize({ width: 980, height: 815 });
  knowledge[0].policy = { consult: ["*"], exploit: ["*"] };
  await page.getByRole("tab", { name: "À certifier", exact: true }).click();
  await page
    .getByRole("button", {
      name: "Les montants doivent être comparés hors taxes.",
      exact: true,
    })
    .click();
  await page
    .getByRole("button", { name: "Historique des versions", exact: true })
    .click();
  await page
    .getByText("Révision 1 · Personnelle · Non certifiée", { exact: true })
    .waitFor();
  await page.getByText("Décisions et motifs", { exact: true }).click();
  await page.getByText("Énoncé relu", { exact: true }).waitFor();
  await page
    .getByRole("button", { name: "Certifier pour cet espace", exact: true })
    .click();
  const certification = page.getByRole("dialog", {
    name: "Confirmer la certification",
    exact: true,
  });
  await certification.waitFor();
  const confirmCertification = certification.getByRole("button", {
    name: "Confirmer la certification",
    exact: true,
  });
  // Never click/scroll the confirmation before checking it: Playwright would
  // otherwise conceal the regression by scrolling invisible controls into view.
  async function assertExposed(locator: typeof confirmCertification) {
    await locator.waitFor();
    const bounds = await locator.evaluate((element) => {
      const box = element.getBoundingClientRect();
      let top = 0,
        bottom = window.innerHeight;
      for (
        let parent = element.parentElement;
        parent;
        parent = parent.parentElement
      ) {
        if (
          /(auto|scroll|hidden|clip)/.test(getComputedStyle(parent).overflowY)
        ) {
          const area = parent.getBoundingClientRect();
          top = Math.max(top, area.top);
          bottom = Math.min(bottom, area.bottom);
        }
      }
      return {
        top: box.top,
        bottom: box.bottom,
        visibleTop: top,
        visibleBottom: bottom,
      };
    });
    assert.ok(
      bounds.top >= bounds.visibleTop && bounds.bottom <= bounds.visibleBottom,
      JSON.stringify(bounds),
    );
  }
  await assertExposed(confirmCertification);
  assert.equal(await confirmCertification.isDisabled(), false);
  await page.waitForFunction(
    () => document.activeElement?.textContent === "Annuler la certification",
  );
  assert.equal(commands.filter((c) => c.data?.action === "certify").length, 0);
  await page.screenshot({
    path: path.join(out, "certification-visible.png"),
    fullPage: true,
  });
  await page.keyboard.press("Escape");
  await certification.waitFor({ state: "hidden" });
  await page.waitForFunction(
    () => document.activeElement?.textContent === "Certifier pour cet espace",
  );
  assert.equal(commands.filter((c) => c.data?.action === "certify").length, 0);
  await page
    .getByRole("dialog", { name: "Fiche d’annotation", exact: true })
    .getByRole("button", { name: "Close", exact: true })
    .click();
  // An older accepted version may have no diffusion policy: certification must
  // expose this and atomically attach the steward's chosen audience.
  knowledge[0].policy = { consult: [], exploit: [] };
  await page
    .getByRole("button", {
      name: "Les montants doivent être comparés hors taxes.",
      exact: true,
    })
    .click();
  await page
    .getByRole("button", { name: "Certifier pour cet espace", exact: true })
    .click();
  await certification.waitFor();
  await assertExposed(confirmCertification);
  assert.equal(await confirmCertification.isDisabled(), true);
  const consultationAudience = page.getByRole("group", {
    name: "Consultation",
    exact: true,
  });
  await consultationAudience
    .getByRole("checkbox", {
      name: "Membres autorisés de l’espace",
      exact: true,
    })
    .check();
  assert.equal(await confirmCertification.isDisabled(), false);
  await page
    .getByRole("textbox", { name: "Motif", exact: true })
    .fill("Relu pour diffusion");
  // Another browser/server decision arrives while the local form is dirty.
  // Neither the dialog nor the selected audience/reason may disappear.
  knowledge[0].state_revision++;
  knowledge[0].verification = {
    operation_id: "blocked-verification",
    session_id: "one",
    status: "completed",
    outcome: {
      schema_version: 1,
      status: "blocked",
      reason: "no_source_checked",
    },
  };
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await certification
    .getByRole("button", { name: "Revenir à la fiche", exact: true })
    .waitFor();
  assert.equal(await confirmCertification.isDisabled(), true);
  assert.equal(
    await consultationAudience
      .getByRole("checkbox", {
        name: "Membres autorisés de l’espace",
        exact: true,
      })
      .isChecked(),
    true,
  );
  assert.equal(
    await page
      .getByRole("textbox", { name: "Motif", exact: true })
      .inputValue(),
    "Relu pour diffusion",
  );
  await certification
    .getByRole("button", { name: "Revenir à la fiche", exact: true })
    .click();
  await certification.waitFor({ state: "hidden" });
  await page
    .getByRole("button", { name: "Charger la version actuelle", exact: true })
    .click();
  await page.getByText("Vérification bloquée", { exact: false }).waitFor();
  await page
    .getByRole("button", { name: "Certifier pour cet espace", exact: true })
    .click();
  await accessible("Certification audience");
  await page.screenshot({
    path: path.join(out, "certification-audience.png"),
    fullPage: true,
  });
  failCertification = true;
  await confirmCertification.click();
  await certification.getByRole("alert").waitFor();
  await assertExposed(certification.getByRole("alert"));
  assert.equal(knowledge[0].certification_status, "none");
  assert.equal(
    await certification
      .getByRole("textbox", { name: "Motif", exact: true })
      .inputValue(),
    "Relu pour diffusion",
  );
  failCertification = false;
  const requestsBeforeConfirm = commands.filter(
    (c) => c.data?.action === "certify",
  ).length;
  // Physical double click: the second click must not enqueue another mutation.
  await confirmCertification.dblclick();
  await page.getByRole("dialog").waitFor({ state: "hidden" });
  const requests = commands.filter((c) => c.data?.action === "certify");
  assert.equal(requests.length, requestsBeforeConfirm + 1);
  assert.equal(
    requests.at(-1).data.idempotency_key,
    requests.at(-2).data.idempotency_key,
  );
  assert.equal(knowledge[0].certification_status, "certified");
  await page.setViewportSize(previousViewport);
  assert.deepEqual(commands.at(-1).data.policy, {
    consult: ["*"],
    exploit: [],
  });
  checks.push(
    "certification_visible_without_automatic_scrolling",
    "certification_cancel_restores_focus_without_mutation",
    "certification_error_visible_and_retry_idempotent",
    "certification_double_click_single_mutation",
    "separate_steward_certification",
    "empty_audience_requires_atomic_selection",
    "background_refresh_preserves_drafts_and_requires_conflict_review",
    "completed_verification_does_not_imply_success",
  );
  await page.getByRole("button", { name: "Admin", exact: true }).click();
  await page
    .getByRole("tab", { name: "Profils et droits", exact: true })
    .click();
  await page
    .getByRole("button", { name: "Nouveau profil", exact: true })
    .click();
  await page
    .getByRole("textbox", { name: "Identifiant", exact: true })
    .fill("analyste-special");
  await page
    .getByRole("textbox", { name: "Nom", exact: true })
    .fill("Analyste spécial");
  await page.getByRole("checkbox", { name: "Certifier", exact: true }).check();
  await page
    .getByRole("button", { name: "Enregistrer le profil", exact: true })
    .click();
  await page.getByText("Modification enregistrée.", { exact: true }).waitFor();
  assert.ok(adminState.profiles.some((p: any) => p.id === "analyste-special"));
  await accessible("Administration profiles");
  checks.push("admin_real_form_revision_and_permissions");
  await page
    .getByRole("tab", { name: "Politiques et vérification", exact: true })
    .click();
  await page.getByLabel("Espace", { exact: true }).selectOption("business");
  assert.equal(
    await page
      .getByRole("textbox", {
        name: "Référence du compte autorisé",
        exact: true,
      })
      .count(),
    0,
  );
  await page
    .getByRole("textbox", { name: "Fournisseur", exact: true })
    .fill("codex");
  await page
    .getByRole("textbox", { name: "Modèle", exact: true })
    .fill("fixture");
  await page
    .getByRole("button", {
      name: "Enregistrer le profil de vérification",
      exact: true,
    })
    .click();
  await page.getByText("Modification enregistrée.", { exact: true }).waitFor();
  assert.equal(adminState.verification_profiles[0].provider, "codex");
  checks.push("admin_native_verification_uses_requester_account");
  await page
    .locator("button.session")
    .filter({ hasText: "Analyse des fournisseurs" })
    .click();
  await page.getByTestId("composer-editor").waitFor();
  await page
    .getByRole("navigation", { name: "Vue de la conversation" })
    .getByRole("button", { name: "Documents", exact: true })
    .click();
  await page.locator('input[type="file"]').setInputFiles({
    name: "contexte.md",
    mimeType: "text/markdown",
    buffer: Buffer.from("# Référentiel\nTexte du document"),
  });
  await accessible("Documents panel");
  await page.getByRole("button", { name: "contexte.md", exact: true }).click();
  await page
    .getByText("# Référentiel\nTexte du document", { exact: true })
    .waitFor();
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "Référencer", exact: true }).click();
  await page
    .getByTestId("composer-editor")
    .fill("Analyser le document partagé @{contexte.md}");
  await page.getByRole("button", { name: "Envoyer la question" }).click();
  await page.waitForTimeout(100);
  assert.deepEqual(
    commands.find((c) => c.path.endsWith("/messages"))?.data.document_ids,
    ["document"],
  );
  checks.push("document_upload_extraction_and_explicit_message_version");
  await page
    .getByRole("link", { name: "Fournisseurs", exact: true })
    .first()
    .click();
  await page
    .getByRole("heading", { name: "Fournisseurs", exact: true })
    .waitFor();
  assert.equal(commands.filter((c) => c.path.endsWith("/sample")).length, 0);
  await page
    .getByRole("button", { name: "Afficher un échantillon", exact: true })
    .click();
  await page.getByRole("cell", { name: "42", exact: true }).waitFor();
  await accessible("Source inspector and sample");
  checks.push("citation_inspector_explicit_sample");
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: /propositions en attente/ }).click();
  await page
    .getByRole("button", { name: "Fournisseurs et contrats", exact: true })
    .click();
  const cardinalityPanel = page.getByRole("region", {
    name: "Cardinalité de la jointure",
  });
  await cardinalityPanel.getByText("Non mesurée", { exact: true }).waitFor();
  await cardinalityPanel
    .getByText("Plusieurs vers un (N:1)", { exact: true })
    .waitFor();
  await page.keyboard.press("Escape");
  knowledge[1].relation_cardinality = {
    expected: "unknown",
    status: "observed",
    can_complete: true,
    observation: {
      reference: "internal-validation",
      cardinality: "N:1",
      version_id: "v-join",
      relation_revision: "private-revision",
      measured_at: "2026-11-16T09:30:00Z",
      current_version: true,
      validation_status: "valid",
      freshness: "not_assumed",
      scope: {
        population: "filtered_rows",
        source: "db.billing.contracts",
        target: "db.billing.suppliers",
        source_rows: 12,
        target_rows: 3,
        source_grain: ["contract_id"],
        target_grain: ["supplier_sk"],
        keys: [{ source: "supplier_id", target: "supplier_id" }],
        predicate: { conditions: [{ column: "active", value: true }] },
      },
    },
  };
  knowledge[1].content.cardinality = "unknown";
  await page
    .getByRole("button", { name: "Fournisseurs et contrats", exact: true })
    .click();
  await cardinalityPanel.getByText("Non définie", { exact: true }).waitFor();
  await cardinalityPanel
    .getByText("Plusieurs vers un (N:1)", { exact: true })
    .waitFor();
  await cardinalityPanel
    .getByText("Mesurée sur le périmètre contrôlé", { exact: true })
    .waitFor();
  assert.equal(
    await cardinalityPanel.locator("time").getAttribute("datetime"),
    "2026-11-16T09:30:00.000Z",
  );
  await cardinalityPanel
    .getByText("Périmètre du contrôle", { exact: true })
    .click();
  await cardinalityPanel
    .getByText("db.billing.contracts", { exact: true })
    .waitFor();
  await cardinalityPanel.getByText("contract_id", { exact: true }).waitFor();
  assert.doesNotMatch(
    await cardinalityPanel.innerText(),
    /internal-validation|private-revision/,
  );
  await accessible("Expected and observed cardinalities");
  checks.push(
    "cardinality_separates_expected_observed_scope_date_and_no_automatic_acceptance",
  );
  await page
    .getByRole("button", { name: "Compléter la cardinalité", exact: true })
    .click();
  await page
    .getByRole("heading", { name: "Vérification de la jointure", exact: true })
    .waitFor();
  assert.equal(knowledge[1].status, "proposed");
  assert.equal(commands.filter((c) => c.path.endsWith("/verify")).length, 1);
  checks.push("verification_link_keeps_original");
  await page.getByText("Appel non exécuté.", { exact: true }).waitFor();
  await page
    .getByText("Le premier contrôle est terminé.", { exact: true })
    .waitFor();
  assert.equal(
    await page.getByText("1 consultation", { exact: true }).count(),
    2,
  );
  assert.equal(
    await page.getByText("3 consultations", { exact: true }).count(),
    0,
  );
  await accessible("Pre-admission incident");
  checks.push(
    "pre_admission_incident_preserves_chronology_without_incrementing_tool_counts",
  );
  await page
    .locator("button.session")
    .filter({ hasText: "Analyse des fournisseurs" })
    .click();
  await page.getByRole("button", { name: /propositions en attente/ }).click();
  await page
    .getByRole("button", { name: "Fournisseurs et contrats", exact: true })
    .click();
  assert.equal(
    await page
      .getByRole("button", { name: "Vérifier", exact: true })
      .isDisabled(),
    true,
  );
  await page
    .getByRole("button", { name: "Ouvrir la conversation liée", exact: true })
    .waitFor();
  checks.push("pending_verification_disabled_with_durable_link");
  await page.keyboard.press("Escape");
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: "KM", exact: true }).click();
  await page.getByRole("tab", { name: "Historique", exact: true }).click();
  await page.getByRole("cell", { name: "À réexaminer", exact: true }).waitFor();
  await page
    .getByRole("button", {
      name: "Règle historique à réexaminer.",
      exact: true,
    })
    .click();
  await page.getByRole("button", { name: "Réexaminer", exact: true }).waitFor();
  assert.equal(
    await page.getByRole("button", { name: "Vérifier", exact: true }).count(),
    0,
  );
  assert.equal(
    await page.getByRole("button", { name: "Accepter", exact: true }).count(),
    0,
  );
  assert.equal(
    await page.getByRole("button", { name: "Certifier", exact: true }).count(),
    0,
  );
  await page.screenshot({
    path: path.join(out, "historical-reexamination.png"),
    fullPage: true,
  });
  await page.getByRole("button", { name: "Réexaminer", exact: true }).click();
  await page
    .getByRole("heading", {
      name: "Réexamen de la règle historique",
      exact: true,
    })
    .waitFor();
  const historicalCommand = commands.find((c) =>
    c.path.endsWith("/legacy/verify"),
  );
  assert.deepEqual(historicalCommand.data, {
    version_id: "legacy-original-version",
    expected_revision: 7,
    idempotency_key: historicalCommand.data.idempotency_key,
  });
  assert.ok(historicalCommand.data.idempotency_key);
  assert.equal(knowledge[2].status, "historical");
  assert.equal(knowledge[2].requester_id, "unassigned:legacy");
  assert.equal(knowledge[2].capabilities.can_exploit, false);
  assert.equal(knowledge[2].capabilities.can_certify, false);
  checks.push(
    "historical_reexamination_label_exact_command_and_original_preserved",
  );
  await page.getByRole("button", { name: "Accueil", exact: true }).click();
  await page.getByRole("heading", { name: "Accueil", exact: true }).waitFor();
  const axe = await new AxeBuilder({ page }).analyze();
  const severe = axe.violations.filter((v) =>
    ["critical", "serious"].includes(v.impact ?? ""),
  );
  assert.deepEqual(
    severe.map((v) => ({ id: v.id, targets: v.nodes.map((n) => n.target) })),
    [],
  );
  checks.push("hub_accessibility_no_serious_critical");
  await page.screenshot({ path: path.join(out, "hub.png"), fullPage: true });
  adminAccess = false;
  workspacePermissions = ["conversation.read", "knowledge.policy.manage"];
  const previousAdminReads = adminReads;
  await page.reload();
  await page.getByRole("heading", { name: "Camille", exact: true }).waitFor();
  assert.equal(
    await page
      .getByRole("button", { name: "Nouvelle conversation", exact: true })
      .count(),
    0,
  );
  assert.equal(
    await page.getByRole("button", { name: "Admin", exact: true }).count(),
    0,
  );
  await page.screenshot({
    path: path.join(out, "read-only.png"),
    fullPage: true,
  });
  await page.keyboard.press("Alt+n");
  assert.equal(await page.getByRole("dialog").count(), 0);
  await page.keyboard.press("Control+k");
  await page.getByRole("dialog").waitFor();
  assert.equal(
    await page
      .getByRole("option", { name: "Nouvelle conversation", exact: true })
      .count(),
    0,
  );
  await page.keyboard.press("Escape");
  checks.push("iam_read_only_hides_creation_and_guards_keyboard");
  await page.getByRole("button", { name: "KM", exact: true }).click();
  await page
    .getByRole("tab", { name: "Certifiées dans cet espace", exact: true })
    .click();
  await page
    .getByRole("button", {
      name: "Les montants doivent être comparés hors taxes.",
      exact: true,
    })
    .click();
  await page.getByRole("button", { name: "Droits", exact: true }).click();
  await page
    .getByRole("checkbox", { name: "Camille", exact: true })
    .first()
    .waitFor();
  assert.ok(directoryReads > 0);
  assert.equal(adminReads, previousAdminReads);
  checks.push("steward_named_audiences_without_admin_access");
  const consultation = page.getByRole("group", {
    name: "Consultation",
    exact: true,
  });
  await consultation
    .getByRole("checkbox", { name: "Camille", exact: true })
    .check();
  const readsBeforeRefresh = knowledgeReads.length;
  const publishedElsewhere = {
    ...knowledge[0],
    id: "published-elsewhere",
    version_id: "external-version",
    content: "Une connaissance certifiée depuis une autre session.",
    capabilities: {},
  };
  knowledge.push(publishedElsewhere);
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  // The list behind the modal updates without clearing the active form.
  await page
    .getByText(publishedElsewhere.content, { exact: true })
    .waitFor({ state: "attached" });
  assert.ok(knowledgeReads.length > readsBeforeRefresh);
  assert.equal(
    await consultation
      .getByRole("checkbox", { name: "Camille", exact: true })
      .isChecked(),
    true,
  );
  await page
    .getByRole("button", { name: "Enregistrer les droits", exact: true })
    .click();
  await page.getByText("Modification enregistrée.", { exact: true }).waitFor();
  assert.equal(commands.at(-1).data.version_id, knowledge[0].version_id);
  assert.equal(
    commands.at(-1).data.expected_revision,
    knowledge[0].state_revision - 1,
  );
  assert.deepEqual(knowledge[0].policy.consult, ["*", "requester"]);
  knowledge.splice(knowledge.indexOf(publishedElsewhere), 1);
  checks.push(
    "focus_refresh_discovers_publication_without_losing_editor",
    "policy_save_sends_exact_version_and_cas",
  );
  await page.screenshot({
    path: path.join(out, "steward-policy.png"),
    fullPage: true,
  });
  const archiveCommandsBefore = commands.filter(
    (command) => command.data?.action === "archive",
  ).length;
  await page.getByRole("button", { name: "Archiver", exact: true }).click();
  const archiveDialog = page.getByRole("dialog", {
    name: "Archiver cette connaissance",
    exact: true,
  });
  await archiveDialog
    .getByRole("button", { name: "Annuler", exact: true })
    .click();
  assert.equal(
    commands.filter((command) => command.data?.action === "archive").length,
    archiveCommandsBefore,
  );
  await page.getByRole("button", { name: "Archiver", exact: true }).click();
  assert.equal(
    await archiveDialog
      .getByRole("button", { name: "Confirmer l’archivage", exact: true })
      .isDisabled(),
    true,
  );
  await archiveDialog
    .getByRole("textbox", { name: "Motif de l’archivage", exact: true })
    .fill("Règle remplacée après revue");
  await archiveDialog
    .getByRole("button", { name: "Confirmer l’archivage", exact: true })
    .click();
  await archiveDialog.waitFor({ state: "hidden" });
  assert.equal(knowledge[0].status, "archived");
  assert.equal(commands.at(-1).data.action, "archive");
  assert.equal(commands.at(-1).data.reason, "Règle remplacée après revue");
  assert.equal(
    await page.getByRole("button", { name: "Archiver", exact: true }).count(),
    0,
  );
  checks.push(
    "archive_confirmation_reason_version_cas_and_cancel_without_effect",
  );
  // The personal entry point and counters cannot depend on a surviving chat.
  sessions = [];
  extraWorkspace = true;
  const longStatement =
    "Le contrôle historique conserve toutes ses conditions contractuelles. "
      .repeat(24)
      .trim();
  const ownRecord = (id: string, status: string, content: string) => ({
    ...knowledge[0],
    id,
    version_id: `v-${id}`,
    status,
    content,
    certification_status: "none",
    capabilities: {},
    session_id: "deleted-source",
    source_session_available: false,
  });
  knowledge.push(
    ownRecord("own-refused", "refused", "Proposition refusée par Camille."),
    ownRecord("own-historical", "historical", "Ancienne règle personnelle."),
    ownRecord("own-long", "refused", longStatement),
    {
      ...ownRecord("foreign", "proposed", "Proposition privée d’un collègue."),
      requester_id: "colleague",
    },
  );
  knowledge[1].source_session_available = false;
  knowledge[1].verification = {
    ...knowledge[1].verification,
    status: "unavailable",
    available: false,
    relaunch_required: true,
  };
  knowledge[1].capabilities.can_verify = true;
  knowledge[1].title = "Fournisseurs et contrats";
  knowledge[1].summary =
    "Associer chaque contrat à son fournisseur pendant sa période de validité.";
  knowledge[1].provenance = {
    support: {
      observation: "Les clés fournisseur sont uniques.",
      sql: "SELECT count(*) FROM fournisseurs",
    },
    _harness_origin: {
      session_id: "internal-private-conversation",
      task_id: "internal-private-task",
    },
    version_id: "internal-private-version",
    sha256: "a".repeat(64),
    score: 0.99,
  };
  await page.goto(
    `http://127.0.0.1:${address.port}/console/#/home?workspace=business`,
  );
  await page.reload();
  await page.getByRole("heading", { name: "Camille", exact: true }).waitFor();
  assert.equal(await page.locator("button.session").count(), 0);
  await page
    .getByRole("button", { name: "1 propositions en attente", exact: true })
    .waitFor();
  await page
    .getByText("1 proposition à accepter dans Mes propositions.", {
      exact: true,
    })
    .waitFor();
  await page
    .getByRole("button", { name: "Fermer l’information", exact: true })
    .click();
  const repeatedInbox = page.waitForResponse((response) =>
    response.url().endsWith("/knowledge/inbox"),
  );
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await (await repeatedInbox).finished();
  await page.evaluate(
    () =>
      new Promise<void>((resolve) =>
        requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
      ),
  );
  assert.equal(
    await page
      .getByText("1 proposition à accepter dans Mes propositions.", {
        exact: true,
      })
      .count(),
    0,
  );
  assert.equal(
    await page
      .getByRole("button", { name: "1 propositions en attente", exact: true })
      .count(),
    1,
  );
  checks.push(
    "dismissed_knowledge_notice_stays_dismissed_after_repeated_inbox_poll_with_canonical_badge",
  );
  await page.getByRole("button", { name: /Menu utilisateur/ }).click();
  await page.getByRole("menuitem", { name: /Mes propositions/ }).click();
  await page
    .getByRole("heading", { name: "Mes propositions", level: 2, exact: true })
    .waitFor();
  assert.equal(
    await page
      .getByRole("tab", { name: "À accepter", exact: true })
      .getAttribute("aria-selected"),
    "true",
  );
  assert.equal(new URL(page.url()).hash, "#/proposals?workspace=business");
  await page
    .getByRole("button", { name: "Fournisseurs et contrats", exact: true })
    .waitFor();
  assert.equal(
    await page
      .getByRole("button", {
        name: "Proposition privée d’un collègue.",
        exact: true,
      })
      .count(),
    0,
  );
  assert.ok(
    knowledgeReads
      .filter((read) => read.view === "inbox" || read.view === "proposals")
      .every((read) => read.session === null),
  );
  const secondPage = await browserContext.newPage();
  await secondPage.goto(page.url());
  await secondPage
    .getByRole("button", { name: "1 propositions en attente", exact: true })
    .waitFor();
  await secondPage.close();
  checks.push(
    "personal_menu_without_conversations_default_pending_and_authoritative_multitab_count",
  );
  await page
    .getByRole("button", { name: "Fournisseurs et contrats", exact: true })
    .click();
  await page
    .getByRole("button", {
      name: "Conversation source indisponible",
      exact: true,
    })
    .waitFor();
  assert.equal(
    await page
      .getByRole("button", {
        name: "Conversation source indisponible",
        exact: true,
      })
      .isDisabled(),
    true,
  );
  assert.equal(
    await page
      .getByRole("button", {
        name: "Conversation liée indisponible",
        exact: true,
      })
      .isDisabled(),
    true,
  );
  await page.getByText("Provenance et fondements", { exact: true }).click();
  await page
    .getByText("Les clés fournisseur sont uniques.", { exact: true })
    .waitFor();
  await page
    .getByText("SELECT count(*) FROM fournisseurs", { exact: true })
    .waitFor();
  const detailText = await page.getByRole("dialog").innerText();
  assert.ok(
    detailText.includes("Plusieurs vers un (N:1)") &&
      detailText.includes("fournisseur_id") &&
      detailText.includes("debut") &&
      detailText.includes("fin"),
  );
  assert.doesNotMatch(
    detailText,
    /internal-private|a{64}|0\.99|Confiance|Score/,
  );
  await accessible("Personal evidence and unavailable conversations");
  await page.screenshot({
    path: path.join(out, "personal-proposal-evidence.png"),
    fullPage: true,
  });
  const previousVerify = commands
    .filter((command) => command.path.endsWith("/join/verify"))
    .at(-1);
  const original = JSON.stringify(knowledge[1].content);
  await page
    .getByRole("button", { name: "Relancer la vérification", exact: true })
    .click();
  await page
    .getByRole("heading", { name: "Vérification de la jointure", exact: true })
    .waitFor();
  assert.notEqual(
    commands.at(-1).data.idempotency_key,
    previousVerify.data.idempotency_key,
  );
  assert.equal(JSON.stringify(knowledge[1].content), original);
  assert.equal(knowledge[1].status, "proposed");
  checks.push(
    "deleted_source_and_review_links_disabled_explicit_relaunch_from_complete_fiche",
  );
  await page.getByRole("button", { name: /Menu utilisateur/ }).click();
  await page.getByRole("menuitem", { name: /Mes propositions/ }).click();
  await page.getByRole("tab", { name: "Mon historique", exact: true }).click();
  await page
    .getByRole("button", {
      name: "Proposition refusée par Camille.",
      exact: true,
    })
    .waitFor();
  await page
    .getByRole("button", { name: "Ancienne règle personnelle.", exact: true })
    .waitFor();
  await page.getByRole("cell", { name: "Archivée", exact: true }).waitFor();
  assert.equal(
    await page
      .getByRole("button", {
        name: "Proposition privée d’un collègue.",
        exact: true,
      })
      .count(),
    0,
  );
  await page
    .getByRole("combobox", { name: "Statut", exact: true })
    .selectOption("refused");
  const legacyLongButton = page.getByRole("button", {
    name: /^Le contrôle historique conserve/,
  });
  assert.ok((await legacyLongButton.innerText()).length <= 110);
  await legacyLongButton.click();
  await page.getByText(longStatement, { exact: true }).waitFor();
  await page.keyboard.press("Escape");
  await accessible("Personal history without steward role");
  checks.push(
    "own_history_all_states_without_steward_filters_and_full_legacy_statement",
  );
  await page.getByRole("button", { name: /Menu utilisateur/ }).click();
  await page.getByRole("menuitem", { name: /Mes propositions/ }).click();
  assert.equal(
    await page
      .getByRole("tab", { name: "À accepter", exact: true })
      .getAttribute("aria-selected"),
    "true",
  );
  assert.equal(
    await page
      .getByRole("combobox", { name: "Statut", exact: true })
      .inputValue(),
    "",
  );
  await page
    .getByRole("combobox", { name: "Espace courant", exact: true })
    .selectOption("secondary");
  await page
    .getByRole("button", { name: "0 propositions en attente", exact: true })
    .waitFor();
  await page
    .getByText("Aucune connaissance dans cette vue.", { exact: true })
    .waitFor();
  assert.equal(new URL(page.url()).hash, "#/proposals?workspace=secondary");
  await page.goBack();
  await page
    .getByRole("button", { name: "1 propositions en attente", exact: true })
    .waitFor();
  assert.equal(
    await page
      .getByRole("combobox", { name: "Espace courant", exact: true })
      .inputValue(),
    "business",
  );
  await page
    .getByRole("button", { name: "Fournisseurs et contrats", exact: true })
    .click();
  await page.getByRole("button", { name: "Refuser", exact: true }).click();
  await page
    .getByRole("button", { name: "0 propositions en attente", exact: true })
    .waitFor();
  await page.getByRole("tab", { name: "Mon historique", exact: true }).click();
  await page
    .getByRole("button", { name: "Fournisseurs et contrats", exact: true })
    .waitFor();
  checks.push(
    "workspace_picker_back_navigation_and_server_count_after_explicit_refusal",
  );
  const latestHistoryItem = {
    ...knowledge[0],
    id: "historical-grants",
    version_id: "history-v2",
    revision: 2,
    status: "certified",
    certification_status: "certified",
    capabilities: {},
    content: "Version courante de la source B.",
    sources: ["B"],
    verification: undefined,
  };
  const oldHistoryItem = {
    ...latestHistoryItem,
    version_id: "history-v1",
    revision: 1,
    status: "historical",
    content: "Ancienne règle confidentielle de la source A.",
    sources: ["A"],
  };
  knowledge.push(latestHistoryItem);
  historicalVersions.set(latestHistoryItem.id, [oldHistoryItem]);
  await page.getByRole("button", { name: "KM", exact: true }).click();
  await page
    .getByRole("tab", { name: "Certifiées dans cet espace", exact: true })
    .click();
  await page
    .getByRole("button", { name: latestHistoryItem.content, exact: true })
    .click();
  await page
    .getByRole("button", { name: "Historique des versions", exact: true })
    .click();
  await page.getByRole("button", { name: /^Révision 1 ·/ }).click();
  await page.getByText(oldHistoryItem.content, { exact: true }).waitFor();
  revokedVersions.add(oldHistoryItem.version_id);
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await page
    .getByRole("dialog", { name: "Connaissance indisponible", exact: true })
    .waitFor();
  assert.equal(
    await page.getByText(oldHistoryItem.content, { exact: true }).count(),
    0,
  );
  assert.equal(
    (
      await page.request.get(
        `http://127.0.0.1:${address.port}/api/v1/workspaces/business/knowledge/${latestHistoryItem.id}`,
      )
    ).status(),
    200,
  );
  await page.keyboard.press("Escape");
  revokedVersions.clear();
  await page
    .getByRole("button", { name: latestHistoryItem.content, exact: true })
    .click();
  await page
    .getByRole("button", { name: "Historique des versions", exact: true })
    .click();
  await page.getByRole("button", { name: /^Révision 1 ·/ }).waitFor();
  revokedVersions.add(oldHistoryItem.version_id);
  await page.getByRole("button", { name: /^Révision 1 ·/ }).click();
  await page
    .getByRole("dialog", { name: "Connaissance indisponible", exact: true })
    .waitFor();
  assert.equal(
    await page.getByText(oldHistoryItem.content, { exact: true }).count(),
    0,
  );
  checks.push(
    "historical_version_reauthorized_on_refresh_and_before_reopening_despite_accessible_head",
  );
  assert.deepEqual(errors, []);
  await writeFile(
    path.join(out, "result.json"),
    JSON.stringify(
      {
        scope:
          "Local deterministic API fixture and built production renderer; no source/account/model calls",
        product_manifest: JSON.parse(
          await readFile(
            path.join(root, "src/harness/product_manifest.json"),
            "utf8",
          ),
        ),
        renderer_files_sha256: await fingerprint(web),
        runtime: {
          node: process.version,
          platform: process.platform,
          browser: browser.version(),
        },
        checks,
        commands: commands.map((c) => ({ path: c.path })),
        page_errors: errors,
      },
      null,
      2,
    ),
  );
  console.log(JSON.stringify({ checks, scope: "Local renderer fixture only" }));
} finally {
  await browser.close();
  for (const stream of streams) stream.end();
  await new Promise<void>((r) => server.close(() => r()));
}
