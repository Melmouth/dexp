/** Production renderer against deterministic API-v1/presentation-v2 fixtures. No source/model connection. */
import { chromium } from "../../apps/console/node_modules/playwright/index.mjs";
import assert from "node:assert/strict";
import AxeBuilder from "../../apps/console/node_modules/@axe-core/playwright/dist/index.mjs";
import http from "node:http";
import { readFile, mkdir, writeFile, rm } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
const repo = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "../..",
);
const { version } = JSON.parse(
  await readFile(path.join(repo, "src/harness/product_manifest.json"), "utf8"),
);
assert(
  typeof version === "string" &&
    /^\d+\.\d+\.\d+(?:[-+][A-Za-z0-9.-]+)?$/.test(version),
);
const output = path.join(
  repo,
  `apps/console/dist/qualification/renderer/${version}`,
);
await mkdir(output, { recursive: true });
await rm(path.join(output, "result.json"), { force: true });
const web = path.resolve(
  process.env.HARNESS_RENDERER_WEB ?? path.join(repo, "apps/console/dist/web"),
);
const backendSource = await readFile(
  path.join(repo, "src/harness/product/app.py"),
  "utf8",
);
const cspMatch =
  /response\.headers\['Content-Security-Policy'\]="([^"]+)"/.exec(
    backendSource,
  );
assert(
  cspMatch,
  "Fixture must read the exact backend CSP instead of maintaining a second policy.",
);
const contentSecurityPolicy = cspMatch[1]!;
assert(contentSecurityPolicy.includes("script-src 'self';"));
assert(
  !contentSecurityPolicy.includes("unsafe-eval") &&
    !contentSecurityPolicy.includes("wasm-unsafe-eval"),
);
const cspViolations: unknown[] = [];
const emittedModules = JSON.parse(
  await readFile(
    path.join(path.dirname(web), "web-module-inventory.json"),
    "utf8",
  ),
);
assert(
  Object.keys(emittedModules.source_sha256).some((file) =>
    file.includes("@shikijs/engine-javascript/"),
  ),
);
assert(
  !Object.keys(emittedModules.source_sha256).some(
    (file) =>
      file.includes("@shikijs/engine-oniguruma/") ||
      file.endsWith("/shiki/dist/wasm.mjs"),
  ),
);
let loseRenameResponse = false;
const titleReceipts = new Map<string, unknown>(),
  titleBodies: any[] = [];
let delayedHistory = false,
  delayedUsage = false;
const otherSession = {
  id: "qa-session-2",
  binding_id: "other-binding",
  workspace_id: "qa-workspace",
  account_id: "qa-account",
  provider: "codex",
  title: "Autre analyse",
  title_revision: 0,
  status: "ready",
  created_at: 1,
};
const sid = "qa-session-1",
  workspace = "qa-workspace";
let failureMode: "typed" | "terminal" | null = null;
let messagePosts = 0,
  usageGets = 0,
  titlePosts = 0,
  readmits = 0,
  contentGets = 0;
const requests: string[] = [],
  messageBodies: any[] = [],
  events: any[] = [];
const choice = {
  provider_instance_id: "native-primary",
  model_id: "reasoning-demo",
  model_options: { reasoning_effort: "medium" },
  catalog_revision: "fixture-v1",
};
let session: any = {
  id: sid,
  binding_id: "binding-one",
  workspace_id: workspace,
  account_id: "qa-account",
  provider: "codex",
  title: "Analyse des achats",
  title_source: "auto",
  title_status: "ready",
  title_revision: 1,
  status: "ready",
  created_at: 1,
  selection: {
    ...choice,
    driver_kind: "codex",
    requested: choice,
    effective: { ...choice, status: "submitted_not_confirmed" },
  },
};
const catalog = {
  presentation_version: 2,
  catalog_revision: "fixture-v1",
  instances: [
    {
      id: "native-primary",
      driver_kind: "codex",
      label: "Compte de recette",
      connection_mode: "native_subscription",
      billing_mode: "subscription",
      status: "ready",
      models: [
        {
          id: "reasoning-demo",
          label: "Modèle de recette",
          qualified: true,
          access_status: "not_verified",
          options: [
            {
              id: "reasoning_effort",
              label: "Raisonnement",
              role: "reasoning",
              type: "select",
              default: "medium",
              options: [
                { value: "medium", label: "Standard" },
                { value: "high", label: "Approfondi" },
              ],
            },
          ],
        },
        {
          id: "unqualified-local",
          label: "Modèle non qualifié",
          qualified: false,
          disabled_reason: "Non qualifié",
          options: [],
        },
      ],
    },
    {
      id: "admin-fixture",
      driver_kind: "vertex",
      label: "Fournisseur administré de recette",
      connection_mode: "managed",
      billing_mode: "token",
      status: "unavailable",
      reason: "Fixture non connectée",
      models: [
        {
          id: "managed-demo",
          label: "Modèle administré fictif",
          qualified: false,
          disabled_reason: "Non qualifié",
          options: [],
        },
      ],
    },
  ],
  defaults: choice,
};
const baseText =
  '# Résultat\n\nUne réponse **métier** et lisible.\n\n> Une réserve utile.\n\n- Contrats actifs\n  - Février\n\n| Organisation | Montant |\n|---|---:|\n| Genève | 12 345 € |\n\n```sql title="Contrats actifs" internal_id="qa-hidden-metadata"\nSELECT organisation FROM contracts;\n```\n\n```mermaid\nflowchart LR\n A[Demandes] --> B[Contrats] --> C[Factures]\n A --> D[Commandes] --> E[Lignes] --> F[Montants]\n B --> E\n D --> G[Fournisseurs] --> H[Contrôles]\n E --> H --> I[Conclusion]\n```\n\n[Documentation](https://example.test/documentation)\n\n[Interdit](javascript:alert(1))';
