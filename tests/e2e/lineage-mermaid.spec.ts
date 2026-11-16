/** Actual compiled business renderer, canonical diagram generator, no provider/source connection. */
import { chromium } from "../../apps/console/node_modules/playwright/index.mjs";
import assert from "node:assert/strict";
import http from "node:http";
import path from "node:path";
import { execFileSync } from "node:child_process";
import { readFile, mkdir, writeFile } from "node:fs/promises";

const web = path.resolve(
  process.env.HARNESS_MERMAID_WEB ?? "apps/console/dist/ui-stream-fix",
);
const output = path.resolve(
  process.env.HARNESS_MERMAID_OUTPUT ??
    "apps/console/dist/qualification/lineage-mermaid",
);
await mkdir(output, { recursive: true });
const canonical = execFileSync(
  ".venv/bin/python",
  [
    "-c",
    `
from harness.compat.canonical import _View
graph = {'nodes': [
 {'id':'source','kind':'dataset','namespace':'bronze','name':'supplier "source"'},
 {'id':'operation','kind':'operation','namespace':'dbt','name':'supplier & organisation'},
 {'id':'target','kind':'dataset','namespace':'silver','name':'supplier_version'},
], 'edges': [
 {'source':'source','target':'operation','kind':'reads'},
 {'source':'operation','target':'target','kind':'writes'},
]}
print(_View.diagram([graph]))
`,
  ],
  { encoding: "utf8" },
).trim();
assert.match(canonical, /^flowchart LR/);
const columnDiagram = `flowchart LR
  subgraph source_layer["Source observée"]
    source["bronze.supplier.supplier_id"]
    organisation["bronze.supplier.organisation_id"]
  end
  subgraph target_layer["Transformation & résultat"]
    op["Associer les clés (fournisseur, organisation)"]
    target["silver.supplier_version.supplier_id"]
  end
  source -->|"lit"| op
  organisation -->|"lit"| op
  op -->|"écrit"| target`;
const extraDiagram = process.env.HARNESS_MERMAID_DIAGRAM
  ? (await readFile(process.env.HARNESS_MERMAID_DIAGRAM, "utf8")).trim()
  : null;
if (extraDiagram) assert.match(extraDiagram, /^flowchart LR/);
const diagramCount = extraDiagram ? 3 : 2;
const finalText = `## Origine des données\n\n\`\`\`mermaid\n${canonical}\n\`\`\`\n\nLe modèle Silver est construit depuis la source par l’opération observée.\n\n## Colonnes\n\n\`\`\`mermaid\n${columnDiagram}\n\`\`\`\n\nLes deux clés participent à la transformation illustrée.${extraDiagram ? `\n\n## Parcours observé\n\n\`\`\`mermaid\n${extraDiagram}\n\`\`\`` : ""}`;
const session = {
  id: "lineage-fixture",
  binding_id: "binding",
  workspace_id: "business",
  account_id: "fixture",
  provider: "codex",
  title: "Lignage Mermaid",
  title_revision: 0,
  status: "active",
  created_at: 1,
};
const events: any[] = [],
  streams = new Set<http.ServerResponse>();
let completed = false;
const emit = (type: string, payload: any) => {
  const event = {
    sequence: events.length + 1,
    session_id: session.id,
    task_id: "task",
    type,
    payload,
    created_at: 1,
  };
  events.push(event);
  for (const response of streams)
    response.write(`data: ${JSON.stringify(event)}\n\n`);
};
const csp = /response\.headers\['Content-Security-Policy'\]="([^"]+)"/.exec(
  await readFile("src/harness/product/app.py", "utf8"),
)![1];
const outside: string[] = [],
  mutations: string[] = [],
  pageErrors: string[] = [];
