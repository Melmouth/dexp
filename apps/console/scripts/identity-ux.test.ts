/** Account isolation against deterministic HTTP fixtures; no source or model access. */
import assert from "node:assert/strict";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { readFile, mkdir, writeFile } from "node:fs/promises";
import { chromium, type Page } from "playwright";

const consoleRoot = fileURLToPath(new URL("..", import.meta.url));
const web = path.resolve(
  process.env.HARNESS_UX_WEB ?? path.join(consoleRoot, "dist/web"),
);
const output = path.resolve(
  process.env.HARNESS_IDENTITY_UX_OUTPUT ??
    path.join(consoleRoot, "dist/qualification/identity"),
);
await mkdir(output, { recursive: true });
type User = {
  user_id: string;
  username: string;
  display_name: string;
  status: string;
  password: string;
  password_change_required: boolean;
  role: string;
  revision: number;
};
const users: User[] = ["admin", "alice", "bob", "viewer", "steward"].map(
  (name) => ({
    user_id: name,
    username: name,
    display_name: name,
    status: "active",
    password: "1234",
    password_change_required: false,
    role: name,
    revision: 1,
  }),
);
let mode = "local",
  loginCalls = 0,
  providerCalls = 0,
  revision = 11;
let conflictNextIdentityUpdate = true;
let delayList = false;
let heldList: { response: http.ServerResponse; user: User } | undefined;
let delayLogout = false;
let heldLogout: http.ServerResponse | undefined;
let identityReadsDuringLogout = 0;
let identityReads = 0;
const streams = new Map<http.ServerResponse, string>();
const failures: string[] = [];
const catalogReads: string[] = [];
const session = (user: User) => ({
  id: `${user.user_id}-private`,
  binding_id: `${user.user_id}-binding`,
  title: `Conversation privée ${user.user_id}`,
  workspace_id: "business",
  provider: "codex",
  account_id: user.user_id,
  user_id: user.user_id,
  status: "active",
  created_at: 1,
  access: { access: "owner", can_execute: user.role !== "viewer" },
  selection: {
    provider_instance_id: "native",
    model_id: "fixture",
    model_options: {},
    catalog_revision: "fixture",
  },
});
const publicUser = ({ password: _password, role: _role, ...user }: User) => ({
  ...user,
  authentication_method: "local",
  credential_admin: user.user_id === "admin",
});
const permissions = (user: User) =>
  user.role === "viewer"
    ? ["conversation.read", "document.read", "knowledge.read"]
    : [
        "conversation.read",
        "conversation.execute",
        "conversation.rename",
        "conversation.delete",
        "connection.use",
        "document.read",
        ...(user.role === "steward" ? ["knowledge.certify"] : []),
      ];
