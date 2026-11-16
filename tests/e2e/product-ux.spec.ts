/** Focused product UX fixture. No provider, source, auth token or model call. */
import { chromium } from "../../apps/console/node_modules/playwright/index.mjs";
import AxeBuilder from "../../apps/console/node_modules/@axe-core/playwright/dist/index.mjs";
import assert from "node:assert/strict";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { readFile, mkdir, writeFile } from "node:fs/promises";
// Test entrypoints also run through npm --prefix from the console directory.
process.chdir(fileURLToPath(new URL("../..", import.meta.url)));

const web = path.resolve(process.env.HARNESS_UX_WEB ?? "apps/console/dist/web");
const out = path.resolve(
  process.env.HARNESS_UX_OUTPUT ?? "apps/console/dist/qualification/product-ux",
);
await mkdir(out, { recursive: true });
const csp = /response\.headers\['Content-Security-Policy'\]="([^"]+)"/.exec(
  await readFile("src/harness/product/app.py", "utf8"),
)![1];
const selection = {
  provider_instance_id: "native",
  model_id: "astra",
  model_options: { reasoning_effort: "max" },
  catalog_revision: "ux",
};
// Real session responses include receipts. Requests must never echo those fields.
const responseSelection = (value: typeof selection) => ({
  ...value,
  driver_kind: "codex",
  qualification_sha256: "fixture-proof",
  requested: { ...value },
  effective: { ...value, status: "submitted_not_confirmed" },
});
const longTitle =
  "Comprendre les fournisseurs, leurs contrats et leurs organisations ".repeat(
    8,
  );
const base = (id: string, title: string) => ({
  id,
  title,
  binding_id: "binding-" + id,
  workspace_id: "business",
  provider: "codex",
  account_id: "personal",
  selection: responseSelection(selection),
  title_revision: 0,
  status: "active",
  created_at: Date.now() / 1000,
});
let sessions: any[] = [
  base("one", longTitle),
  base("two", "Autre conversation"),
];
const model = (id: string, label: string) => ({
  id,
  label,
  qualified: true,
  options: [
    {
      id: "reasoning_effort",
      label: "Raisonnement",
      type: "select",
      role: "reasoning",
      default: "high",
      options: ["low", "medium", "high", "xhigh", "max"].map((value) => ({
        value,
        label: value,
      })),
    },
  ],
});
const catalog = {
  presentation_version: 2,
  catalog_revision: "ux",
  defaults: selection,
  instances: [
    {
      id: "native",
      driver_kind: "codex",
      label: "Codex abonnement",
      connection_mode: "native_subscription",
      billing_mode: "subscription",
      status: "ready",
      models: [model("astra", "GPT Astra"), model("sol", "GPT Sol")],
    },
  ],
};
const events: any[] = [];
const streams = new Set<http.ServerResponse>();
const streamReads: { sid?: string; after: number }[] = [];
const artifacts: Record<string, unknown[]> = {};
const input = { id: "a".repeat(32), name: "Référentiel.md", format: "md" };
const inputDocument = { ...input, session_id: "one", sha256: "f".repeat(64), bytes: 28, version: 1, direction: "input", upload_status: "ready", extraction_status: "ready", error_code: null, created_at: Date.now() / 1000, url: `/api/v1/documents/${input.id}/content`, extraction_url: `/api/v1/documents/${input.id}/extraction` };
const uploadedDocuments: Record<string, any[]> = { one: [inputDocument], two: [] };
let uploadPosts = 0;
const uploadedBodies = new Map<string, Buffer>();
const sentDocumentIds: string[][] = [];
const generatedMarkdown = { id: "b".repeat(32), name: "Synthèse.md" };
const generatedPdf = { id: "c".repeat(32), name: "synthese_flux_acheteurs.pdf" };
const generatedWorkbooks = [1, 2, 3, 4].map((version) => ({
  id: String(version).repeat(32),
  name: "dashboard_contrats_fournisseurs.xlsx",
  path: "output/dashboard_contrats_fournisseurs.xlsx",
  path_version: version,
  task_id: "task-1",
  bytes: 300000 + version * 1000,
  media_type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}));
const workbookBody = (version: number) => Buffer.from(`Workbook download fixture, revision ${version}.`);
const artifactPath = (id: string) => `/api/v1/artifacts/${id}/content`;
const markdownBody = "# Synthèse\nTexte qualifié.\n";
const pdfBody = Buffer.from("%PDF-1.7\nConversation download fixture.\n");
let currentSession = "one",
  messagePosts = 0,
  deletes = 0,
  readmits = 0,
  titlePosts = 0;