const activities = Array.from({ length: 100 }, (_, i) => ({
  id: `qa-call-${i}`,
  kind: "activity",
  activity_id: `qa-call-${i}`,
  group_id: "qa-batch",
  task_id: "qa-task",
  name: i < 4 ? "execute_sql" : "describe_schema",
  label: "Lecture des informations",
  status:
    i === 2
      ? "failed"
      : i === 3
        ? "interrupted"
        : i === 4
          ? "incomplete"
          : "completed",
  details: {
    ordinal: i,
    resource: "reporting.orders",
    status: i === 2 ? "failed" : "completed",
  },
  first_sequence: 20 + i,
  last_sequence: 120 + i,
}));
const history: any = {
  presentation_version: 2,
  snapshot_sequence: 300,
  items: [
    {
      kind: "message",
      id: "qa-user",
      role: "user",
      channel: "user",
      text: "Analyser les contrats",
      complete: true,
      first_sequence: 1,
      last_sequence: 1,
      task_id: "qa-task",
    },
    ...activities,
    {
      kind: "message",
      id: "qa-comment",
      role: "assistant",
      channel: "commentary",
      text: "Je consulte les informations disponibles.",
      complete: true,
      first_sequence: 10,
      last_sequence: 10,
      task_id: "qa-task",
    },
    {
      kind: "message",
      id: "qa-final",
      role: "assistant",
      channel: "final",
      text: baseText,
      complete: true,
      first_sequence: 250,
      last_sequence: 250,
      task_id: "qa-task",
      sources: [{ label: "Contrats", detail: "Périodes de validité" }],
    },
  ],
  has_more: false,
  next_cursor: null,
};
function event(type: string, payload: any, task = "live-task") {
  const e = {
    sequence: 301 + events.length,
    type,
    payload,
    task_id: task,
    session_id: sid,
    created_at: 1,
  };
  events.push(e);
  return e;
}
const server = http.createServer(async (req, res) => {
  res.setHeader("Content-Security-Policy", contentSecurityPolicy);
  res.setHeader("X-Content-Type-Options", "nosniff");
  const url = new URL(req.url ?? "/", "http://localhost");
  requests.push(`${req.method} ${url.pathname}`);
  const json = (body: unknown, status = 200) => {
    res.writeHead(status, { "Content-Type": "application/json" });
    res.end(JSON.stringify(body));
  };
  if (url.pathname === "/api/v1/status")
    return json({
      schema_version: 1,
      presentation_version: 2,
      version,
      status: "ready",
      authentication: {
        mode: "oidc",
        configured: true,
        login_url: "/auth/login",
      },
      providers: [{ id: "codex", label: "Codex", status: "ready" }],
    });
  if (url.pathname === "/api/v1/me")
    return json({
      user_id: "qa-user",
      display_name: "Camille",
      workspaces: [{ id: workspace, label: "Espace de recette" }],
      accounts: [
        {
          account_id: "qa-account",
          provider: "codex",
          provider_instance_id: "native-primary",
          label: "Compte de recette",
          status: "connected",
        },
      ],
    });
  if (url.pathname === "/api/v1/model-catalog") return json(catalog);
  if (url.pathname === "/api/v1/sessions" && req.method === "GET")
    return json({ sessions: [session, otherSession] });
  if (url.pathname.includes("/history/items/")) {
    contentGets++;
    const text = "Contenu complet 👩‍💻 avec des accents : électricité.";
    const chars = Array.from(text),
      offset =
        url.searchParams.get("cursor") === "signed-start"
          ? 0
          : Number(url.searchParams.get("cursor")?.replace("part-", ""));
    return json({
      presentation_version: 2,
      item_id: "large-message",
      snapshot_sequence: 300,
      content_type: "text/plain",
      text: chars.slice(offset, offset + 20).join(""),
      offset,
      has_more: offset + 20 < chars.length,
      next_cursor: offset + 20 < chars.length ? `part-${offset + 20}` : null,
    });
  }
  if (url.pathname.endsWith("/artifacts")) return json({ artifacts: [] });
  if (url.pathname.endsWith("/documents") && req.method === "GET")
    return json({ documents: [], outputs: [], next_offset: null });
  if (url.pathname === "/api/v1/document-formats")
    return json({
      formats: ["csv", "xlsx", "md", "pdf"].map((format) => ({
        format,
        max_bytes: 64 * 1024 ** 2,
        notes: [],
      })),
    });
  if (url.pathname.endsWith("/history")) {
    if (url.pathname.includes("qa-session-2"))
      return json({
        presentation_version: 2,
        snapshot_sequence: 0,
        items: [],
        has_more: false,
        next_cursor: null,
      });
    if (url.searchParams.has("cursor")) {
      if (delayedHistory) await new Promise((r) => setTimeout(r, 500));
      return json({
        ...history,
        items: [
          {
            kind: "message",
            id: "private-old-A",
            role: "assistant",
            text: "PRIVATE_A_OLD",
            complete: true,
            first_sequence: 0,
            last_sequence: 0,
          },
        ],
        has_more: false,
        next_cursor: null,
      });
    }
    return json({ ...history, has_more: true, next_cursor: "older-cursor" });
  }
  if (url.pathname.endsWith("/stream")) {
    res.writeHead(200, { "Content-Type": "text/event-stream" });
    for (const e of events.filter(
      (e) =>
        !url.pathname.includes("qa-session-2") &&
        e.sequence > Number(url.searchParams.get("after") ?? 0),
    )) {
      const data = Buffer.from(`data: ${JSON.stringify(e)}\n\n`);
      for (let i = 0; i < data.length; i += 7)
        res.write(data.subarray(i, i + 7));
    }
    res.end();
    return;
  }
  if (url.pathname === "/api/v1/usage") {
    usageGets++;
    if (delayedUsage) await new Promise((r) => setTimeout(r, 500));
    return json({
      presentation_version: 2,
      scope: { workspace_id: workspace, session_id: sid },
      usage: {
        status: "available",
        input_tokens: 1234,
        output_tokens: 567,
        source: "native_report",
        observed_at: 1,
      },
      cost: {
        status: "unavailable",
        amount: null,
        currency: null,
        source: "subscription_no_token_price",
      },
      quota: { status: "unavailable", windows: [], observed_at: null },
      limits: [],
    });
  }
  if (req.method === "POST") {
    let raw = "";
    for await (const chunk of req) raw += chunk;
    const body = raw ? JSON.parse(raw) : {};
    if (url.pathname.endsWith("/messages")) {
      messagePosts++;
      messageBodies.push(body);
      const task = `live-task-${messagePosts}`;
      const emit = (type: string, payload: any) => event(type, payload, task);
      emit("user.message", {
        message_id: `live-user-${messagePosts}`,
        text: body.text,
      });
      if (failureMode) {
        emit("assistant.delta", {
          message_id: `partial-${messagePosts}`,
          channel: "final",
          text: "Montant observé, conclusion encore à vérifier.",
          complete: false,
        });
        const failure = failureMode;
        failureMode = null;
        if (failure === "typed")
          emit("error", {
            schema_version: 1,
            code: "event_too_large",
            category: "processing",
            message: "La transmission d’un événement a été interrompue.",
            can_resume: false,
            partial_results_preserved: true,
            recovery: {
              action: "contact_operator",
              automatic: false,
              review_required: true,
            },
            diagnostic: {
              phase: "emission_persistence",
              method: "item/completed",
              exception_type: "ProductError",
            },
          });
        emit(
          "task.failed",
          failure === "terminal" ? { error_code: "native_disconnected" } : {},
        );
        return json({ accepted: true });
      }
      emit("assistant.delta", {
        message_id: `live-comment-${messagePosts}`,
        channel: "commentary",
        text: "Vérification… ",
        complete: false,
      });
      emit("assistant.delta", {
        message_id: `live-final-${messagePosts}`,
        channel: "final",
        text: "Résultat confirmé 👩‍💻",
        complete: false,
      });
      emit("assistant.final", {
        message_id: `live-final-${messagePosts}`,
        channel: "final",
        text: "Résultat confirmé 👩‍💻",
        complete: true,
      });
      emit("task.completed", {});
      return json({ accepted: true });
    }
    if (url.pathname.endsWith("/title")) {
      titlePosts++;
      titleBodies.push(body);
      if (titleReceipts.has(body.idempotency_key))
        return json(titleReceipts.get(body.idempotency_key));
      if (body.expected_revision !== session.title_revision)
        return json(
          { error: { code: "title_conflict", message: "Le titre a changé." } },
          409,
        );
      session = {
        ...session,
        title: body.title,
        title_source: "manual",
        title_revision: session.title_revision + 1,
      };
      titleReceipts.set(body.idempotency_key, structuredClone(session));
      if (loseRenameResponse) {
        loseRenameResponse = false;
        event("session.title.updated", {
          title: session.title,
          title_source: "manual",
          title_status: "ready",
          title_revision: session.title_revision,
        });
        return json(
          {
            error: {
              code: "response_lost",
              message: "La réponse à la modification a été perdue.",
            },
          },
          503,
        );
      }
      return json(session);
    }
    if (url.pathname.endsWith("/readmit")) {
      readmits++;
      session = {
        ...session,
        binding_id: `binding-${readmits + 1}`,
        selection: {
          ...body,
          requested: body,
          effective: { ...body, status: "submitted_not_confirmed" },
        },
      };
      return json(session);
    }
  }
  const relative = url.pathname.replace(/^\/console\/?/, "") || "index.html";
  const target = path.resolve(web, relative);
  if (
    !target.startsWith(web + path.sep) &&
    target !== path.join(web, "index.html")
  ) {
    res.writeHead(404).end();
    return;
  }
  try {
    const data = await readFile(target);
    const ext = path.extname(target);
    res.writeHead(200, {
      "Content-Type":
        (
          {
            ".html": "text/html",
            ".js": "text/javascript",
            ".css": "text/css",
            ".woff2": "font/woff2",
            ".woff": "font/woff",
            ".wasm": "application/wasm",
          } as any
        )[ext] ?? "application/octet-stream",
    });
    res.end(data);
  } catch {
    res.writeHead(404).end();
  }
});
await new Promise<void>((r) => server.listen(0, "127.0.0.1", r));
const address = server.address() as any;
const browser = await chromium.launch({ headless: true });
const context = await browser.newContext({
  viewport: { width: 1440, height: 900 },
  reducedMotion: "reduce",
});
await context.addInitScript(() => {
  (window as any).qaCspViolations = [];
  document.addEventListener("securitypolicyviolation", (event) => {
    (window as any).qaCspViolations.push({
      directive: event.effectiveDirective,
      blockedURI: event.blockedURI,
      disposition: event.disposition,
    });
  });
});
const page = await context.newPage();
const failures: string[] = [];
const requestFailures: {
  method: string;
  url: string;
  error: string | undefined;
}[] = [];
page.on("pageerror", (e) => failures.push(String(e)));
page.on("requestfailed", (request) =>
  requestFailures.push({
    method: request.method(),
    url: request.url(),
    error: request.failure()?.errorText,
  }),
);
try {
  await page.goto(`http://127.0.0.1:${address.port}/console/`);
  await page
    .locator("button.session")
    .filter({ hasText: /Analyse des achats/ })
    .click();
  await page.getByTestId("composer-editor").waitFor();
  await page.getByRole("heading", { name: "Résultat", exact: true }).waitFor();
  await page.locator("[data-markdown-mermaid] svg").waitFor({ timeout: 15000 });
  await page
    .locator(
      '.chat-markdown-codeblock[data-language="sql"] .t3-highlight span[style*="color"]',
    )
    .first()
    .waitFor({ timeout: 8000 });
  assert.equal(
    await page
      .locator(
        '.chat-markdown-codeblock[data-language="sql"] .t3-highlight code',
      )
      .innerText(),
    "SELECT organisation FROM contracts;",
  );
  const expand = page.getByRole("button", { name: /^Agrandir le diagramme/ });
  await expand.click();
  const viewerDialog = page.getByRole("dialog", { name: "Diagramme agrandi" });
  await viewerDialog.waitFor();
  const zoomable = viewerDialog.getByRole("region", {
    name: "Diagramme agrandi, image zoomable",
  });
  await zoomable
    .locator("img")
    .evaluate((image: HTMLImageElement) => image.decode());
  const measureViewer = () =>
    zoomable.evaluate((element) => {
      const viewport = element as HTMLElement,
        image = viewport.querySelector("img")!;
      const v = viewport.getBoundingClientRect(),
        i = image.getBoundingClientRect();
      return {
        zoom: Number(viewport.dataset.zoom),
        left: viewport.scrollLeft,
        top: viewport.scrollTop,
        viewport: { x: v.x, y: v.y, width: v.width, height: v.height },
        image: { x: i.x, y: i.y, width: i.width, height: i.height },
      };
    });
  const diagramA11y = await new AxeBuilder({ page }).analyze();
  assert.deepEqual(
    diagramA11y.violations
      .filter((v) => v.impact === "critical" || v.impact === "serious")
      .map((v) => v.id),
    [],
  );
  const fitView = await measureViewer();
  const dialogBox = (await viewerDialog.boundingBox())!;
  assert(
    Math.abs(dialogBox.x + dialogBox.width / 2 - 720) < 2,
    "dialog centered horizontally",
  );
  assert(
    Math.abs(dialogBox.y + dialogBox.height / 2 - 450) < 2,
    `dialog centered vertically: ${JSON.stringify({
      dialogBox,
      css: await viewerDialog.evaluate((e) => {
        const s = getComputedStyle(e);
        return {
          position: s.position,
          top: s.top,
          bottom: s.bottom,
          marginTop: s.marginTop,
          marginBottom: s.marginBottom,
          height: s.height,
        };
      }),
    })}`,
  );
  assert(
    fitView.image.width <= fitView.viewport.width &&
      fitView.image.height <= fitView.viewport.height,
  );
  assert(
    Math.abs(
      fitView.image.x +
        fitView.image.width / 2 -
        fitView.viewport.x -
        fitView.viewport.width / 2,
    ) < 2,
  );
  assert(
    Math.abs(
      fitView.image.y +
        fitView.image.height / 2 -
        fitView.viewport.y -
        fitView.viewport.height / 2,
    ) < 2,
  );
  const point = {
    x: fitView.viewport.x + fitView.viewport.width / 2 + 30,
    y: fitView.viewport.y + fitView.viewport.height / 2,
  };
  const anchor = {
    x: (point.x - fitView.image.x) / fitView.image.width,
    y: (point.y - fitView.image.y) / fitView.image.height,
  };
  await page.mouse.move(point.x, point.y);
  await page.mouse.wheel(0, -500);
  await page.waitForFunction(
    () =>
      Number(
        document.querySelector<HTMLElement>(".t3-zoomable-image")?.dataset.zoom,
      ) > 2.5,
  );
  const zoomed = await measureViewer();
  assert(
    Math.abs((point.x - zoomed.image.x) / zoomed.image.width - anchor.x) < 0.01,
    "wheel retains horizontal image coordinate at pointer",
  );
  assert(
    Math.abs((point.y - zoomed.image.y) / zoomed.image.height - anchor.y) <
      0.01,
    "wheel retains vertical image coordinate at pointer",
  );
  await page.mouse.down();
  await page.mouse.move(point.x + 90, point.y + 50, { steps: 5 });
  await page.mouse.up();
  const dragged = await measureViewer();
  assert(
    zoomed.left - dragged.left > 70 && zoomed.top - dragged.top > 30,
    "drag changes both scroll coordinates",
  );
  assert.equal(
    dragged.zoom,
    zoomed.zoom,
    "drag does not toggle zoom on release",
  );
  await zoomable.focus();
  await page.keyboard.press("ArrowRight");
  assert((await measureViewer()).left > dragged.left + 30);
  await page.keyboard.press("+");
  assert((await measureViewer()).zoom > dragged.zoom);
  await page.keyboard.press("0");
  assert.equal((await measureViewer()).zoom, 1);
  // Ctrl-wheel is the browser's trackpad pinch representation.
  await zoomable.dispatchEvent("wheel", {
    deltaY: -50,
    ctrlKey: true,
    clientX: point.x,
    clientY: point.y,
  });
  assert((await measureViewer()).zoom > 1.6);
  await viewerDialog
    .getByRole("button", { name: "Ajuster", exact: true })
    .click();
  const cdp = await context.newCDPSession(page);
  await cdp.send("Input.dispatchTouchEvent", {
    type: "touchStart",
    touchPoints: [
      { x: point.x - 50, y: point.y, id: 1 },
      { x: point.x + 50, y: point.y, id: 2 },
    ],
  });
  await cdp.send("Input.dispatchTouchEvent", {
    type: "touchMove",
    touchPoints: [
      { x: point.x - 100, y: point.y, id: 1 },
      { x: point.x + 100, y: point.y, id: 2 },
    ],
  });
  await cdp.send("Input.dispatchTouchEvent", {
    type: "touchEnd",
    touchPoints: [],
  });
  assert(
    (await measureViewer()).zoom > 1.8,
    "real two-finger gesture changes zoom",
  );
  await cdp.detach();
  const svgDownload = page.waitForEvent("download");
  await viewerDialog.getByRole("link", { name: "SVG", exact: true }).click();
  const svgFile = await svgDownload;
  await svgFile.saveAs(path.join(output, "diagramme.svg"));
  const svgContents = await readFile(
    path.join(output, "diagramme.svg"),
    "utf8",
  );
  assert.match(svgContents, /<svg/);
  assert(!/<script|<image|javascript:/i.test(svgContents));
  const pngDownload = page.waitForEvent("download", { timeout: 10000 });
  await viewerDialog.getByRole("button", { name: "PNG", exact: true }).click();
  const pngFile = await pngDownload;
  await pngFile.saveAs(path.join(output, "diagramme.png"));
  const pngBytes = await readFile(path.join(output, "diagramme.png"));
  assert.equal(pngBytes.subarray(0, 8).toString("hex"), "89504e470d0a1a0a");
  assert(pngBytes.readUInt32BE(16) > 100 && pngBytes.readUInt32BE(20) > 100);
  assert(
    await page.evaluate(async (encoded) => {
      const image = new Image();
      image.src = `data:image/png;base64,${encoded}`;
      await image.decode();
      const canvas = document.createElement("canvas");
      canvas.width = image.naturalWidth;
      canvas.height = image.naturalHeight;
      const context = canvas.getContext("2d")!;
      context.drawImage(image, 0, 0);
      const pixels = context.getImageData(
        0,
        0,
        canvas.width,
        canvas.height,
      ).data;
      const colors = new Set<string>();
      for (let i = 0; i < pixels.length; i += 16)
        if (pixels[i + 3])
          colors.add(`${pixels[i]},${pixels[i + 1]},${pixels[i + 2]}`);
      return colors.size > 32;
    }, pngBytes.toString("base64")),
    "PNG contains rendered diagram pixels, not an empty canvas",
  );
  await page.setViewportSize({ width: 390, height: 844 });
  await page.waitForFunction(
    () =>
      document.querySelector<HTMLElement>(".t3-zoomable-image")?.dataset
        .zoom === "1",
  );
  const mobileBox = (await viewerDialog.boundingBox())!;
  assert(
    mobileBox.x >= 0 &&
      mobileBox.x + mobileBox.width <= 391 &&
      mobileBox.y + mobileBox.height <= 845,
  );
  const mobileFit = await measureViewer();
  assert(
    mobileFit.image.width <= mobileFit.viewport.width &&
      mobileFit.image.height <= mobileFit.viewport.height,
  );
  await page.keyboard.press("Escape");
  await viewerDialog.waitFor({ state: "hidden" });
  assert(
    await expand.evaluate((element) => document.activeElement === element),
    "closing restores the expansion button focus",
  );
  await page.setViewportSize({ width: 1440, height: 900 });
  assert.deepEqual(
    await page.evaluate(() => (window as any).qaCspViolations),
    [],
  );
  assert.match(
    await page
      .locator(
        '.chat-markdown-codeblock[data-language="sql"] .chat-markdown-codeblock-header',
      )
      .innerText(),
    /Contrats actifs/,
  );
  assert.equal(
    await page.locator("[data-code-meta],[dataCodeMeta]").count(),
    0,
  );
  assert(
    !(await page
      .locator('[data-message-id="qa-final"]')
      .innerText()
      .then((text) => text.includes("qa-hidden-metadata"))),
  );
  const a11y = await new AxeBuilder({ page }).analyze();
  await writeFile(path.join(output, "axe.json"), JSON.stringify(a11y, null, 2));
  assert.deepEqual(
    a11y.violations
      .filter((v) => v.impact === "critical" || v.impact === "serious")
      .map((v) => ({
        id: v.id,
        impact: v.impact,
        nodes: v.nodes.map((n) => n.target),
      })),
    [],
  );
  assert.equal(
    await page.locator('.chat-markdown a[href^="javascript:"]').count(),
    0,
  );
  assert.equal(await page.locator(".chat-markdown table").count(), 1);
  assert.equal(await page.locator('[data-channel="commentary"]').count(), 1);
  await page.getByRole("button", { name: /100 consultations/ }).click();
  await page
    .getByRole("button", { name: /Lecture des informations/ })
    .first()
    .click();
  await page.locator("[data-activity-details]").waitFor();
  assert.match(
    await page.locator("[data-activity-details]").first().innerText(),
    /"ordinal": 0/,
  );
  assert.match(
    await page.locator('[data-testid="t3-timeline"]').innerText(),
    /execute_sql/,
  );
  assert.equal(
    await page
      .getByRole("button", { name: /Lecture des informations/ })
      .count(),
    100,
  );
  await page.getByRole("button", { name: /100 consultations/ }).click();
  assert.match(
    await page.locator('[data-testid="t3-timeline"]').innerText(),
    /3 à vérifier/,
  );
  const editor = page.getByTestId("composer-editor");
  await editor.fill("Quelle est la situation ?");
  await editor.press("Shift+Enter");
  await editor.press("a");
  assert.equal(messagePosts, 0);
  await editor.press("Control+Enter");
  await page.waitForFunction(() =>
    document.body.textContent?.includes("Résultat confirmé"),
  );
  assert.equal(messagePosts, 1);
  assert.match(messageBodies[0].text, /situation \?\na$/);
  assert.equal(typeof messageBodies[0].idempotency_key, "string");
  await editor.fill("/usage");
  await editor.press("Control+Enter");
  await page
    .getByRole("dialog", { name: "Utilisation", exact: true })
    .waitFor();
  const usageA11y = await new AxeBuilder({ page }).analyze();
  assert.deepEqual(
    usageA11y.violations
      .filter((v) => v.impact === "critical" || v.impact === "serious")
      .map((v) => v.id),
    [],
  );
  assert.equal(messagePosts, 1);
  assert.equal(usageGets, 1);
  assert.match(await page.getByRole("dialog").innerText(), /1234/);
  assert.match(await page.getByRole("dialog").innerText(), /Non disponible/);
  await page.getByRole("button", { name: "Fermer", exact: true }).click();
  await editor.fill("/cost");
  await editor.press("Control+Enter");
  await page.getByRole("dialog", { name: "Coût", exact: true }).waitFor();
  assert.equal(messagePosts, 1);
  assert.equal(usageGets, 2);
  await page.getByRole("button", { name: "Fermer", exact: true }).click();
  await page.keyboard.press("F2");
  await page
    .getByRole("dialog", { name: "Renommer la conversation" })
    .getByRole("textbox")
    .fill("Contrats — février 👩‍💻");
  await page.getByRole("button", { name: "Enregistrer le titre" }).click();
  await page.getByRole("heading", { name: "Contrats — février 👩‍💻" }).waitFor();
  assert.equal(titlePosts, 1);
  await page.getByRole("button", { name: /^Réglages/ }).click();
  await page.getByRole("menuitemradio", { name: "Approfondi" }).click();
  await page.waitForFunction(
    () => document.querySelector("h1")?.textContent === "Contrats — février 👩‍💻",
  );
  assert.equal(readmits, 1);
  await page.keyboard.press("Escape");
  await page.getByRole("button", { name: /Modèle de recette/ }).click();
  await page
    .getByRole("textbox", { name: "Rechercher un modèle" })
    .fill("administré");
  assert.equal(
    await page
      .getByRole("menuitem", { name: /Modèle administré fictif/ })
      .count(),
    0,
    "Another connection's models must not be offered in the current conversation",
  );
  await page
    .getByRole("textbox", { name: "Rechercher un modèle" })
    .fill("non qualifié");
  assert.equal(
    await page
      .getByRole("menuitem", { name: /Modèle non qualifié/ })
      .getAttribute("aria-disabled"),
    "true",
  );
  await page.keyboard.press("Escape");
  await page
    .getByRole("textbox", { name: "Rechercher un modèle" })
    .waitFor({ state: "hidden" });
  await page.screenshot({
    path: path.join(output, "conversation.png"),
    fullPage: true,
  });
  await page.reload();
  await page
    .locator("button.session")
    .filter({ hasText: /Contrats — février/ })
    .click();
  await page.getByTestId("composer-editor").waitFor();
  await page.getByRole("heading", { name: "Résultat", exact: true }).waitFor();
  assert.equal(messagePosts, 1);
  assert.equal(titlePosts, 1);
  delayedHistory = true;
  await page
    .getByRole("button", { name: "Charger les échanges précédents" })
    .click();
  await page
    .locator("button.session")
    .filter({ hasText: /Autre analyse/ })
    .click();
  await page.waitForTimeout(650);
  assert.equal(
    await page
      .getByRole("heading", { name: "Autre analyse", exact: true })
      .count(),
    1,
  );
  assert.equal(
    await page.getByText("PRIVATE_A_OLD", { exact: true }).count(),
    0,
  );
  await page
    .locator("button.session")
    .filter({ hasText: /Contrats — février/ })
    .click();
  await page.getByTestId("composer-editor").waitFor();
  delayedUsage = true;
  await editor.fill("/usage");
  await editor.press("Control+Enter");
  await page
    .locator("button.session")
    .filter({ hasText: /Autre analyse/ })
    .click();
  await page.waitForTimeout(650);
  assert.equal(
    await page
      .getByRole("dialog", { name: "Utilisation", exact: true })
      .count(),
    0,
  );
  assert.equal(messagePosts, 1);
  await page.keyboard.press("Control+k");
  await page.getByRole("dialog", { name: "Commandes de Data Explorer" }).waitFor();
  await page
    .getByRole("combobox", { name: "Rechercher une commande" })
    .fill("Coût");
  await page.keyboard.press("Enter");
  await page.getByRole("dialog", { name: "Coût", exact: true }).waitFor();
  assert.equal(messagePosts, 1);
  await page.keyboard.press("Escape");
  const unsafe = JSON.parse(
    await readFile(
      path.join(repo, "tests/e2e/fixtures/renderer/unsafe-rendering.json"),
      "utf8",
    ),
  );
  history.items = history.items.filter(
    (item: any) => item.kind !== "message" || item.role === "user",
  );
  history.items.push({
    kind: "message",
    id: "unsafe",
    role: "assistant",
    channel: "final",
    text: [
      ...unsafe.markdown,
      ...unsafe.mermaid.map(
        (source: string) => "```mermaid\n" + source + "\n```",
      ),
    ].join("\n\n"),
    complete: true,
    first_sequence: 250,
    last_sequence: 250,
  });
  await page.reload();
  await page
    .locator("button.session")
    .filter({ hasText: /Contrats — février/ })
    .click();
  await page.getByText(/Diagramme non affiché/).waitFor();
  assert.equal(
    await page
      .locator(
        ".chat-markdown script,.chat-markdown iframe,.chat-markdown svg a,.chat-markdown svg image",
      )
      .count(),
    0,
  );
  assert.equal(
    await page.evaluate(() => Boolean((window as any).__unsafe)),
    false,
  );
  assert.deepEqual(
    await page.evaluate(() => (window as any).qaCspViolations),
    [],
  );
  history.items = [
    {
      kind: "message",
      id: "large-message",
      role: "assistant",
      channel: "final",
      complete: true,
      first_sequence: 250,
      last_sequence: 250,
      content_state: "too_large",
      content_url: `/api/v1/sessions/${sid}/history/items/large-message/content?cursor=signed-start`,
    },
  ];
  await page.reload();
  await page
    .locator("button.session")
    .filter({ hasText: /Contrats — février/ })
    .click();
  await page
    .getByRole("button", { name: "Charger la réponse complète" })
    .click();
  await page
    .getByText("Contenu complet 👩‍💻 avec des accents : électricité.", {
      exact: true,
    })
    .waitFor();
  assert.equal(contentGets, 3);
  await page.setViewportSize({ width: 720, height: 450 });
  await page.getByTestId("composer-editor").fill("Question lisible à 200 %");
  const keyboardTarget = page.getByTestId("composer-editor");
  await keyboardTarget.dispatchEvent("keydown", {
    key: "Enter",
    code: "Enter",
    ctrlKey: true,
    isComposing: true,
  });
  await keyboardTarget.dispatchEvent("keydown", {
    key: "Enter",
    code: "Enter",
    ctrlKey: true,
    repeat: true,
  });
  assert.equal(messagePosts, 1);
  await page.screenshot({
    path: path.join(output, "zoom-layout.png"),
    fullPage: true,
  });
  loseRenameResponse = true;
  const revisionBeforeRetry = session.title_revision;
  await page.keyboard.press("F2");
  await page
    .getByRole("dialog", { name: "Renommer la conversation" })
    .getByRole("textbox")
    .fill("Nom repris après coupure");
  await page.getByRole("button", { name: "Enregistrer le titre" }).click();
  await page.waitForFunction(() =>
    document.body.textContent?.includes(
      "La réponse à la modification a été perdue.",
    ),
  );
  await page.waitForFunction(
    () =>
      document.querySelector("h1")?.textContent === "Nom repris après coupure",
  );
  await page.getByRole("button", { name: "Enregistrer le titre" }).click();
  await page
    .getByRole("dialog", { name: "Renommer la conversation" })
    .waitFor({ state: "hidden" });
  assert.equal(session.title_revision, revisionBeforeRetry + 1);
  assert.equal(titlePosts, 3);
  assert.equal(
    titleBodies.at(-1).idempotency_key,
    titleBodies.at(-2).idempotency_key,
  );
  assert.equal(titleBodies.at(-1).expected_revision, revisionBeforeRetry);
  failureMode = "typed";
  await page
    .getByTestId("composer-editor")
    .fill("Analyser un montant avec interruption");
  await page.getByTestId("composer-editor").press("Control+Enter");
  const fatalAlert = page
    .getByRole("alert")
    .filter({ hasText: "La transmission d’un événement" });
  await fatalAlert.waitFor();
  assert.match(
    await fatalAlert.innerText(),
    /résultats déjà enregistrés sont conservés/,
  );
  assert.match(await fatalAlert.innerText(), /Contactez l’administrateur/);
  assert(
    !/event_too_large|emission_persistence|live-task/.test(
      await fatalAlert.innerText(),
    ),
  );
  await page.locator('[data-message-id="partial-2"]').waitFor();
  await page.waitForTimeout(300);
  assert.equal(
    messagePosts,
    2,
    "a failure never automatically replays the request",
  );
  await page
    .getByTestId("composer-editor")
    .fill("Vérifier les résultats disponibles");
  await page.getByTestId("composer-editor").press("Control+Enter");
  await page.locator('[data-message-id="live-final-3"]').waitFor();
  assert.equal(
    await page.getByRole("alert").count(),
    0,
    "previous task error is not sticky after a new success",
  );
  assert.equal(await page.locator(".task-failure-history").count(), 0);
  assert.equal(await page.getByText(/Difficultés des échanges précédents/).count(), 0);
  await page.locator('[data-message-id="partial-2"]').waitFor();
  failureMode = "terminal";
  await page
    .getByTestId("composer-editor")
    .fill("Demande avec échec terminal seul");
  await page.getByTestId("composer-editor").press("Control+Enter");
  await page
    .getByRole("alert")
    .filter({ hasText: "L’analyse n’a pas pu se terminer" })
    .waitFor();
  assert.equal(messagePosts, 4, "task.failed alone is visible without retry");
  await page.getByTestId("composer-editor").fill("Nouvelle demande explicite");
  await page.getByTestId("composer-editor").press("Control+Enter");
  await page.locator('[data-message-id="live-final-5"]').waitFor();
  assert.equal(await page.getByRole("alert").count(), 0);
  assert.equal(messagePosts, 5);
  await page.reload();
  await page.locator('[data-message-id="live-final-5"]').waitFor();
  assert.equal(
    await page.getByRole("alert").count(),
    0,
    "reopening cannot resurrect historical errors as a current failure",
  );
  assert.equal(await page.locator(".task-failure-history").count(), 0);
  assert.equal(await page.getByText(/Difficultés des échanges précédents/).count(), 0);
  assert.equal(messagePosts, 5, "reopening history never replays execution");
  cspViolations.push(
    ...(await page.evaluate(() => (window as any).qaCspViolations)),
  );
  assert.deepEqual(cspViolations, []);
  assert.deepEqual(failures, []);
  await writeFile(
    path.join(output, "result.json"),
    JSON.stringify(
      {
        status: "passed",
        version,
        renderer_web: web,
        tests: [
          "T3 composition",
          "GFM/code/Mermaid",
          "canonical activities/group failure",
          "CtrlEnter/ShiftEnter",
          "usage/cost without model",
          "manual title and lost POST replay after SSE revision",
          "strict backend CSP SQL highlighting and Mermaid zoom",
          "pointer anchored wheel, trackpad, real touch pinch, drag, keyboard, fit and responsive BBOX",
          "sanitized SVG and actual PNG downloads; focus return",
          "typed terminal failure, preserved partial output, explicit new request and no sticky alert or automatic replay",
          "plain fence titles without opaque metadata",
          "descriptor options",
          "unqualified generic provider",
          "reopen",
        ],
        messagePosts,
        usageGets,
        titlePosts,
        readmits,
        requests,
        requestFailures,
        pageErrors: failures,
        content_security_policy: contentSecurityPolicy,
        syntax_highlighting:
          "SQL spans colored by local JavaScript RegExp engine",
        csp_violations: cspViolations,
        limits: [
          "Synthetic presentation fixture, not native model or Windows qualification",
        ],
      },
      null,
      2,
    ),
  );
  console.log("Product renderer browser fixtures passed");
} catch (error) {
  await page
    .screenshot({ path: path.join(output, "failure.png"), fullPage: true })
    .catch(() => {});
  await writeFile(
    path.join(output, "failure.json"),
    JSON.stringify(
      {
        error: String(error),
        requests,
        requestFailures,
        pageErrors: failures,
        content_security_policy: contentSecurityPolicy,
        csp_violations: await page.evaluate(
          () => (window as any).qaCspViolations,
        ),
      },
      null,
      2,
    ),
  );
  throw error;
} finally {
  await browser.close();
  await new Promise<void>((r) => server.close(() => r()));
}