const identityState = () => ({
  mode,
  can_manage_credentials: true,
  revision,
  users: users.map(publicUser),
});
const adminState = () => ({
  revision,
  actions: { manage_profiles: false, create_workspace: false },
  permissions: [],
  profiles: [
    {
      id: "user",
      label: "Utilisateur",
      permissions: ["conversation.execute"],
      system: true,
      revision,
      can_manage: false,
    },
  ],
  users: users.map((user) => ({
    id: user.user_id,
    display_name: user.display_name,
    status: user.status,
    assignments: [],
  })),
  workspaces: [
    {
      id: "business",
      label: "Espace métier",
      sources: ["source-a"],
      connections: ["native"],
      managed: true,
      status: "active",
      revision,
      actions: {
        manage_members: true,
        manage_workspace: false,
        manage_policy: false,
        manage_verification: false,
      },
    },
  ],
  policies: [],
  verification_profiles: [],
  source_catalog: [{ id: "source-a", label: "Source A" }],
  connection_catalog: [
    {
      id: "native",
      label: "Compte IA personnel",
      provider: "codex",
      mode: "native_subscription",
    },
  ],
});
const artifactId = "a".repeat(32);
const artifact = {
  id: artifactId,
  name: "Secret Alice.md",
  path: "output/Secret Alice.md",
  path_version: 1,
  bytes: 20,
  task_id: "task-alice",
  media_type: "text/markdown",
  url: `/api/v1/artifacts/${artifactId}/content`,
};
const server = http.createServer(async (req, res) => {
  try {
    const url = new URL(req.url ?? "/", "http://localhost");
    const json = (value: unknown, code = 200) => {
      res.writeHead(code, { "Content-Type": "application/json" });
      res.end(JSON.stringify(value));
    };
    const error = (code: string, status = 403) =>
      json(
        {
          detail: {
            code,
            message:
              code === "invalid_credentials"
                ? "Identifiant ou mot de passe incorrect."
                : code,
          },
        },
        status,
      );
    const body = async () => {
      let value = "";
      for await (const chunk of req) value += chunk;
      return JSON.parse(value || "{}");
    };
    const cookie = /(?:^|;\s*)identity_fixture=([^;]+)/.exec(
      req.headers.cookie ?? "",
    )?.[1];
    const user = users.find(
      (user) => user.user_id === cookie && user.status === "active",
    );
    if (url.pathname === "/api/v1/status")
      return json({
        schema_version: 1,
        presentation_version: 2,
        version: "fixture",
        status: "ready",
        authentication: { mode, configured: true, login_url: "/auth/login" },
        providers: [{ id: "codex", status: "ready" }],
      });
    if (url.pathname === "/auth/local/login") {
      loginCalls++;
      const input = await body();
      const account = users.find(
        (account) =>
          account.username === input.username &&
          account.password === input.password &&
          account.status === "active",
      );
      if (!account) return error("invalid_credentials", 401);
      res.setHeader(
        "Set-Cookie",
        `identity_fixture=${account.user_id}; HttpOnly; SameSite=Strict; Path=/`,
      );
      return json({
        status: "connected",
        password_change_required: account.password_change_required,
      });
    }
    if (url.pathname === "/auth/logout") {
      if (delayLogout) {
        delayLogout = false;
        heldLogout = res;
        return;
      }
      res.setHeader("Set-Cookie", "identity_fixture=; Max-Age=0; Path=/");
      return json({ status: "signed_out" });
    }
    if (url.pathname.startsWith("/api/v1/")) {
      if (!user) return error("authentication_required", 401);
      if (
        req.headers["x-harness-actor"] &&
        req.headers["x-harness-actor"] !== user.user_id
      )
        return error("identity_changed", 401);
      if (
        req.headers["x-harness-tenant"] &&
        req.headers["x-harness-tenant"] !== "fixture-tenant"
      )
        return error("identity_changed", 401);
      if (url.pathname === "/api/v1/me") {
        identityReads++;
        if (heldLogout) identityReadsDuringLogout++;
        return json({
          ...publicUser(user),
          tenant_id: "fixture-tenant",
          can_admin: user.role === "admin",
          workspaces: [
            {
              id: "business",
              label: "Espace métier",
              role: user.role === "viewer" ? "viewer" : "analyst",
              permissions: permissions(user),
            },
          ],
          accounts: [
            {
              account_id: user.user_id,
              provider: "codex",
              status: "connected",
            },
          ],
        });
      }
      if (url.pathname === "/api/v1/me/password") {
        const input = await body();
        if (
          input.current_password !== user.password ||
          input.new_password.length < 12
        )
          return error("invalid_password", 400);
        user.password = input.new_password;
        user.password_change_required = false;
        res.setHeader("Set-Cookie", "identity_fixture=; Max-Age=0; Path=/");
        return json({ status: "changed" });
      }
      if (user.password_change_required)
        return error("password_change_required");
      if (url.pathname === "/api/v1/sessions") {
        if (delayList && user.user_id === "alice") {
          heldList = { response: res, user };
          delayList = false;
          return;
        }
        return json({ sessions: [session(user)] });
      }
      if (url.pathname === "/api/v1/model-catalog") {
        catalogReads.push(user.user_id);
        if (user.role === "viewer") return error("permission_denied");
        return json({
          presentation_version: 2,
          catalog_revision: "fixture",
          defaults: session(user).selection,
          instances: [
            {
              id: "native",
              driver_kind: "codex",
              label: "Compte personnel",
              connection_mode: "native_subscription",
              billing_mode: "subscription",
              status: "ready",
              models: [
                {
                  id: "fixture",
                  label: "Fixture",
                  qualified: true,
                  options: [],
                },
              ],
            },
          ],
        });
      }
      if (url.pathname.includes("/providers/")) {
        providerCalls++;
        return error("provider_not_called", 503);
      }
      if (url.pathname.endsWith("/inbox"))
        return json({
          workspace_id: "business",
          pending_count: 0,
          notifications: [],
        });
      if (url.pathname === "/api/v1/document-formats")
        return json({ formats: [] });
      if (url.pathname.startsWith("/api/v1/admin/")) {
        if (user.role !== "admin") return error("admin_denied");
        if (url.pathname === "/api/v1/admin/state") return json(adminState());
        if (url.pathname === "/api/v1/admin/users/lookup") {
          assert.equal(url.searchParams.get("workspace_id"), "business");
          const target = users.find(
            (account) => account.username === url.searchParams.get("query"),
          );
          return target
            ? json({
                id: target.user_id,
                display_name: target.display_name,
                status: target.status,
                assignments: [],
              })
            : error("identity_not_found", 404);
        }
        if (url.pathname === "/api/v1/admin/identities" && req.method === "GET")
          return json(identityState());
        if (
          url.pathname === "/api/v1/admin/identities" &&
          req.method === "POST"
        ) {
          const input = await body();
          assert.equal(input.expected_revision, revision);
          assert.ok(input.idempotency_key);
          users.push({
            user_id: input.username,
            username: input.username,
            display_name: input.display_name,
            password: input.password,
            password_change_required: input.force_change,
            status: "active",
            role: "user",
            revision: 1,
          });
          revision++;
          return json(publicUser(users[users.length - 1]!), 201);
        }
        const target =
          /^\/api\/v1\/admin\/identities\/([^/]+)(\/password)?$/.exec(
            url.pathname,
          );
        if (target) {
          const input = await body();
          assert.ok(input.idempotency_key);
          const account = users.find(
            (account) => account.user_id === target[1],
          );
          if (!account) return error("identity_not_found", 404);
          if (conflictNextIdentityUpdate) {
            conflictNextIdentityUpdate = false;
            account.revision++;
            revision++;
          }
          if (input.expected_revision !== account.revision)
            return error("identity_revision_conflict", 409);
          if (target[2]) {
            account.password = input.password;
            account.password_change_required = input.force_change;
          } else {
            account.username = input.username;
            account.display_name = input.display_name;
            account.status = input.enabled ? "active" : "suspended";
          }
          revision++;
          account.revision++;
          return json(publicUser(account));
        }
        return error("permission_denied");
      }
      if (url.pathname.startsWith("/api/v1/artifacts/")) {
        if (user.user_id !== "alice") return error("artifact_not_found", 404);
        res.writeHead(200, {
          "Content-Type": "text/markdown",
          "Content-Disposition": 'attachment; filename="Secret Alice.md"',
        });
        res.end("Document privé Alice");
        return;
      }
      const matched = /^\/api\/v1\/sessions\/([^/]+)\/(.+)$/.exec(url.pathname);
      if (matched) {
        if (matched[1] !== session(user).id)
          return error("session_not_found", 404);
        if (matched[2] === "documents")
          return json({ documents: [], outputs: [], next_offset: null });
        if (matched[2] === "artifacts")
          return json({
            artifacts: user.user_id === "alice" ? [artifact] : [],
          });
        if (matched[2] === "history")
          return json({
            presentation_version: 2,
            snapshot_sequence: 1,
            has_more: false,
            next_cursor: null,
            items: [
              {
                kind: "message",
                id: `message-${user.user_id}`,
                role: "assistant",
                channel: "final",
                task_id: `task-${user.user_id}`,
                text: `Message confidentiel ${user.user_id}`,
                complete: true,
                first_sequence: 1,
                last_sequence: 1,
              },
            ],
          });
        if (matched[2] === "stream") {
          res.writeHead(200, { "Content-Type": "text/event-stream" });
          res.write(": connected\n\n");
          streams.set(res, user.user_id);
          res.on("close", () => streams.delete(res));
          return;
        }
      }
      return error("not_found", 404);
    }
    if (url.pathname.startsWith("/console/")) {
      const filename = decodeURIComponent(
        url.pathname.slice("/console/".length) || "index.html",
      );
      const file = path.resolve(web, filename);
      if (!file.startsWith(web + path.sep)) return error("not_found", 404);
      res.writeHead(200, {
        "Content-Type": filename.endsWith(".js")
          ? "application/javascript"
          : filename.endsWith(".css")
            ? "text/css"
            : filename.endsWith(".svg")
              ? "image/svg+xml"
              : filename.endsWith(".woff2")
                ? "font/woff2"
                : "text/html",
      });
      res.end(await readFile(file));
      return;
    }
    return error("not_found", 404);
  } catch (error) {
    failures.push(String(error));
    if (!res.headersSent) res.writeHead(500);
    res.end();
  }
});
await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
const origin = `http://127.0.0.1:${(server.address() as { port: number }).port}`;
const browser = await chromium.launch({
  headless: true,
  ...(process.env.HARNESS_TEST_CHROMIUM
    ? { executablePath: process.env.HARNESS_TEST_CHROMIUM }
    : {}),
});
const context = await browser.newContext({
  viewport: { width: 1280, height: 900 },
});
const page = await context.newPage();
page.on("pageerror", (error) => failures.push(error.message));
const checks: string[] = [];
async function login(page: Page, username: string, password = "1234") {
  await page.getByLabel("Identifiant", { exact: true }).fill(username);
  await page.getByLabel("Mot de passe", { exact: true }).fill(password);
  await page.getByRole("button", { name: "Se connecter", exact: true }).click();
}
async function logout(page: Page) {
  await page.getByRole("button", { name: /Menu utilisateur/ }).click();
  await page
    .getByRole("menuitem", { name: "Se déconnecter", exact: true })
    .click();
  await page
    .getByRole("button", { name: "Se connecter", exact: true })
    .waitFor();
}
try {
  await page.goto(`${origin}/console/`);
  await page.getByLabel("Identifiant", { exact: true }).waitFor();
  assert.equal(loginCalls, 0);
  assert.equal(await page.getByLabel("Identité de démonstration").count(), 0);
  await login(page, "alice", "wrong");
  await page
    .getByText("Identifiant ou mot de passe incorrect.", { exact: true })
    .waitFor();
  assert.equal(await page.locator("button.session").count(), 0);
  await login(page, "alice");
  await page
    .locator("button.session")
    .filter({ hasText: "Conversation privée alice" })
    .click();
  await page.getByText("Message confidentiel alice", { exact: true }).waitFor();
  await page
    .getByRole("link", { name: "Secret Alice.md", exact: false })
    .waitFor();
  await page.getByTestId("composer-editor").fill("Brouillon privé Alice");
  checks.push(
    "explicit_local_login_and_failed_credentials_hide_all_private_content",
  );

  // The old cookie remains valid until the logout response arrives. A focus
  // refresh must not restore its identity or offer another login in that gap.
  delayLogout = true;
  const loginsBeforeLogout = loginCalls;
  await page.getByRole("button", { name: /Menu utilisateur/ }).click();
  await page
    .getByRole("menuitem", { name: "Se déconnecter", exact: true })
    .click();
  for (let attempt = 0; !heldLogout && attempt < 50; attempt++)
    await new Promise((resolve) => setTimeout(resolve, 10));
  assert.ok(heldLogout, "logout must remain pending before focus changes");
  await page.evaluate(() => window.dispatchEvent(new Event("focus")));
  await page.evaluate(() => {
    const peer = new BroadcastChannel("harness-product-identity-v1");
    peer.postMessage({ type: "identity-invalidated", version: 1 });
    peer.close();
  });
  await page.waitForTimeout(150);
  assert.equal(
    identityReadsDuringLogout,
    0,
    "focus must not read the old cookie during logout",
  );
  assert.equal(await page.locator("button.session").count(), 0);
  assert.equal(
    await page.getByText("Message confidentiel alice", { exact: true }).count(),
    0,
  );
  assert.equal(
    await page
      .getByRole("link", { name: "Secret Alice.md", exact: false })
      .count(),
    0,
  );
  const pendingLogin = page.getByRole("button", {
    name: "Se connecter",
    exact: true,
  });
  if (await pendingLogin.count())
    assert.equal(
      await pendingLogin.isDisabled(),
      true,
      "a new login cannot start before cookie removal",
    );
  assert.equal(loginCalls, loginsBeforeLogout);
  assert.equal(
    heldLogout.destroyed,
    false,
    "focus must not abort the pending logout request",
  );
  const completedLogout = heldLogout;
  heldLogout = undefined;
  completedLogout.writeHead(200, {
    "Content-Type": "application/json",
    "Set-Cookie": "identity_fixture=; Max-Age=0; Path=/",
  });
  completedLogout.end(JSON.stringify({ status: "signed_out" }));
  await page
    .getByRole("button", { name: "Se connecter", exact: true })
    .waitFor();
  assert.equal(await page.locator("button.session").count(), 0);
  await login(page, "alice");
  await page
    .locator("button.session")
    .filter({ hasText: "Conversation privée alice" })
    .click();
  await page.getByText("Message confidentiel alice", { exact: true }).waitFor();
  await page.getByTestId("composer-editor").fill("Brouillon privé Alice");
  checks.push(
    "pending_logout_blocks_focus_restore_and_new_login_until_cookie_removal",
  );

  delayLogout = true;
  await page.getByRole("button", { name: /Menu utilisateur/ }).click();
  await page
    .getByRole("menuitem", { name: "Se déconnecter", exact: true })
    .click();
  for (let attempt = 0; !heldLogout && attempt < 50; attempt++)
    await new Promise((resolve) => setTimeout(resolve, 10));
  assert.ok(heldLogout);
  const failedLogout = heldLogout;
  heldLogout = undefined;
  failedLogout.writeHead(503, { "Content-Type": "application/json" });
  failedLogout.end(
    JSON.stringify({
      detail: { code: "service_unavailable", message: "Fixture logout failed" },
    }),
  );
  await page
    .getByText("La déconnexion n’a pas été confirmée.", { exact: true })
    .waitFor();
  const readsBeforeFailedFocus = identityReads;
  const loginsBeforeFailedFocus = loginCalls;
  assert.ok(
    (await context.cookies()).some(
      (cookie) =>
        cookie.name === "identity_fixture" && cookie.value === "alice",
    ),
  );
  await page.evaluate(() => {
    window.dispatchEvent(new Event("focus"));
    const peer = new BroadcastChannel("harness-product-identity-v1");
    peer.postMessage({ type: "identity-invalidated", version: 1 });
    peer.close();
  });
  await page.waitForTimeout(150);
  assert.equal(
    identityReads,
    readsBeforeFailedFocus,
    "failed logout must not restore its still-valid cookie",
  );
  assert.equal(loginCalls, loginsBeforeFailedFocus);
  assert.equal(await page.locator("button.session").count(), 0);
  assert.equal(
    await page.getByText("Message confidentiel alice", { exact: true }).count(),
    0,
  );
  assert.equal(
    await page
      .getByRole("button", { name: "Se connecter", exact: true })
      .count(),
    0,
  );
  await page
    .getByRole("button", { name: "Réessayer la déconnexion", exact: true })
    .click();
  await page
    .getByRole("button", { name: "Se connecter", exact: true })
    .waitFor();
  assert.equal(
    (await context.cookies()).some(
      (cookie) => cookie.name === "identity_fixture",
    ),
    false,
  );
  await login(page, "alice");
  await page
    .locator("button.session")
    .filter({ hasText: "Conversation privée alice" })
    .click();
  await page.getByText("Message confidentiel alice", { exact: true }).waitFor();
  await page.getByTestId("composer-editor").fill("Brouillon privé Alice");
  checks.push(
    "failed_logout_keeps_private_views_cleared_until_explicit_successful_retry",
  );

  const second = await context.newPage();
  await second.goto(`${origin}/console/`);
  await second.getByRole("region", { name: "Accueil", exact: true }).waitFor();
  delayList = true;
  await page
    .getByRole("button", { name: "Actualiser les disponibilités" })
    .click();
  await page.waitForFunction(() =>
    document
      .querySelector('[aria-label="Actualiser les disponibilités"]')
      ?.hasAttribute("disabled"),
  );
  for (let attempt = 0; !heldList && attempt < 50; attempt++)
    await new Promise((resolve) => setTimeout(resolve, 10));
  assert.ok(
    heldList,
    "fixture request must be pending before the identity changes",
  );
  await logout(second);
  await page
    .getByRole("button", { name: "Se connecter", exact: true })
    .waitFor();
  assert.equal(
    await page.getByText("Message confidentiel alice", { exact: true }).count(),
    0,
  );
  assert.equal(
    await page
      .getByRole("link", { name: "Secret Alice.md", exact: false })
      .count(),
    0,
  );
  await login(second, "bob");
  await page
    .locator("button.session")
    .filter({ hasText: "Conversation privée bob" })
    .waitFor();
  if (!heldList.response.destroyed) {
    heldList.response.writeHead(200, { "Content-Type": "application/json" });
    heldList.response.end(
      JSON.stringify({ sessions: [session(heldList.user)] }),
    );
  }
  for (const [response, owner] of streams)
    if (owner === "alice" && !response.destroyed)
      response.write(
        'data: {"sequence":2,"session_id":"alice-private","type":"assistant.delta","payload":{"message_id":"late","text":"Late Alice secret"},"created_at":2}\n\n',
      );
  await page
    .locator("button.session")
    .filter({ hasText: "Conversation privée bob" })
    .click();
  await page.getByText("Message confidentiel bob", { exact: true }).waitFor();
  assert.equal(
    await page
      .locator("body")
      .innerText()
      .then((text) => /Alice|alice|Late Alice secret/.test(text)),
    false,
  );
  assert.equal(await page.getByTestId("composer-editor").textContent(), "");
  assert.equal(
    (await context.request.get(`${origin}${artifact.url}`)).status(),
    404,
  );
  checks.push(
    "two_tabs_clear_history_drafts_documents_and_late_requests_on_identity_change",
  );
  await second.close();

  await logout(page);
  await login(page, "viewer");
  await page
    .locator("button.session")
    .filter({ hasText: "Conversation privée viewer" })
    .click();
  await page
    .getByText("Message confidentiel viewer", { exact: true })
    .waitFor();
  assert.equal(
    await page.getByTestId("composer-editor").getAttribute("contenteditable"),
    "false",
  );
  assert.equal(
    await page
      .getByRole("button", { name: "Envoyer la question", exact: true })
      .isDisabled(),
    true,
  );
  assert.equal(
    await page
      .getByRole("button", { name: "Nouvelle conversation", exact: true })
      .count(),
    0,
  );
  assert.equal(catalogReads.includes("viewer"), false);
  checks.push("viewer_can_read_without_model_controls_or_catalog_access");

  await logout(page);
  await login(page, "steward");
  await page.getByRole("region", { name: "Accueil", exact: true }).waitFor();
  assert.equal(
    await page.getByRole("button", { name: /Administration/ }).count(),
    0,
  );
  assert.equal(
    (await page
      .getByRole("button", { name: "Nouvelle conversation", exact: true })
      .count()) > 0,
    true,
  );
  checks.push("steward_keeps_user_actions_without_administration");

  await logout(page);
  await login(page, "admin");
  await page.getByRole("button", { name: /Administration/ }).click();
  await page
    .getByRole("button", { name: "Créer un compte local", exact: true })
    .waitFor();
  assert.equal(
    await page.getByRole("combobox", { name: /^Espace/ }).inputValue(),
    "business",
  );
  await page
    .getByRole("tab", { name: "Profils et droits", exact: true })
    .click();
  assert.equal(
    await page
      .getByRole("button", { name: "Nouveau profil", exact: true })
      .isDisabled(),
    true,
  );
  await page.getByRole("tab", { name: "Espaces", exact: true }).click();
  assert.equal(
    await page
      .getByRole("button", { name: "Nouvel espace", exact: true })
      .isDisabled(),
    true,
  );
  await page
    .getByRole("tab", { name: "Comptes Data Explorer", exact: true })
    .click();
  await page
    .getByLabel("Identifiant de connexion exact", { exact: true })
    .fill("bob");
  await page
    .getByRole("button", { name: "Rechercher un compte", exact: true })
    .click();
  await page.getByRole("heading", { name: "bob", exact: true }).waitFor();
  checks.push("exact_account_lookup_prepares_an_explicit_workspace_assignment");
  await page
    .getByLabel("Identifiant de connexion", { exact: true })
    .fill("clara");
  await page
    .locator(".local-accounts")
    .getByLabel("Nom d’affichage", { exact: true })
    .fill("Clara");
  await page
    .getByLabel(/^Mot de passe temporaire/)
    .fill("temporary-fixture-123");
  await page
    .getByRole("button", { name: "Créer le compte", exact: true })
    .click();
  await page
    .locator(".record-list")
    .getByRole("button", { name: /Clara/ })
    .first()
    .waitFor();
  checks.push(
    "global_credentials_and_workspace_permissions_are_separate_and_current_space_is_retained",
  );

  const localAccounts = page.locator(".local-accounts");
  await localAccounts.getByRole("button", { name: /^alice/ }).click();
  await localAccounts
    .getByLabel("Identifiant de connexion", { exact: true })
    .fill("alice-renamed");
  await localAccounts
    .getByLabel("Nom d’affichage", { exact: true })
    .fill("Alice renommée");
  await localAccounts
    .getByRole("button", { name: "Enregistrer le compte", exact: true })
    .click();
  await localAccounts
    .getByText(/Les valeurs actuelles ont été rechargées/)
    .waitFor();
  assert.equal(
    await localAccounts
      .getByLabel("Identifiant de connexion", { exact: true })
      .inputValue(),
    "alice",
  );
  await localAccounts
    .getByLabel("Identifiant de connexion", { exact: true })
    .fill("alice-renamed");
  await localAccounts
    .getByLabel("Nom d’affichage", { exact: true })
    .fill("Alice renommée");
  await localAccounts
    .getByRole("button", { name: "Enregistrer le compte", exact: true })
    .click();
  await localAccounts.getByRole("button", { name: /^Alice renommée/ }).click();
  await localAccounts
    .getByLabel(/^Nouveau mot de passe temporaire/)
    .fill("reset-fixture-password");
  const resetReload = page.waitForResponse(
    (response) =>
      response.url().endsWith("/api/v1/admin/state") &&
      response.status() === 200,
  );
  await localAccounts
    .getByRole("button", { name: "Réinitialiser le mot de passe", exact: true })
    .click();
  await resetReload;
  await localAccounts.getByRole("button", { name: /^Alice renommée/ }).click();
  await localAccounts
    .getByRole("checkbox", {
      name: "Compte actif dans tous les espaces",
      exact: true,
    })
    .uncheck();
  await localAccounts
    .getByRole("button", { name: "Enregistrer le compte", exact: true })
    .click();
  await localAccounts
    .getByRole("button", { name: /Alice renommée.*Suspendu/ })
    .waitFor();
  assert.equal(
    users.find((user) => user.user_id === "alice")?.password,
    "reset-fixture-password",
  );
  checks.push(
    "administrator_can_rename_reset_and_suspend_local_accounts_without_changing_workspace_grants",
  );

  await logout(page);
  await login(page, "alice-renamed", "reset-fixture-password");
  await page
    .getByText("Identifiant ou mot de passe incorrect.", { exact: true })
    .waitFor();
  await login(page, "clara", "temporary-fixture-123");
  await page
    .getByText(
      "Choisissez un nouveau mot de passe pour accéder à votre espace.",
    )
    .waitFor();
  assert.equal(await page.locator("button.session").count(), 0);
  await page
    .getByLabel("Mot de passe actuel", { exact: true })
    .fill("temporary-fixture-123");
  await page
    .getByLabel(/^Nouveau mot de passe/)
    .fill("replacement-fixture-123");
  await page
    .getByLabel("Confirmer le nouveau mot de passe", { exact: true })
    .fill("replacement-fixture-123");
  await page
    .getByRole("button", { name: "Enregistrer et me reconnecter", exact: true })
    .click();
  await page
    .getByRole("button", { name: "Se connecter", exact: true })
    .waitFor();
  await login(page, "clara", "replacement-fixture-123");
  await page.getByRole("region", { name: "Accueil", exact: true }).waitFor();
  checks.push(
    "temporary_password_requires_change_and_new_authentication_before_access",
  );

  await logout(page);
  mode = "oidc";
  await page.reload();
  await page
    .getByRole("button", {
      name: "Se connecter avec mon compte entreprise",
      exact: true,
    })
    .waitFor();
  assert.equal(await page.locator('input[type="password"]').count(), 0);
  checks.push("enterprise_sso_does_not_request_a_local_password");
  assert.equal(providerCalls, 0);
  assert.deepEqual(failures, []);
  await writeFile(
    path.join(output, "identity-frontend.json"),
    JSON.stringify(
      {
        scope: "deterministic_http_fixtures",
        real_provider_account: false,
        checks,
      },
      null,
      2,
    ) + "\n",
  );
  console.log(
    JSON.stringify({ passed: checks.length, real_provider_account: false }),
  );
} catch (error) {
  await page.screenshot({
    path: path.join(output, "failure.png"),
    fullPage: true,
  });
  await writeFile(path.join(output, "failure.html"), await page.content());
  throw error;
} finally {
  await browser.close();
  server.closeAllConnections();
  await new Promise<void>((resolve) => server.close(() => resolve()));
}
