/** Real built renderer, deterministic server fixtures, no provider login or paid model. */
import { chromium } from "../../apps/console/node_modules/playwright/index.mjs";
import http from "node:http";
import { readFile, mkdtemp, writeFile, rm, readdir } from "node:fs/promises";
import path from "node:path";
import os from "node:os";
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
const root = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "../../apps/console",
);
const { version: productVersion } = JSON.parse(
  await readFile(path.join(root, "package.json"), "utf8"),
);
const buildRoot = path.resolve(
  process.env.HARNESS_PRODUCT_BUILD_DIR ??
    path.join(root, "dist"),
);
const artifacts = path.join(
  root,
  "dist/qualification/sessions",
);
await import("node:fs/promises").then((fs) =>
  fs.mkdir(artifacts, { recursive: true }),
);
await rm(path.join(artifacts, "frontend-qualification.json"), { force: true });
let authenticated = true,
  decisions = 0,
  messageCalls = 0,
  requestCount = 0;
let hasAccount = true,
  providerLoginDone = false;
let admissionChanged = false,
  readmissions = 0;
let currentUser = "fixture-user",
  currentName = "Camille";
const sid = "session-fixture";
const now = Date.now() / 1000;
const selection = {
  provider_instance_id: "native-fixture",
  model_id: "fixture-model",
  model_options: { reasoning_effort: "medium" },
  catalog_revision: "fixture-v2",
};
const catalog = {
  presentation_version: 2,
  catalog_revision: "fixture-v2",
  instances: [
    {
      id: "native-fixture",
      driver_kind: "codex",
      label: "Codex de recette",
      connection_mode: "native_subscription",
      billing_mode: "subscription",
      status: "ready",
      models: [
        {
          id: "fixture-model",
          label: "Modèle de recette",
          qualified: true,
          access_status: "not_verified",
          options: [],
        },
      ],
    },
  ],
  defaults: selection,
};
const events: Record<string, unknown>[] = [];
const add = (
  type: string,
  payload: Record<string, unknown>,
  task = `task-fixture-${messageCalls}`,
) =>
  events.push({
    sequence: events.length + 1,
    presentation_version: 2,
    type,
    payload,
    session_id: sid,
    task_id: task,
    created_at: now,
  });