let identityReads = 0;
let renewalPosts = 0;
let expiresAt = Date.now() / 1000 + 3600;
let signedIn = true;
let rejectNextRevision = false;
const emit = (type: string, payload: any = {}, sid = currentSession) => {
  const e = {
    sequence: events.length + 1,
    session_id: sid,
    task_id: "task-" + messagePosts,
    type,
    payload,
    created_at: Date.now() / 1000,
  };
  events.push(e);
  for (const res of streams)
    if ((res as any).sid === sid && !res.writableEnded)
      res.write(`data: ${JSON.stringify(e)}\n\n`);
};
const context = {
  status: "reported",
  scope: "conversation",
  used_tokens: 12000,
  max_tokens: 272000,
  compact_at_tokens: null,
  source: "native.fixture",
  model_id: "astra",
  provider_instance_id: "native",
  observed_at: Date.now() / 1000,
};
emit("context.usage", context, "one");
emit(
  "task.failed",
  { code: "old_failure", message: "Échec d’un échange antérieur." },
  "one",
);
const server = http.createServer(async (req, res) => {
  try {
    const url = new URL(req.url!, "http://localhost");
    const json = (v: unknown, status = 200) => {
      res.writeHead(status, { "Content-Type": "application/json" });
      res.end(JSON.stringify(v));
    };
    if (url.pathname === "/api/v1/status")
      return json({
        schema_version: 1,
        presentation_version: 2,
        version: "0.5.0",
        status: "ready",
        deployment_mode: "private_local_demo",
        authentication: {
          mode: "private_local_demo",
          configured: true,
          login_url: "/auth/login",
        },
        providers: [{ id: "codex", status: "ready" }],
      });
    if (url.pathname === "/api/v1/demo/identities") return json({ items: [] });
    if (url.pathname === "/auth/demo/login" && req.method === "POST") {
      signedIn = true;
      return json({ status: "connected" });
    }
    if (url.pathname === "/auth/demo/renew" && req.method === "POST") {
      renewalPosts++;
      expiresAt = Date.now() / 1000 + 3600;
      return json({ user_id: "fixture", expires_at: expiresAt });
    }
    if (url.pathname === "/api/v1/me") {
      identityReads++;
      if (!signedIn) return json({ detail: { code: "identity_expired" } }, 401);
      return json({
        user_id: "fixture",
        expires_at: expiresAt,
        display_name: "Camille",
        workspaces: [{ id: "business", label: "Espace métier" }],
        accounts: [
          {
            account_id: "personal",
            provider: "codex",
            status: "connected",
            label: "Compte de test",
          },
        ],
      });
    }
    if (url.pathname === "/api/v1/model-catalog") return json(catalog);
    if (url.pathname === "/api/v1/usage")
      return json({
        presentation_version: 2,
        context,
        scope: {},
        usage: { status: "reported" },
        cost: { status: "unavailable" },
        quota: { status: "unavailable", windows: [] },
        limits: [],
      });
    if (url.pathname === "/api/v1/sessions" && req.method === "GET")
      return json({ sessions });
    const sid = /\/sessions\/([^/]+)/.exec(url.pathname)?.[1];
    if (url.pathname === "/api/v1/document-formats") return json({ formats: ["md","pdf","csv","xlsx"].map(format => ({format,max_bytes:64 * 1024 * 1024,notes:[]})) });
    if (url.pathname.endsWith("/documents") && sid && req.method === "GET") return json({ documents: uploadedDocuments[sid] ?? [], outputs: [], next_offset: null });
    if (url.pathname.endsWith("/documents") && sid && req.method === "POST") {
      uploadPosts++;
      const chunks: Buffer[] = []; for await (const chunk of req) chunks.push(chunk);
      const data=Buffer.concat(chunks); const name=url.searchParams.get("filename")!;
      const same=(uploadedDocuments[sid] ?? []).find(document => uploadedBodies.get(document.id)?.equals(data));
      if (same) return json({detail:{code:"document_already_uploaded",message:"Ce document est déjà présent dans la conversation.",details:{document:same}}},409);
      const id=String(uploadPosts).padStart(32,"d");
      const document={...inputDocument,id,name,session_id:sid,format:name.split('.').at(-1),bytes:data.length,url:`/api/v1/documents/${id}/content`,extraction_url:`/api/v1/documents/${id}/extraction`};
      uploadedBodies.set(id,data); (uploadedDocuments[sid] ??= []).push(document);
      await new Promise(resolve => setTimeout(resolve,250));
      return json({document},201);
    }
    const downloadDocument=/^\/api\/v1\/documents\/([a-f0-9]{32})\/content$/.exec(url.pathname);
    if (downloadDocument) { res.writeHead(200,{"Content-Type":"text/markdown","Content-Disposition":"attachment"});res.end(uploadedBodies.get(downloadDocument[1]!) ?? "# Référentiel\nDonnées connues."); return; }

    if (url.pathname === artifactPath(generatedMarkdown.id)) {
      if (!signedIn) return json({ detail: { code: "identity_expired" } }, 401);
      res.writeHead(200, {
        "Content-Type": "text/markdown; charset=utf-8",
        "Content-Disposition": "attachment; filename*=UTF-8''Synth%C3%A8se.md",
      });
      res.end(markdownBody);
      return;
    }
    if (url.pathname === artifactPath(generatedPdf.id)) {
      if (!signedIn) return json({ detail: { code: "identity_expired" } }, 401);
      res.writeHead(200, {
        "Content-Type": "application/pdf",
        "Content-Disposition": `attachment; filename="${generatedPdf.name}"`,
      });
      res.end(pdfBody);
      return;
    }
    const workbook = generatedWorkbooks.find((item) => url.pathname === artifactPath(item.id));
    if (workbook) {
      if (!signedIn) return json({ detail: { code: "identity_expired" } }, 401);
      res.writeHead(200, {
        "Content-Type": workbook.media_type,
        "Content-Disposition": `attachment; filename="${workbook.name}"`,
      });
      res.end(workbookBody(workbook.path_version));
      return;
    }
    if (url.pathname.endsWith("/artifacts"))
      return json({ artifacts: artifacts[sid!] ?? [] });
    if (url.pathname.endsWith("/history")) {
      const own = events.filter((e) => e.session_id === sid);
      const messages = new Map<string, any>();
      const candidates = new Map<string, any>();
      const activities = new Map<string, any>();
      const other = [];
      // Independent fixture of the server's canonical logical-history contract.
      for (const e of own) {
        const p = e.payload;
        if (e.type.startsWith("assistant.candidate.")) {
          const old = candidates.get(e.task_id);
          if (e.type === "assistant.candidate.discarded") candidates.delete(e.task_id);
          else candidates.set(e.task_id, {
            kind:"event",id:`candidate-${e.task_id}`,task_id:e.task_id,
            type:"assistant.candidate.message",first_sequence:old?.first_sequence ?? e.sequence,last_sequence:e.sequence,
            payload:{...p,text:e.type === "assistant.candidate.delta" ?
              (old?.payload.message_id === p.message_id ? old.payload.text : "") + p.text : p.text},
          });
        } else if (e.type === "user.message" || e.type.startsWith("assistant.")) {
          const old = messages.get(p.message_id);
          if (e.type === "assistant.final") candidates.delete(e.task_id);
          messages.set(p.message_id, {
            kind: "message",
            id: p.message_id,
            task_id: e.task_id,
            role: e.type === "user.message" ? "user" : "assistant",
            channel: p.channel ?? "user",
            sources: [],
            documents: p.documents,
            answer_id: p.answer_id,
            text:
              e.type === "assistant.delta"
                ? (old?.text ?? "") + p.text
                : p.text,
            complete: e.type !== "assistant.delta",
            first_sequence: old?.first_sequence ?? e.sequence,
            last_sequence: e.sequence,
          });
        } else if (e.type.startsWith("tool.")) {
          const old = activities.get(p.activity_id);
          activities.set(p.activity_id, {
            ...old,
            ...p,
            kind: "activity",
            id: p.activity_id,
            task_id: e.task_id,
            group_id: old?.group_id ?? p.group_id ?? e.task_id,
            status: e.type === "tool.started" ? "running" : "completed",
            first_sequence: old?.first_sequence ?? e.sequence,
            last_sequence: e.sequence,
          });
        } else
          other.push({
            kind: "event",
            id: `event-${e.sequence}`,
            type: e.type,
            payload: p,
            task_id: e.task_id,
            first_sequence: e.sequence,
            last_sequence: e.sequence,
          });
      }
      return json({
        presentation_version: 2,
        snapshot_sequence: own.at(-1)?.sequence ?? 0,
        items: [...messages.values(), ...candidates.values(), ...activities.values(), ...other].sort(
          (a, b) => a.first_sequence - b.first_sequence,
        ),
        has_more: false,
        next_cursor: null,
      });
    }
    if (url.pathname.endsWith("/events"))
      return json({
        events: events.filter(
          (e) =>
            e.session_id === sid &&
            e.sequence > Number(url.searchParams.get("after") ?? 0),
        ),
      });
    if (url.pathname.endsWith("/stream")) {
      if (!signedIn)
        return json({ detail: { code: "authentication_required" } }, 401);
      streamReads.push({
        sid,
        after: Number(url.searchParams.get("after") ?? 0),
      });
      res.writeHead(200, { "Content-Type": "text/event-stream" });
      (res as any).sid = sid;
      streams.add(res);
      res.write(": ready\n\n");
      for (const e of events.filter(
        (e) =>
          e.session_id === sid &&
          e.sequence > Number(url.searchParams.get("after") ?? 0),
      ))
        res.write(`data: ${JSON.stringify(e)}\n\n`);
      res.on("close", () => streams.delete(res));
      return;
    }
    if (req.method === "DELETE") {
      deletes++;
      sessions = sessions.filter((s) => s.id !== sid);
      return json({ id: sid, status: "deleted", replayed: false });
    }
    if (req.method === "POST") {
      let raw = "";
      for await (const chunk of req) raw += chunk;
      const body = JSON.parse(raw || "{}");
      const session = sessions.find((s) => s.id === sid);
      if (url.pathname.endsWith("/readmit")) {
        const permitted = [
          "provider_instance_id",
          "model_id",
          "model_options",
          "catalog_revision",
          "account_id",
        ];
        if (Object.keys(body).some((key) => !permitted.includes(key)))
          return json({ detail: [{ type: "extra_forbidden" }] }, 422);
        if (rejectNextRevision) {
          rejectNextRevision = false;
          return json(
            {
              detail: {
                code: "fixture_rejected",
                message: "Ce réglage est momentanément indisponible.",
              },
            },
            503,
          );
        }
        readmits++;
        const { account_id, ...requested } = body;
        Object.assign(session, {
          binding_id: "revision-" + readmits,
          selection: responseSelection(requested),
        });
        return json(session);
      }
      if (url.pathname.endsWith("/title")) {
        titlePosts++;
        Object.assign(session, {
          title: body.title,
          title_revision: session.title_revision + 1,
          title_source: "manual",
        });
        return json(session);
      }
      if (url.pathname.endsWith("/messages")) {
        currentSession = sid!;
        messagePosts++;
        sentDocumentIds.push(body.document_ids ?? []);
        emit("user.message", {
          message_id: "user-" + messagePosts,
          text: body.text,
          documents: messagePosts === 1 ? [input] : [],
        });
        emit("task.running");
        setTimeout(() => json({ task_id: "task-" + messagePosts }, 202), 100);
        return;
      }
      if (url.pathname.endsWith("/cancel")) {
        emit("task.interrupted");
        setTimeout(() => json({ status: "requested" }), 400);
        return;
      }
      if (url.pathname === "/api/v1/decisions/csv-consent") {
        assert.deepEqual(body, {
          decision: "accept",
          fingerprint: "csv-fixture",
        });
        emit("consent.resolved", { id: "csv-consent", status: "accept" });
        emit("task.running");
        return json({ id: "csv-consent", status: "accept" });
      }
      if (url.pathname === "/api/v1/sessions") {
        const s = base("new-" + sessions.length, "Nouvelle conversation");
        s.selection = responseSelection(body);
        sessions.unshift(s);
        return json(s);
      }
    }
    let relative = url.pathname.startsWith("/console/")
      ? url.pathname.slice("/console/".length)
      : "index.html";
    const file = path.resolve(web, relative || "index.html");
    if (!file.startsWith(web + path.sep)) return json({}, 404);
    const bytes = await readFile(file);
    const type: Record<string, string> = {
      ".html": "text/html",
      ".js": "text/javascript",
      ".css": "text/css",
      ".woff2": "font/woff2",
      ".svg": "image/svg+xml",
      ".png": "image/png",
    };
    res.writeHead(200, {
      "Content-Type": type[path.extname(file)] ?? "application/octet-stream",
      "Content-Security-Policy": csp,
    });
    res.end(bytes);
  } catch (e) {
    res.writeHead(500);
    res.end("fixture_error");
  }
});
await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
const address = server.address();
assert(address && typeof address !== "string");
const browser = await chromium.launch({ headless: true });
const contextPage = await browser.newContext({
  viewport: { width: 1280, height: 860 },
});
const page = await contextPage.newPage();
const errors: string[] = [];
page.on("pageerror", (e) => errors.push(e.message));
const checks: string[] = [];
try {
  await page.goto(`http://127.0.0.1:${address.port}/console/`);
  await page
    .locator("button.session")
    .filter({ hasText: "Comprendre les fournisseurs" })
    .first()
    .click();
  await page.getByTestId("composer-editor").waitFor();
  assert.equal(await page.title(), "Data Explorer · mc2i");
  await page.locator(".brand").getByText("Data Explorer", { exact: true }).waitFor();
  checks.push("data_explorer_brand_and_browser_title");
  await page
    .locator(".brand-logo")
    .first()
    .evaluate((image: HTMLImageElement) => image.decode());
  await page.getByText("Écrivez un message…", { exact: true }).waitFor();
  assert(
    (await page.locator(".topbar").boundingBox())!.height <= 70,
    "Header must remain compact",
  );
  assert((await page.locator("h1").getAttribute("title")) === longTitle);
  checks.push("long_title_header_bounded");
  expiresAt = Date.now() / 1000 + 2;
  const renewed = page.waitForResponse((response) =>
    response.url().endsWith("/auth/demo/renew"),
  );
  await page
    .getByRole("button", { name: "Actualiser les disponibilités" })
    .click();
  assert.equal((await renewed).status(), 200);
  assert.equal(renewalPosts, 1);
  assert.equal(messagePosts, 0);
  checks.push(
    "demo_renews_product_identity_before_expiry_without_model_request",
  );
  await page.getByRole("button", { name: /Tokens :/ }).click();
  await page.getByText("12 000 tokens", { exact: true }).waitFor();
  await page.getByText("Compactage à", { exact: true }).waitFor();
  await page.keyboard.press("Escape");
  checks.push("measured_context_unknown_compaction");
  emit(
    "context.preflight",
    {
      source: "api.preflight",
      status: "estimated",
      estimated_input_tokens: 16000,
      estimate_method: "utf8-conservative-estimate:no-qualified-tokenizer",
      estimate_exact: false,
      max_tokens: 272000,
      input_limit: 230000,
      removed_units: 2,
      total_units: 5,
      model_id: "astra",
      provider_instance_id: "native",
    },
    "one",
  );
  await page.getByRole("button", { name: /Tokens : 12/ }).waitFor();
  await page.getByRole("button", { name: /Tokens :/ }).click();
  await page
    .getByText("Entrée préparée (estimation)", { exact: true })
    .waitFor();
  await page.getByText("16 000 tokens", { exact: true }).waitFor();
  await page.getByText("12 000 tokens", { exact: true }).waitFor();
  await page.getByText("230 000 tokens", { exact: true }).waitFor();
  await page
    .locator('[data-slot="popover-positioner"]')
    .evaluate(async (element) => {
      await Promise.all(
        element
          .getAnimations({ subtree: true })
          .map((animation) => animation.finished.catch(() => undefined)),
      );
    });
  await page.screenshot({
    path: path.join(out, "context-preflight.png"),
    fullPage: true,
  });
  await page.keyboard.press("Escape");
  checks.push("request_estimate_separate_from_provider_context");
  await page.getByRole("button", { name: /GPT Astra/ }).click();
  await page.getByRole("menuitem", { name: "GPT Sol", exact: true }).click();
  await page.getByRole("button", { name: /GPT Sol/ }).waitFor();
  assert.equal(sessions[0].selection.model_options.reasoning_effort, "max");
  checks.push("model_switch_keeps_compatible_effort");
  rejectNextRevision = true;
  await page
    .getByRole("button", { name: "Réglages : max", exact: true })
    .click();
  await page
    .getByRole("menuitemradio", { name: "medium", exact: true })
    .click();
  await page
    .getByText("Ce réglage est momentanément indisponible.", { exact: true })
    .waitFor();
  await page.keyboard.press("Escape");
  assert.equal(sessions[0].selection.model_options.reasoning_effort, "max");
  await page
    .getByRole("button", { name: "Réglages : max", exact: true })
    .waitFor();
  for (const effort of ["low", "medium", "high", "xhigh", "max"]) {
    await page.getByRole("button", { name: /Réglages :/ }).click();
    await page
      .getByRole("menuitemradio", { name: effort, exact: true })
      .click();
    await page
      .getByRole("button", { name: `Réglages : ${effort}`, exact: true })
      .waitFor();
    await page.keyboard.press("Escape");
    assert.equal(sessions[0].selection.model_options.reasoning_effort, effort);
    assert.equal(sessions[0].selection.model_id, "sol");
    assert.equal(
      await page
        .getByText("Ce réglage est momentanément indisponible.", {
          exact: true,
        })
        .count(),
      0,
    );
  }
  assert.equal(readmits, 6);
  checks.push(
    "all_efforts_apply_in_same_conversation_and_failed_choice_is_not_optimistic",
  );
  const editor = page.getByTestId("composer-editor");
  await page.getByRole("button",{name:/^Documents \(1\)$/}).click();
  await page.getByRole("heading",{name:"Documents",exact:true}).waitFor();
  await page.screenshot({path:path.join(out,"documents-tab.png"),fullPage:true});
  const documentAccessibility=await new AxeBuilder({page}).include('.conversation-documents-page').analyze();
  assert.deepEqual(documentAccessibility.violations,[]);
  await page.getByRole("button",{name:input.name,exact:true}).waitFor();
  await page.getByRole("button",{name:"Référencer",exact:true}).click();
  assert.match(await editor.innerText(),/@\{Référentiel.md\}/);
  await editor.fill("Question de recette @{Réf");
  await page.getByRole("listbox",{name:"Documents à référencer"}).getByRole("option").first().click();
  assert.match(await editor.innerText(),/@\{Référentiel.md\}/);
  await editor.fill("Question de recette @{Réf");
  await editor.press("Enter");
  assert.match(await editor.innerText(),/@\{Référentiel.md\}/);
  assert.equal(messagePosts,0);
  await page.screenshot({path:path.join(out,"document-reference-composer.png"),fullPage:true});
  const transfer=await page.evaluateHandle(() => {const value=new DataTransfer(); value.items.add(new File(["id,total\n1,42\n"],"Dépôt.csv",{type:"text/csv"})); return value;});
  await page.locator('[data-chat-composer-form]').dispatchEvent('drop',{dataTransfer:transfer});
  await page.waitForFunction(() => (document.querySelector('[aria-label="Envoyer la question"]') as HTMLButtonElement)?.disabled);
  await editor.fill("Question de recette @{Référentiel.md} et comparaison du dépôt");
  assert.match(await editor.innerText(),/comparaison du dépôt/);
  await page.getByRole('button',{name:'Retirer Dépôt.csv du prochain message'}).waitFor();
  assert.match(await editor.innerText(),/Question de recette/);
  await page.locator('[data-chat-composer-form]').dispatchEvent('drop',{dataTransfer:transfer});
  await page.getByText('Ce document est déjà présent dans la conversation.',{exact:true}).waitFor();
  assert.equal(uploadedDocuments.one.length,2);
  await page.getByRole('button',{name:'Fermer l’information documentaire'}).click();
  checks.push('conversation_document_tab_mentions_drop_and_duplicate_share_stable_ids');
  await editor.fill("Question de recette @{Référentiel.md}");
  await editor.press("Enter");
  await page.waitForFunction(() =>
    document.querySelector('[aria-label="Interrompre l’analyse"]'),
  );
  assert.deepEqual(new Set(sentDocumentIds[0]),new Set(uploadedDocuments.one.map(document => document.id)));
  const attachment = page
    .locator('[data-message-id="user-1"]')
    .getByRole("link", { name: input.name, exact: true });
  await attachment.waitFor();
  assert.equal(
    await attachment.getAttribute("href"),
    `/api/v1/documents/${input.id}/content`,
  );
  assert.equal(
    await page.getByText("Échec d’un échange antérieur.").count(),
    0,
  );
  assert.equal(
    await page.getByText(/Difficultés des échanges précédents/).count(),
    0,
  );
  await editor.fill("Brouillon suivant");
  await new Promise((r) => setTimeout(r, 200));
  assert.equal(await editor.innerText(), "Brouillon suivant");
  await page
    .getByRole("button", { name: "Actions de la conversation" })
    .click();
  assert.equal(
    await page
      .getByRole("menuitem", { name: "Supprimer", exact: true })
      .getAttribute("aria-disabled"),
    "true",
  );
  await page.keyboard.press("Escape");
  const bannerId = "visible-welcome";
  emit("assistant.delta", {
    message_id: bannerId,
    channel: "commentary",
    text: "🔧 Harness — Bonjour !",
  });
  await page.getByText("🔧 Harness — Bonjour !", { exact: true }).waitFor();
  emit("assistant.message", {
    message_id: bannerId,
    channel: "commentary",
    text: "🔧 Harness — Bonjour !",
  });
  const tool = (id: string) =>
    emit("tool.started", {
      activity_id: id,
      group_id: "same-native-group",
      name: "lineage",
      label: "Consulter le lignage",
    });
  tool("before-1");
  tool("before-2");
  const groups = page.locator("[data-activity-group]");
  await page.getByText("2 consultations", { exact: true }).waitFor();
  assert.equal(await groups.count(), 1);
  for (let attempt = 0; attempt < 3; attempt++) {
    emit("assistant.candidate.delta", {message_id:`internal-${attempt}`,channel:"final",text:`Brouillon privé ${attempt}`});
    emit("assistant.candidate.message", {message_id:`internal-${attempt}`,channel:"final",text:`Brouillon privé ${attempt}`});
    emit("assistant.candidate.discarded", {message_id:`internal-${attempt}`,reason:"review_continuation"});
  }
  emit("assistant.delta", {
    message_id: "progress",
    channel: "commentary",
    text: "Bronze vers Silver vérifié. ",
  });
  await page
    .getByText("Bronze vers Silver vérifié.", { exact: true })
    .waitFor();
  assert.equal(await page.getByText(/Brouillon privé/).count(), 0);
  assert.equal(await page.getByText("Brouillon", {exact:true}).count(), 0);
  checks.push("unreviewed_provider_rewrites_never_flash_in_conversation");
  const interruptedCursor = events.at(-1).sequence;
  const readsBeforeExpiry = identityReads;
  for (const stream of streams)
    if ((stream as any).sid === "one") {
      stream.end(
        'event: authentication.expired\ndata: {"code":"identity_expired"}\n\n',
      );
    }
  tool("after-1");
  tool("after-2");
  tool("after-3");
  await page.getByText("3 consultations", { exact: true }).waitFor();
  assert.ok(identityReads > readsBeforeExpiry);
  assert.ok(
    streamReads.some(
      (read) => read.sid === "one" && read.after === interruptedCursor,
    ),
  );
  assert.equal(messagePosts, 1);
  checks.push(
    "stream_expiry_race_resumes_from_persisted_cursor_without_resubmission",
  );
  emit("assistant.message", {
    message_id: "progress",
    channel: "commentary",
    text: "Bronze vers Silver vérifié. Je poursuis vers Gold.",
  });
  for (const id of ["before-1", "before-2", "after-1", "after-2", "after-3"])
    emit("tool.completed", {
      activity_id: id,
      name: "lineage",
      status: "completed",
      details: { available: true },
    });
  emit("workflow.review", {
    stage: "review",
    status: "running",
    pending_count: 1,
    label: "Vérification des conclusions",
    counts_as_operation: false,
  });
  await page
    .getByRole("status")
    .filter({ hasText: "Vérification des conclusions" })
    .waitFor();
  assert.equal(await groups.count(), 2);
  assert.match(await groups.nth(0).innerText(), /^2 consultations/);
  assert.match(await groups.nth(1).innerText(), /^3 consultations/);
  emit("workflow.review", {
    stage: "finalize",
    status: "completed",
    pending_count: 0,
    label: "Vérifications terminées",
    counts_as_operation: false,
  });
  checks.push("workflow_review_stays_outside_consultation_counts");
  emit("assistant.candidate.delta", {
    message_id: "answer",
    channel: "final",
    publication_ready:true,
    answer_id:"answer:task-1",
    text: "Une réponse lisible",
  });
  await page.getByText("Une réponse lisible", { exact: true }).waitFor();
  await page.getByText("Rédaction en cours", {exact:true}).waitFor();
  const answerElement = await page.locator('[data-answer-id="answer:task-1"]').elementHandle();
  assert.ok(answerElement);
  assert.equal(await groups.count(), 2);
  assert.match(await groups.nth(0).innerText(), /^2 consultations/);
  assert.match(await groups.nth(1).innerText(), /^3 consultations/);
  const visualOrder = () =>
    page.evaluate(() =>
      [
        ...document.querySelectorAll("[data-message-id],[data-activity-group]"),
      ].map((node) =>
        node.hasAttribute("data-activity-group")
          ? `tools:${node.textContent?.match(/\d+ consultations?/)?.[0]}`
          : `message:${node.getAttribute("data-message-id")}`,
      ),
    );
  const expectedOrder = [
    "message:user-1",
    `message:${bannerId}`,
    "tools:2 consultations",
    "message:progress",
    "tools:3 consultations",
    "message:answer",
  ];
  assert.deepEqual(await visualOrder(), expectedOrder);
  emit("consent.requested", {
    id: "csv-consent",
    fingerprint: "csv-fixture",
    status: "pending",
    expires_at: Date.now() / 1000 + 60,
    content: { message: "Exporter les mesures en CSV" },
  });
  const consent = page.getByLabel("Confirmation de l’action", { exact: true });
  await consent.waitFor();
  await consent
    .getByRole("button", { name: "Confirmer cette action", exact: true })
    .click();
  await consent.waitFor({ state: "hidden" });
  checks.push(
    "required_consents_still_work_and_resolved_cards_leave_the_conversation",
  );
  artifacts.one = [
    ...generatedWorkbooks.map((item) => ({ ...item, url: artifactPath(item.id) })),
    {
      ...generatedMarkdown,
      path: "output/Synthèse.md",
      path_version: 1,
      task_id: "task-1",
      bytes: 120,
      url: artifactPath(generatedMarkdown.id),
      media_type: "text/markdown",
    },
    {
      ...generatedPdf,
      path: "output/synthese_flux_acheteurs.pdf",
      path_version: 1,
      task_id: "task-1",
      bytes: 512,
      url: artifactPath(generatedPdf.id),
      media_type: "application/pdf",
      source_artifact_id: generatedMarkdown.id,
    },
  ];
  await page.evaluate(`
    window.externalDocumentOpens = [];
    window.harnessDesktop = {
      login: async function () {},
      version: async function () { return "fixture"; },
      openExternal: async function (url) { window.externalDocumentOpens.push(url); }
    };
  `);
  emit("artifact.ready", { id: generatedPdf.id });
  emit("assistant.final", {
    message_id: "answer",
    channel: "final",
    answer_id:"answer:task-1",
    text: "Une réponse lisible.\n\nLe PDF est créé : [Télécharger la synthèse des flux acheteurs](output/synthese_flux_acheteurs.pdf).",
    complete: true,
  });
  emit("task.completed");
  await page.getByText("Une réponse lisible.", { exact: true }).waitFor();
  assert.equal(await page.getByText("Rédaction en cours", {exact:true}).count(), 0);
  assert.equal(await answerElement.evaluate(node => node === document.querySelector('[data-answer-id="answer:task-1"]')), true);
  checks.push("one_server_admitted_answer_streams_without_remounting_on_publication");
  const answer = page.locator('[data-message-id="answer"]');
  const pdf = answer.getByRole("link", {
    name: generatedPdf.name,
    exact: true,
  });
  const markdown = answer.getByRole("link", {
    name: `Télécharger le Markdown source de ${generatedPdf.name}`,
  });
  await pdf.waitFor();
  const inlinePdf = answer.getByRole("link", { name: "Télécharger la synthèse des flux acheteurs", exact: true });
  await inlinePdf.waitFor();
  assert.equal(await inlinePdf.getAttribute("href"), artifactPath(generatedPdf.id));
  assert.equal(await inlinePdf.getAttribute("target"), null);
  const inlineDownloadPromise = page.waitForEvent("download");
  await inlinePdf.click();
  const inlineDownload = await inlineDownloadPromise;
  assert.equal(inlineDownload.suggestedFilename(), generatedPdf.name);
  assert.deepEqual(await readFile(await inlineDownload.path()), pdfBody);
  assert.deepEqual(await page.evaluate(() => (window as typeof window & { externalDocumentOpens?: string[] }).externalDocumentOpens), []);
  await page.evaluate(() => { delete window.harnessDesktop; });
  checks.push("inline_report_path_downloads_authenticated_pdf_without_external_browser");
  assert.equal(await pdf.getAttribute("href"), artifactPath(generatedPdf.id));
  assert.equal(
    await markdown.getAttribute("href"),
    artifactPath(generatedMarkdown.id),
  );
  assert.equal(await page.getByText(/Accord transmis/).count(), 0);
  assert.equal(await editor.innerText(), "Brouillon suivant");
  assert.equal(messagePosts, 1);
  checks.push("draft_preserved_and_running_delete_blocked");
  checks.push(
    "live_banner_intermediate_messages_and_separate_local_tool_counts",
  );
  await page.getByRole("button", { name: "Documents (4)", exact: true }).click();
  const documentPanel = page.getByRole("region", { name: "Documents de la conversation" });
  await documentPanel.getByRole("tab", { name: "Créés", exact: true }).click();
  assert.equal(await documentPanel.locator(".document-library-list > li").count(), 2);
  assert.equal(await documentPanel.locator(".documents-page-heading").innerText().then(text => text.includes("2 documents")), true);
  assert.equal(await documentPanel.getByRole("link", { name: generatedMarkdown.name, exact: true }).count(), 0);
  const sourceLink = documentPanel.getByRole("link", { name: `Télécharger le Markdown source de ${generatedPdf.name}`, exact: true });
  assert.equal(await sourceLink.getAttribute("href"), artifactPath(generatedMarkdown.id));
  const sourceDownloadPromise = page.waitForEvent("download");
  await sourceLink.click();
  assert.deepEqual(await readFile(await (await sourceDownloadPromise).path()), Buffer.from(markdownBody));
  for (const item of [generatedWorkbooks[3]!, generatedPdf]) {
    const name = documentPanel.getByRole("link", { name: item.name, exact: true });
    const row = documentPanel.locator(".document-library-list > li").filter({ has: page.getByRole("link", { name: item.name, exact: true }) });
    const action = row.getByRole("link", { name: `Télécharger ${item.name}`, exact: true });
    assert.equal(await name.getAttribute("href"), artifactPath(item.id));
    const positions = await row.evaluate((element) => {
      const name = element.querySelector(".document-library-name")!.getBoundingClientRect();
      const actions = element.querySelector(".document-library-actions")!.getBoundingClientRect();
      const row = element.getBoundingClientRect();
      return { nameRight: name.right, actionLeft: actions.left, actionRight: actions.right, rowRight: row.right };
    });
    assert.ok(positions.actionLeft > positions.nameRight, "download action must remain separated from the filename");
    assert.ok(positions.actionRight <= positions.rowRight + 1);
    const pending = page.waitForEvent("download");
    await action.click();
    const download = await pending;
    assert.equal(download.suggestedFilename(), item.name);
    assert.deepEqual(await readFile(await download.path()), item.id === generatedPdf.id ? pdfBody : workbookBody(4));
  }
  const workbookRow = documentPanel.locator(".document-library-list > li").filter({
    has: page.getByRole("link", { name: generatedWorkbooks[3]!.name, exact: true }),
  });
  const versionHistory = workbookRow.locator(".artifact-history").first();
  assert.equal(await versionHistory.getAttribute("open"), null);
  await versionHistory.locator("summary").click();
  for (const item of generatedWorkbooks.slice(0, 3)) {
    const previous = versionHistory.getByRole("link", {
      name: `Télécharger ${item.name} — version ${item.path_version}`, exact: true,
    });
    assert.equal(await previous.getAttribute("href"), artifactPath(item.id));
    const pending = page.waitForEvent("download");
    await previous.click();
    assert.deepEqual(await readFile(await (await pending).path()), workbookBody(item.path_version));
  }
  await versionHistory.locator("summary").click();
  const searchDocuments = documentPanel.getByRole("searchbox", { name: "Rechercher un document" });
  await searchDocuments.fill(generatedMarkdown.name);
  assert.equal(await documentPanel.locator(".document-library-list > li").count(), 1);
  assert.equal(await documentPanel.locator(".documents-page-heading").innerText().then(text => text.includes("1 document")), true);
  assert.equal(await documentPanel.getByRole("link", { name: generatedPdf.name, exact: true }).count(), 1);
  await searchDocuments.fill("");
  assert.equal(await documentPanel.locator(".document-library-list > li").count(), 2);
  await page.screenshot({ path: path.join(out, "documents-created-desktop.png"), fullPage: true });
  const createdAccessibility = await new AxeBuilder({ page }).include(".conversation-documents-page").analyze();
  assert.deepEqual(createdAccessibility.violations, []);
  await page.setViewportSize({ width: 390, height: 844 });
  const createdOverflow = await documentPanel.evaluate((element) => element.scrollWidth > element.clientWidth + 1);
  assert.equal(createdOverflow, false);
  await page.screenshot({ path: path.join(out, "documents-created-mobile.png"), fullPage: true });
  await page.setViewportSize({ width: 1280, height: 860 });
  await page.getByRole("button", { name: "Conversation", exact: true }).click();
  checks.push("six_publications_are_two_deliverables_with_current_workbook_and_exact_pdf_source");
  await page.reload();
  await page
    .locator("button.session")
    .filter({ hasText: "Comprendre les fournisseurs" })
    .first()
    .click();
  await page.getByText("Une réponse lisible.", { exact: true }).waitFor();
  await page
    .getByRole("button", { name: "Réglages : max", exact: true })
    .waitFor();
  assert.deepEqual(await visualOrder(), expectedOrder);
  await attachment.waitFor();
  await pdf.waitFor();
  await markdown.waitFor();
  assert.equal(await answer.locator(".conversation-artifacts > li").count(), 2);
  const downloadPromise = page.waitForEvent("download");
  await markdown.click();
  const downloaded = await downloadPromise;
  assert.equal(downloaded.suggestedFilename(), generatedMarkdown.name);
  assert.equal(await readFile(await downloaded.path(), "utf8"), markdownBody);
  checks.push("attachments_and_pdf_markdown_group_survive_history_reload");
  assert.equal(
    await page.getByText("🔧 Harness — Bonjour !", { exact: true }).count(),
    1,
  );
  assert.equal(
    await page
      .locator('[data-message-id="progress"]')
      .innerText()
      .then((t) => t.includes("Je poursuis vers Gold.")),
    true,
  );
  checks.push(
    "logical_history_reopen_preserves_order_counts_and_selected_effort",
  );
  await page.screenshot({
    path: path.join(out, "conversation.png"),
    fullPage: true,
  });
  await editor.fill("Brouillon conservé après reconnexion @{Réf");
  await page.getByRole("listbox",{name:"Documents à référencer"}).getByRole("option").first().click();
  await page.getByRole("button",{name:`Retirer ${input.name} du prochain message`}).waitFor();
  signedIn = false;
  for (const stream of streams)
    if ((stream as any).sid === "one" && !stream.writableEnded) stream.end();
  const signIn = page.getByRole("button", { name: "Ouvrir la démo locale" });
  await signIn.waitFor();
  assert.equal(await pdf.count(), 0);
  assert.equal(await editor.count(), 0);
  await signIn.click();
  await pdf.waitFor();
  await page.waitForFunction(
    () =>
      document.querySelector('[data-testid="composer-editor"]')?.textContent?.includes("Brouillon conservé après reconnexion @{Référentiel.md}"),
  );
  await page.getByRole("button",{name:`Retirer ${input.name} du prochain message`}).waitFor();
  assert.equal(messagePosts, 1);
  checks.push(
    "explicit_same_identity_reauth_restores_draft_and_document_identity_after_masking_history",
  );
  await page
    .getByRole("button", { name: "Actions de la conversation" })
    .click();
  await page.getByRole("menuitem", { name: /Renommer/ }).click();
  await page
    .getByRole("dialog", { name: "Renommer la conversation" })
    .getByRole("textbox")
    .fill("Nouveau titre");
  await page.keyboard.press("Escape");
  assert.equal(titlePosts, 0);
  checks.push("rename_cancel_has_no_effect");
  await page
    .getByRole("button", { name: "Actions de la conversation" })
    .click();
  await page.getByRole("menuitem", { name: "Supprimer", exact: true }).click();
  await page
    .getByRole("dialog", { name: "Supprimer la conversation" })
    .getByRole("button", { name: "Annuler", exact: true })
    .click();
  assert.equal(deletes, 0);
  await page
    .getByRole("button", { name: "Actions de la conversation" })
    .click();
  await page.getByRole("menuitem", { name: "Supprimer", exact: true }).click();
  await page
    .getByRole("dialog", { name: "Supprimer la conversation" })
    .getByRole("button", { name: "Supprimer la conversation", exact: true })
    .click();
  await page.getByRole("heading", { name: /Data Explorer/ }).waitFor();
  assert.equal(deletes, 1);
  assert.equal(sessions.length, 1);
  checks.push("delete_confirmation_and_only_selected_removed");
  await page
    .getByRole("button", { name: /Autre conversation/ })
    .first()
    .click();
  const search = page.getByRole("textbox", {
    name: "Rechercher une conversation",
  });
  await search.fill("Autre");
  await page
    .getByRole("button", { name: "Nouvelle conversation", exact: true })
    .click();
  const createDialog = page.getByRole("dialog", {
    name: "Nouvelle conversation",
    exact: true,
  });
  await createDialog.waitFor();
  await page.keyboard.press("Control+k");
  assert.equal(
    await page.getByRole("dialog").count(),
    1,
    "No stacked command palette",
  );
  await createDialog
    .getByRole("button", { name: "Ouvrir la conversation", exact: true })
    .click();
  await page
    .getByRole("heading", { name: "Nouvelle conversation", exact: true })
    .waitFor();
  assert.equal(await search.inputValue(), "");
  assert.equal(sessions.length, 2);
  checks.push("new_conversation_resets_search_and_modal_shortcuts_are_scoped");
  await page.getByTestId("composer-editor").fill("Deuxième question");
  await page.getByTestId("composer-editor").press("Enter");
  await page
    .getByRole("button", { name: "Interrompre l’analyse", exact: true })
    .waitFor();
  await page
    .getByRole("button", { name: "Interrompre l’analyse", exact: true })
    .click();
  await page
    .locator("button.session")
    .filter({ hasText: "Autre conversation" })
    .click();
  await new Promise((resolve) => setTimeout(resolve, 600));
  assert.equal(
    await page.getByText(/L’arrêt a été demandé/).count(),
    0,
    "Late cancellation receipt belongs to its original conversation",
  );
  checks.push("late_action_feedback_does_not_leak_into_another_conversation");
  await page.setViewportSize({ width: 390, height: 844 });
  await page
    .getByRole("button", { name: "Afficher les conversations" })
    .click();
  await page
    .getByRole("dialog", { name: "Conversations", exact: true })
    .waitFor();
  await page.keyboard.press("Escape");
  assert(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  );
  checks.push("mobile_navigation_and_no_overflow");
  await page.screenshot({ path: path.join(out, "mobile.png"), fullPage: true });
  await page.setViewportSize({ width: 1280, height: 860 });
  if (
    await page
      .getByRole("button", { name: "Afficher les conversations" })
      .isVisible()
  )
    await page
      .getByRole("button", { name: "Afficher les conversations" })
      .click();
  await page.screenshot({
    path: path.join(out, "desktop.png"),
    fullPage: true,
  });
  const axe = await new AxeBuilder({ page }).analyze();
  const serious = axe.violations.filter((v: any) =>
    ["serious", "critical"].includes(v.impact),
  );
  await writeFile(path.join(out, "axe.json"), JSON.stringify(axe, null, 2));
  assert.deepEqual(
    serious.map((v: any) => v.id),
    [],
  );
  assert.deepEqual(errors, []);
  checks.push("accessibility_and_runtime_errors");
  await writeFile(
    path.join(out, "result.json"),
    JSON.stringify(
      {
        status: "passed",
        scope:
          "Local deterministic UX fixture, actual built renderer and backend CSP; no source/account/model",
        checks,
        requests: { messagePosts, deletes, readmits, titlePosts },
      },
      null,
      2,
    ) + "\n",
  );
  console.log(JSON.stringify({ status: "passed", checks }));
} catch (e) {
  await page.screenshot({
    path: path.join(out, "failure.png"),
    fullPage: true,
  });
  throw e;
} finally {
  await browser.close();
  for (const res of streams) res.end();
  server.closeAllConnections();
  await new Promise<void>((r) => server.close(() => r()));
}