const server = http.createServer(async (request, response) => {
  response.setHeader("Content-Security-Policy", csp);
  response.setHeader("X-Content-Type-Options", "nosniff");
  const url = new URL(request.url!, "http://localhost");
  const json = (body: unknown, status = 200) => {
    response.writeHead(status, { "Content-Type": "application/json" });
    response.end(JSON.stringify(body));
  };
  if (request.method !== "GET") {
    mutations.push(url.pathname);
    return json({}, 405);
  }
  if (url.pathname === "/api/v1/status")
    return json({
      schema_version: 1,
      presentation_version: 2,
      version: "0.5.0",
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
      user_id: "fixture",
      display_name: "Camille",
      workspaces: [{ id: "business", label: "Espace de test" }],
      accounts: [
        {
          account_id: "fixture",
          provider: "codex",
          status: "connected",
          label: "Compte de test",
        },
      ],
    });
  if (url.pathname === "/api/v1/sessions") return json({ sessions: [session] });
  if (url.pathname === "/api/v1/model-catalog")
    return json({
      presentation_version: 2,
      catalog_revision: "fixture",
      instances: [],
      defaults: null,
    });
  if (url.pathname === "/api/v1/usage")
    return json({
      presentation_version: 2,
      scope: {},
      usage: { status: "unavailable" },
      cost: { status: "unavailable" },
      quota: { status: "unavailable", windows: [] },
      limits: [],
    });
  if (url.pathname.endsWith("/history"))
    return json({
      presentation_version: 2,
      snapshot_sequence: completed ? events.length : 0,
      items: completed
        ? [
            {
              kind: "message",
              id: "answer",
              role: "assistant",
              channel: "final",
              text: finalText,
              sources: [],
              complete: true,
              first_sequence: 1,
              last_sequence: events.length,
              task_id: "task",
            },
            {
              kind: "event",
              id: "done",
              type: "task.completed",
              payload: {},
              first_sequence: events.length,
              last_sequence: events.length,
              task_id: "task",
            },
          ]
        : [],
      has_more: false,
      next_cursor: null,
    });
  if (url.pathname.endsWith("/events"))
    return json({
      events: events.filter(
        (e) => e.sequence > Number(url.searchParams.get("after") ?? 0),
      ),
    });
  if (url.pathname.endsWith("/stream")) {
    response.writeHead(200, { "Content-Type": "text/event-stream" });
    streams.add(response);
    response.write(": ready\n\n");
    for (const event of events.filter(
      (e) => e.sequence > Number(url.searchParams.get("after") ?? 0),
    ))
      response.write(`data: ${JSON.stringify(event)}\n\n`);
    response.on("close", () => streams.delete(response));
    return;
  }
  try {
    const relative = url.pathname.startsWith("/console/")
      ? url.pathname.slice(9) || "index.html"
      : "index.html";
    const file = path.resolve(web, relative);
    if (!file.startsWith(web + path.sep)) return json({}, 404);
    const bytes = await readFile(file);
    const types: Record<string, string> = {
      ".html": "text/html",
      ".js": "text/javascript",
      ".css": "text/css",
      ".svg": "image/svg+xml",
      ".png": "image/png",
      ".woff2": "font/woff2",
    };
    response.writeHead(200, {
      "Content-Type": types[path.extname(file)] ?? "application/octet-stream",
    });
    response.end(bytes);
  } catch {
    json({}, 404);
  }
});
await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
const address = server.address();
assert(address && typeof address !== "string");
const origin = `http://127.0.0.1:${address.port}`;
const browser = await chromium.launch({ headless: true });
const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
page.on("pageerror", (error) => pageErrors.push(error.message));
page.on("request", (request) => {
  if (
    !request.url().startsWith(origin + "/") &&
    !request.url().startsWith("data:")
  )
    outside.push(request.url());
});
const checks: string[] = [];
try {
  await page.goto(origin + "/console/");
  await page
    .locator("button.session")
    .filter({ hasText: "Lignage Mermaid" })
    .click();
  await page.getByTestId("composer-editor").waitFor();
  emit("assistant.delta", {
    message_id: "answer",
    channel: "final",
    text: finalText.slice(0, 70),
  });
  await page.locator('[data-message-id="answer"]').waitFor();
  checks.push("fragmented_fence_keeps_stream_readable");
  emit("assistant.final", {
    message_id: "answer",
    channel: "final",
    text: finalText,
    complete: true,
  });
  emit("task.completed", {});
  completed = true;
  const diagrams = page.locator("[data-markdown-mermaid] svg");
  await diagrams.nth(diagramCount - 1).waitFor({ timeout: 15000 });
  assert.equal(await diagrams.count(), diagramCount);
  const rendered = await diagrams.allTextContents();
  assert(rendered[0]?.includes("supplier_version"));
  assert(rendered[0]?.includes("supplier"));
  assert(rendered[1]?.includes("organisation_id"));
  assert(rendered[1]?.includes("Source observée"));
  checks.push("canonical_lineage_and_column_subgraphs_render_as_svg");
  if (extraDiagram) {
    assert(rendered[2]?.includes("d_supplier"));
    const nodes = [...extraDiagram.matchAll(/^\s+n\d+\[/gm)].length;
    assert((await diagrams.nth(2).locator("text").count()) >= nodes);
    checks.push("observed_multi_layer_lineage_renders_without_parser_failure");
  }
  const sourceButton = page
    .getByRole("button", { name: "Afficher le code", exact: true })
    .first();
  await sourceButton.click();
  await page
    .getByRole("button", { name: "Afficher le diagramme", exact: true })
    .first()
    .waitFor();
  await page
    .getByRole("button", { name: "Afficher le diagramme", exact: true })
    .first()
    .click();
  await diagrams.nth(diagramCount - 1).waitFor();
  checks.push("source_and_diagram_toggle_preserves_rendering");
  await page.screenshot({
    path: path.join(output, "rendered.png"),
    fullPage: true,
  });
  await page.reload();
  await page
    .locator("button.session")
    .filter({ hasText: "Lignage Mermaid" })
    .click();
  await diagrams.nth(diagramCount - 1).waitFor({ timeout: 15000 });
  assert.equal(await diagrams.count(), diagramCount);
  assert.equal(await page.locator('[data-message-id="answer"]').count(), 1);
  checks.push("logical_history_reopen_keeps_all_diagrams_without_duplicate");
  assert.deepEqual(pageErrors, []);
  assert.deepEqual(outside, []);
  assert.deepEqual(mutations, []);
  checks.push("same_origin_csp_no_runtime_errors_or_mutation");
  const result = {
    status: "passed",
    scope:
      "Local compiled renderer plus canonical diagram generator, deterministic stream/history, no source/model/account",
    checks,
    diagram_count: diagramCount,
    source_or_model_requests: 0,
  };
  await writeFile(
    path.join(output, "result.json"),
    JSON.stringify(result, null, 2) + "\n",
  );
  await writeFile(path.join(output, "canonical.mmd"), canonical + "\n");
  if (extraDiagram)
    await writeFile(path.join(output, "observed.mmd"), extraDiagram + "\n");
  console.log(JSON.stringify(result));
} catch (error) {
  await page.screenshot({
    path: path.join(output, "failure.png"),
    fullPage: true,
  });
  throw error;
} finally {
  await browser.close();
  for (const response of streams) response.end();
  server.closeAllConnections();
  await new Promise<void>((resolve) => server.close(() => resolve()));
}