const messages: { text: string; idempotency_key: string }[] = [];
function reset() {
  events.length = 0;
  messages.length = 0;
  decisions = 0;
  messageCalls = 0;
}
const server = http.createServer(async (req, res) => {
  requestCount++;
  const url = new URL(req.url ?? "/", `http://127.0.0.1`);
  const json = (v: unknown, status = 200) => {
    res.writeHead(status, { "Content-Type": "application/json" });
    res.end(JSON.stringify(v));
  };
  if (url.pathname === "/api/v1/status")
    return json({
      schema_version: 1,
      presentation_version: 2,
      status: "ready",
      version: productVersion,
      authentication: {
        mode: "oidc",
        configured: true,
        login_url: "/auth/login",
      },
      providers: [
        { id: "codex", status: "ready" },
        { id: "claude", status: "unqualified" },
      ],
    });
  if (url.pathname === "/api/v1/me")
    return authenticated
      ? json({
          user_id: currentUser,
          display_name: currentName,
          workspaces: [
            { id: "procurement", label: "Achats", capabilities: ["read"] },
          ],
          accounts: hasAccount
            ? [
                {
                  account_id: "private-account",
                  provider_instance_id: "native-fixture",
                  label: "Mon compte Codex",
                  provider: "codex",
                  workspace_id: "procurement",
                  status: "ready",
                },
              ]
            : [],
        })
      : json({ detail: { code: "authentication_required" } }, 401);
  if (url.pathname === "/api/v1/model-catalog") return json(catalog);
  if (
    url.pathname === "/api/v1/providers/codex/logout" &&
    req.method === "POST"
  ) {
    const body = [];
    for await (const c of req) body.push(c);
    const b = JSON.parse(Buffer.concat(body).toString());
    assert.equal(b.workspace_id, "procurement");
    assert.equal(b.account_id, "private-account");
    hasAccount = false;
    return json({ status: "signed_out", provider: "codex" });
  }
  if (
    url.pathname === "/api/v1/providers/codex/login" &&
    req.method === "POST"
  ) {
    const body = [];
    for await (const c of req) body.push(c);
    assert.equal(
      JSON.parse(Buffer.concat(body).toString()).workspace_id,
      "procurement",
    );
    return json({
      login_id: "login-fixture",
      status: "pending",
      auth_url: "https://auth.openai.com/device",
      user_code: "ABCD-1234",
      expires_at: now + 300,
    });
  }
  if (
    url.pathname === "/api/v1/providers/codex/login/login-fixture" &&
    req.method === "GET"
  ) {
    if (providerLoginDone) hasAccount = true;
    return json({
      login_id: "login-fixture",
      status: providerLoginDone ? "connected" : "pending",
    });
  }
  if (url.pathname === "/api/v1/sessions" && req.method === "GET")
    return json({ sessions: [] });
  if (url.pathname === "/api/v1/sessions" && req.method === "POST") {
    const chunks = [];
    for await (const c of req) chunks.push(c);
    const b = JSON.parse(Buffer.concat(chunks).toString());
    assert.equal(b.workspace_id, "procurement");
    return json(
      {
        id: sid,
        binding_id: "binding-fixture",
        title: "Nouvelle conversation",
        provider: b.provider,
        selection,
        account_id: b.account_id,
        workspace_id: b.workspace_id,
        status: "active",
        created_at: now,
      },
      201,
    );
  }
  if (url.pathname.endsWith("/history")) {
    const projected: any[] = [];
    for (const raw of events) {
      const event = raw as any,
        payload = event.payload;
      if (
        event.type === "user.message" ||
        event.type.startsWith("assistant.")
      ) {
        const id = payload.message_id;
        let item = projected.find((value) => value.id === id);
        if (!item) {
          item = {
            kind: "message",
            id,
            role: event.type === "user.message" ? "user" : "assistant",
            channel: payload.channel ?? "user",
            text: "",
            complete: false,
            first_sequence: event.sequence,
            task_id: event.task_id,
          };
          projected.push(item);
        }
        item.text =
          event.type === "assistant.delta"
            ? item.text + payload.text
            : payload.text;
        item.last_sequence = event.sequence;
        item.complete = event.type !== "assistant.delta";
        if (payload.sources) item.sources = payload.sources;
      } else if (!event.type.startsWith("internal.")) {
        projected.push({
          kind: "event",
          id: `event:${event.sequence}`,
          first_sequence: event.sequence,
          last_sequence: event.sequence,
          task_id: event.task_id,
          type: event.type,
          payload,
        });
      }
    }
    return json({
      presentation_version: 2,
      snapshot_sequence: events.length,
      items: projected,
      has_more: false,
      next_cursor: null,
      retention_state: "complete",
    });
  }
  if (url.pathname.endsWith("/stream")) {
    if (admissionChanged)
      return json(
        {
          detail: {
            code: "session_readmission_required",
            message: "Le contexte a changé.",
          },
        },
        409,
      );
    res.writeHead(200, {
      "Content-Type": "text/event-stream",
      "Cache-Control": "no-cache",
    });
    const cursor = Number(url.searchParams.get("after") ?? 0);
    for (const e of events.filter((e) => Number(e.sequence) > cursor))
      res.write("data: " + JSON.stringify(e) + "\n\n");
    return res.end();
  }
  if (url.pathname.endsWith("/readmit") && req.method === "POST") {
    for await (const _ of req) {
    }
    readmissions++;
    admissionChanged = false;
    add("session.revised", { revision: 2 });
    return json({
      id: sid,
      binding_id: "binding-revised",
      title: "Nouvelle conversation",
      provider: "codex",
      selection,
      account_id: "private-account",
      workspace_id: "procurement",
      status: "active",
      created_at: now,
    });
  }
  if (url.pathname.endsWith("/messages") && req.method === "POST") {
    const chunks = [];
    for await (const c of req) chunks.push(c);
    const b = JSON.parse(Buffer.concat(chunks).toString());
    messages.push(b);
    messageCalls++;
    add("user.message", {
      message_id: `user-${messageCalls}`,
      channel: "user",
      text: b.text,
    });
    if (messageCalls === 1) {
      add("internal.context", {
        role: "user",
        text: "HIDDEN HOOK FEEDBACK 819234",
      });
      add("assistant.delta", {
        message_id: `assistant-${messageCalls}`,
        channel: "final",
        text: "Les contrats actifs sont au nombre de **12**. ",
      });
      add("assistant.final", {
        message_id: `assistant-${messageCalls}`,
        channel: "final",
        text: "Les contrats actifs sont au nombre de **12**. Le fournisseur porte la référence métier 44756ba3-614a-4a10-8d5f-e5f190f663ef.",
        sources: [
          { label: "Contrats — périodes de validité", detail: "Février 2026" },
        ],
      });
      add("annotation.proposed", {
        id: "proposal-fixture",
        category: "warning",
        text: "Une jointure fournisseur exige aussi l’organisation et la période de validité.",
      });
      add("task.completed", {});
    } else {
      add("consent.requested", {
        id: "decision-fixture",
        status: "pending",
        fingerprint: "a".repeat(64),
        content: {
          action: "Enregistrer une connaissance",
          category: "warning",
          text: "Une jointure fournisseur exige aussi l’organisation et la période de validité.",
        },
        expires_at: now + 300,
      });
    }
    return json(
      { task_id: `task-fixture-${messageCalls}`, status: "queued", replayed: false },
      202,
    );
  }
  if (
    url.pathname === "/api/v1/decisions/decision-fixture" &&
    req.method === "POST"
  ) {
    const chunks = [];
    for await (const c of req) chunks.push(c);
    const b = JSON.parse(Buffer.concat(chunks).toString());
    assert.equal(b.fingerprint, "a".repeat(64));
    decisions++;
    add("consent.resolved", { id: "decision-fixture", status: b.decision });
    add("task.completed", {});
    return json({ id: "decision-fixture", status: b.decision });
  }
  if (url.pathname.startsWith("/console/")) {
    let rel = url.pathname.slice("/console/".length) || "index.html";
    const file = path.resolve(buildRoot, "web", decodeURIComponent(rel));
    if (!file.startsWith(path.join(buildRoot, "web") + path.sep))
      return json({}, 403);
    try {
      const content = await readFile(file);
      res.writeHead(200, {
        "Content-Type": file.endsWith(".js")
          ? "application/javascript"
          : file.endsWith(".css")
            ? "text/css"
            : file.endsWith(".woff2")
              ? "font/woff2"
              : "text/html",
      });
      return res.end(content);
    } catch {
      return json({}, 404);
    }
  }
  return json({}, 404);
});
await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
const port = (server.address() as { port: number }).port;
const origin = `http://127.0.0.1:${port}`;
const cached = path.join(os.homedir(), ".cache/ms-playwright");
let executable: string | undefined;
for (const entry of (await readdir(cached).catch(() => []))
  .filter((x) => /^chromium-\d+$/.test(x))
  .sort((a, b) => Number(b.split("-")[1]) - Number(a.split("-")[1]))) {
  const p = path.join(cached, entry, "chrome-linux64/chrome");
  try {
    await readFile(p);
    executable = p;
    break;
  } catch {}
}
let browser;
const findings: { name: string; status: string; detail?: string }[] = [];
try {
  browser = await chromium.launch({
    headless: true,
    ...(executable ? { executablePath: executable } : {}),
  });
  const page = await browser.newPage({
    viewport: { width: 1440, height: 950 },
  });
  page.setDefaultTimeout(10000);
  const errors: string[] = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.goto(origin + "/console/");
  try {
    await page
      .getByRole("region", { name: "Accueil", exact: true })
      .waitFor({ timeout: 10000 });
  } catch (error) {
    console.error(
      "UI errors",
      errors,
      "body",
      await page.locator("body").innerText(),
    );
    await page.screenshot({ path: path.join(artifacts, "failure.png") });
    throw error;
  }
  await page.screenshot({
    path: path.join(artifacts, "welcome.png"),
    fullPage: true,
  });
  findings.push({ name: "built_renderer_onboarding", status: "passed" });
  await page
    .getByRole("button", { name: "Nouvelle conversation", exact: true })
    .first()
    .click();
  await page.getByRole("dialog").waitFor();
  await page.getByRole("button", { name: "Ouvrir la conversation" }).click();
  await page.getByTestId("composer-editor").waitFor();
  await page
    .getByTestId("composer-editor")
    .fill("Combien de contrats sont actifs en février 2026 ?");
  await page.getByRole("button", { name: "Envoyer la question" }).click();
  await page.getByText("Les contrats actifs sont au nombre de", { exact: false }).waitFor();
  assert.equal(await page.getByText("Confirmer cette action", { exact: true }).count(), 0);
  assert.equal(await page.getByText("HIDDEN HOOK FEEDBACK 819234").count(), 0);
  assert.equal(
    await page
      .getByText("Les contrats actifs sont au nombre de", { exact: false })
      .count(),
    1,
  );
  assert.equal(decisions, 0);
  assert.equal(messageCalls, 1);
  await page.getByText("Sources consultées", { exact: true }).click();
  await page.getByText("Contrats — périodes de validité").waitFor();
  findings.push({
    name: "question_stream_sources_and_hook_separation",
    status: "passed",
  });
  await page.getByTestId("composer-editor").fill(
    "Enregistrer une connaissance de catégorie warning : une jointure fournisseur exige aussi l’organisation et la période de validité.",
  );
  await page.getByRole("button", { name: "Envoyer la question" }).click();
  await page.getByText("Confirmer cette action", { exact: true }).waitFor();
  assert.equal(decisions, 0);
  assert.equal(messageCalls, 2);
  assert.match(messages[1]!.text, /catégorie warning/);
  await page.getByRole("button", { name: "Refuser", exact: true }).click();
  await page.getByText("Confirmer cette action", { exact: true }).waitFor({ state: "hidden" });
  assert.equal(decisions, 1);
  await page.screenshot({
    path: path.join(artifacts, "analysis-annotation.png"),
    fullPage: true,
  });
  findings.push({
    name: "explicit_intent_exact_consent_decline_without_autoaccept",
    status: "passed",
  });
  admissionChanged = true;
  await page
    .getByRole("button", {
      name: "Actualiser les accès",
    })
    .waitFor();
  assert.equal(readmissions, 0);
  await page
    .getByRole("button", {
      name: "Actualiser les accès",
    })
    .click();
  await page
    .getByRole("button", { name: "Actualiser les accès", exact: true })
    .waitFor({ state: "hidden" });
  assert.equal(readmissions, 1);
  assert.equal(decisions, 1);
  findings.push({
    name: "explicit_readmission_new_binding_without_old_consent_reuse",
    status: "passed",
  });
  currentUser = "fixture-user-b";
  currentName = "Alex";
  await page
    .getByTestId("composer-editor")
    .fill("Brouillon privé du premier compte");
  await page
    .getByRole("button", { name: "Actualiser les disponibilités", exact: true })
    .click();
  await page.getByRole("region", { name: "Accueil", exact: true }).waitFor();
  await page
    .locator(".sidebar-footer")
    .getByText("Alex", { exact: false })
    .waitFor();
  assert.equal(
    await page.getByText("Une jointure fournisseur exige aussi", { exact: false }).count(),
    0,
  );
  assert.equal(
    await page
      .getByText("Brouillon privé du premier compte", { exact: true })
      .count(),
    0,
  );
  findings.push({
    name: "identity_switch_clears_private_conversation_draft_and_pending_state",
    status: "passed",
  });
  assert.deepEqual(errors, []);
  authenticated = false;
  await page.reload();
  await page
    .getByRole("button", { name: "Se connecter avec mon compte entreprise" })
    .waitFor();
  assert.equal(
    await page
      .getByText("Une jointure fournisseur exige aussi", { exact: false })
      .count(),
    0,
  );
  findings.push({
    name: "identity_expiry_no_previous_conversation_visible",
    status: "passed",
  });
  const narrow = await browser.newPage({
    viewport: { width: 390, height: 844 },
  });
  await narrow.goto(origin + "/console/");
  await narrow
    .getByRole("button", { name: "Se connecter avec mon compte entreprise" })
    .waitFor();
  assert.ok(
    await narrow.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  );
  findings.push({
    name: "small_viewport_no_horizontal_overflow",
    status: "passed",
  });
  await narrow.close();
  authenticated = true;
  reset();
  hasAccount = false;
  providerLoginDone = false;
  const onboarding = await browser.newPage();
  await onboarding.goto(origin + "/console/");
  await onboarding
    .getByRole("button", { name: "Nouvelle conversation", exact: true })
    .first()
    .click();
  assert.equal(
    await onboarding.getByLabel("Connexion", { exact: true }).isDisabled(),
    true,
  );
  await onboarding
    .getByRole("button", { name: "Connecter mon compte Codex", exact: true })
    .click();
  await onboarding.getByText("ABCD-1234", { exact: true }).waitFor();
  assert.equal(
    await onboarding
      .getByRole("button", { name: "Ouvrir la conversation" })
      .isEnabled(),
    false,
  );
  providerLoginDone = true;
  await onboarding
    .getByText("Compte connecté. Vous pouvez le sélectionner ci-dessus.", {
      exact: true,
    })
    .waitFor({ state: "attached" });
  await onboarding
    .getByRole("button", { name: "Ouvrir la conversation" })
    .click();
  await onboarding.getByTestId("composer-editor").waitFor();
  findings.push({
    name: "fresh_provider_device_flow_metadata_without_tokens_or_model",
    status: "passed",
  });
  await onboarding
    .getByRole("button", { name: "Nouvelle conversation", exact: true })
    .first()
    .click();
  await onboarding.getByText("Comptes IA personnels", { exact: true }).click();
  await onboarding
    .getByRole("button", { name: "Déconnecter ce compte IA", exact: true })
    .click();
  await onboarding
    .getByText("Aucune connexion autorisée n’est disponible pour cet espace.", {
      exact: true,
    })
    .waitFor();
  assert.equal(
    await onboarding.getByLabel("Connexion", { exact: true }).isDisabled(),
    true,
  );
  findings.push({
    name: "provider_logout_confirms_canonical_signed_out_and_refreshes_private_accounts",
    status: "passed",
  });
  await onboarding.close();
  if (process.env.HARNESS_ELECTRON_QUALIFICATION === "1") {
    authenticated = true;
    reset();
    const temporary = await mkdtemp(path.join(os.tmpdir(), "harness-desktop-"));
    const profile = path.join(temporary, "profile.json");
    await writeFile(
      profile,
      JSON.stringify({ server_url: origin, external_link_origins: [] }),
    );
    let desktop;
    const env: Record<string, string> = {
      HARNESS_DESKTOP_PROFILE: profile,
      HARNESS_ALLOW_LOCAL_BACKEND: "1",
      HARNESS_DESKTOP_QUALIFICATION: "1",
      HOME: os.homedir(),
      XDG_CONFIG_HOME: path.join(temporary, "config"),
      XDG_DATA_HOME: path.join(temporary, "data"),
    };
    for (const k of [
      "PATH",
      "DISPLAY",
      "XAUTHORITY",
      "WAYLAND_DISPLAY",
      "XDG_RUNTIME_DIR",
      "DBUS_SESSION_BUS_ADDRESS",
    ])
      if (process.env[k]) env[k] = process.env[k]!;
    let processHandle: import("node:child_process").ChildProcess | undefined,
      cdp: Awaited<ReturnType<typeof chromium.connectOverCDP>> | undefined;
    try {
      const { spawn } = await import("node:child_process");
      processHandle = spawn(
        process.env.HARNESS_ELECTRON_BINARY ??
          path.join(root, "node_modules/electron/dist/electron"),
        [
          path.join(buildRoot, "desktop"),
          "--inspect=0",
          "--remote-debugging-port=0",
        ],
        { env, stdio: ["ignore", "pipe", "pipe"] },
      );
      let stderr = "";
      let browserURL = "",
        nodeURL = "";
      processHandle.stderr?.on("data", (chunk) => {
        stderr += String(chunk);
        browserURL =
          stderr.match(/DevTools listening on (ws:\/\/[^\s]+)/)?.[1] ??
          browserURL;
        nodeURL =
          stderr.match(/Debugger listening on (ws:\/\/[^\s]+)/)?.[1] ?? nodeURL;
      });
      const deadline = Date.now() + 15000;
      while (
        !browserURL &&
        Date.now() < deadline &&
        processHandle.exitCode === null
      )
        await new Promise((r) => setTimeout(r, 100));
      if (!browserURL)
        throw new Error(
          "Native Electron did not start with its sandbox enabled: " +
            stderr.slice(-3000),
        );
      cdp = await chromium.connectOverCDP(browserURL);
      let window = cdp.contexts()[0]?.pages()[0];
      for (let i = 0; !window && i < 100; i++) {
        await new Promise((r) => setTimeout(r, 100));
        window = cdp.contexts()[0]?.pages()[0];
      }
      if (!window)
        throw new Error(
          "Native desktop window unavailable: " + stderr.slice(-1000),
        );
      await window.getByRole("heading", { name: /Data Explorer/ }).waitFor();
      if (!nodeURL)
        throw new Error("Native Node inspector unavailable for qualification");
      const policy = await new Promise<unknown>((resolve, reject) => {
        const ws = new WebSocket(nodeURL);
        const timer = setTimeout(() => {
          ws.close();
          reject(new Error("Native policy inspection timed out"));
        }, 5000);
        ws.addEventListener("open", () =>
          ws.send(
            JSON.stringify({
              id: 1,
              method: "Runtime.evaluate",
              params: {
                expression:
                  "(()=>{const e=process.mainModule.require('electron');const p=e.BrowserWindow.getAllWindows()[0].webContents.getLastWebPreferences();return {sandbox:p.sandbox,nodeIntegration:p.nodeIntegration,contextIsolation:p.contextIsolation,webviewTag:p.webviewTag};})()",
                returnByValue: true,
              },
            }),
          ),
        );
        ws.addEventListener("message", (e) => {
          const result = JSON.parse(String(e.data));
          if (result.id !== 1) return;
          clearTimeout(timer);
          ws.close();
          if (result.result?.exceptionDetails)
            reject(new Error("Native policy inspection failed"));
          else resolve(result.result?.result?.value);
        });
        ws.addEventListener("error", reject);
      });
      assert.deepEqual(policy, {
        sandbox: true,
        nodeIntegration: false,
        contextIsolation: true,
        webviewTag: false,
      });
      assert.equal(
        await window.evaluate(
          () => typeof (globalThis as unknown as { require?: unknown }).require,
        ),
        "undefined",
      );
      assert.equal(
        await window.evaluate(() =>
          Object.keys(
            (globalThis as unknown as { harnessDesktop: object })
              .harnessDesktop,
          )
            .sort()
            .join(","),
        ),
        "login,openExternal,version",
      );
      const result = await window.evaluate(async () => {
        try {
          await (
            globalThis as unknown as {
              harnessDesktop: { openExternal(url: string): Promise<void> };
            }
          ).harnessDesktop.openExternal("file:///etc/passwd");
          return false;
        } catch {
          return true;
        }
      });
      assert.equal(result, true);
      await window.screenshot({ path: path.join(artifacts, "desktop.png") });
      findings.push({
        name: "electron_sandbox_ipc_window",
        status: "passed",
      });
    } finally {
      await cdp?.close();
      if (processHandle && processHandle.exitCode === null) {
        await new Promise<void>((resolve) => {
          const process = processHandle!;
          const timer = setTimeout(() => process.kill("SIGKILL"), 3000);
          process.once("close", () => {
            clearTimeout(timer);
            resolve();
          });
          process.kill("SIGTERM");
        });
      }
      await rm(temporary, {
        recursive: true,
        force: true,
        maxRetries: 5,
        retryDelay: 150,
      });
    }
  }
  await writeFile(
    path.join(artifacts, "frontend-qualification.json"),
    JSON.stringify(
      {
        schema_version: 1,
        product_version: productVersion,
        scope: "built_renderer_and_deterministic_server_fixture",
        no_real_provider_or_source: true,
        request_count: requestCount,
        checks: findings,
      },
      null,
      2,
    ) + "\n",
  );
  console.log(JSON.stringify({ checks: findings }, null, 2));
} finally {
  await browser?.close();
  await new Promise<void>((resolve) => server.close(() => resolve()));
}
