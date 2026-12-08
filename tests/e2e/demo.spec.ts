/** Explicit local-demo identity; deterministic fixtures, no provider or source calls. */
import { chromium } from "../../apps/console/node_modules/playwright/index.mjs";
import http from "node:http";
import { readFile, mkdir, writeFile, rm } from "node:fs/promises";
import path from "node:path";
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";

const consoleRoot = path.resolve(
  path.dirname(fileURLToPath(import.meta.url)),
  "../../apps/console",
);
const root = path.resolve(process.env.HARNESS_PRODUCT_BUILD_DIR ?? path.join(consoleRoot, "dist"));
const { version: productVersion } = JSON.parse(
  await readFile(path.join(consoleRoot, "package.json"), "utf8"),
);
const artifacts=path.resolve(root,"qualification/demo");
await mkdir(artifacts,{recursive:true});
await rm(path.join(artifacts,"demo-frontend.json"),{force:true});
let loginCalls = 0;
let providerCalls = 0;
const server = http.createServer(async (req, res) => {
  const url = new URL(req.url ?? "/", "http://127.0.0.1");
  const json = (value: unknown, code = 200) => {
    res.writeHead(code, { "Content-Type": "application/json" });
    res.end(JSON.stringify(value));
  };
  if (url.pathname === "/api/v1/status")
    return json({
      schema_version: 1,
      presentation_version:2,
      version: productVersion,
      status: "ready",
      deployment_mode: "private_local_demo",
      authentication: {
        mode: "local",
        configured: true,
        login_url: "/auth/local/login",
      },
      providers: [
        { id: "codex", status: "private_local_demo" },
        { id: "claude", status: "disabled" },
      ],
    });
  if (url.pathname === "/auth/local/login" && req.method === "POST") {
    loginCalls++;
    let body = "";
    for await (const chunk of req) body += chunk;
    const credentials = JSON.parse(body);
    if (credentials.username !== "demo" || credentials.password !== "1234")
      return json({ detail: { code: "invalid_credentials", message: "Identifiant ou mot de passe incorrect." } }, 401);
    assert.equal(
      req.headers.origin,
      `http://127.0.0.1:${(server.address() as { port: number }).port}`,
    );
    res.setHeader(
      "Set-Cookie",
      "qualification_demo=explicit; HttpOnly; SameSite=Strict; Path=/",
    );
    return json({ status: "connected" });
  }
  if (url.pathname === "/api/v1/me")
    return req.headers.cookie?.includes("qualification_demo=explicit")
      ? json({
          user_id: "demo-fixture",
          display_name: "Démo locale",
          identity_mode: "local",
          workspaces: [{ id: "demo", label: "Démonstration" }],
          accounts: [],
        })
      : json({ detail: { code: "authentication_required" } }, 401);
  if (url.pathname === "/api/v1/sessions") return json({ sessions: [] });
  if(url.pathname==="/api/v1/model-catalog")return json({presentation_version:2,catalog_revision:"fixture-v2",instances:[],defaults:null});
  if (
    url.pathname === "/api/v1/providers/codex/login" &&
    req.method === "POST"
  ) {
    providerCalls++;
    return json({ detail: { code: "provider_login_unavailable" } }, 503);
  }
  if (url.pathname.startsWith("/console/")) {
    const name = decodeURIComponent(
      url.pathname.slice("/console/".length) || "index.html",
    );
    const file = path.resolve(root, "web", name);
    if (!file.startsWith(path.join(root, "web") + path.sep))
      return json({}, 403);
    try {
      res.writeHead(200, {
        "Content-Type": name.endsWith(".js")
          ? "application/javascript"
          : name.endsWith(".css")
            ? "text/css"
            : name.endsWith(".woff2") ? "font/woff2"
            : "text/html",
      });
      return res.end(await readFile(file));
    } catch {
      return json({}, 404);
    }
  }
  return json({}, 404);
});
await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
const browser = await chromium.launch({
  headless: true,
  ...(process.env.HARNESS_TEST_CHROMIUM
    ? { executablePath: process.env.HARNESS_TEST_CHROMIUM }
    : {}),
});
const checks: { name: string; status: string }[] = [];
try {
  const page = await browser.newPage({
    viewport: { width: 1280, height: 860 },
  });
  await page.goto(
    `http://127.0.0.1:${(server.address() as { port: number }).port}/console/`,
  );
  await page
    .getByRole("button", { name: "Se connecter", exact: true })
    .waitFor();
  assert.equal(loginCalls, 0);
  assert.equal(providerCalls, 0);
  await page
    .getByLabel("Mode de déploiement", { exact: true })
    .waitFor();
  assert.equal(
    await page
      .getByText("La connexion entreprise doit être configurée", {
        exact: false,
      })
      .count(),
    0,
  );
  checks.push({
    name: "explicit_local_mode_banner_without_enterprise_sso_or_automatic_login",
    status: "passed",
  });
  await page.getByLabel("Identifiant", { exact: true }).fill("demo");
  await page.getByLabel("Mot de passe", { exact: true }).fill("1234");
  await page
    .getByRole("button", { name: "Se connecter", exact: true })
    .click();
  await page
    .getByRole("region", { name: "Accueil", exact: true })
    .waitFor();
  assert.equal(loginCalls, 1);
  await page
    .getByRole("button", { name: "Menu utilisateur : Démo locale", exact: true })
    .waitFor();
  assert.equal(providerCalls, 0);
  checks.push({
    name: "explicit_demo_cookie_identity_does_not_imply_provider_connection",
    status: "passed",
  });
  await page
    .getByRole("button", { name: "Nouvelle conversation", exact: true })
    .first()
    .click();
  const codex = page.getByRole("button", {
    name: "Connecter mon compte Codex",
    exact: true,
  });
  assert.equal(await codex.isEnabled(), true);
  assert.equal(
    await page
      .getByRole("button", { name: "Connecter mon compte Claude", exact: true })
      .isEnabled(),
    false,
  );
  await codex.click();
  await page.getByRole("alert").waitFor();
  assert.equal(providerCalls, 1);
  checks.push({
    name: "private_demo_provider_button_requires_user_action_and_preserves_backend_failure",
    status: "passed",
  });
  await page.screenshot({ path: path.join(artifacts, "demo-fixture.png") });
} finally {
  await browser.close();
  await new Promise<void>((resolve) => server.close(() => resolve()));
}
await writeFile(
  path.join(artifacts, "demo-frontend.json"),
  JSON.stringify(
    {
      schema_version: 1,
      product_version: productVersion,
      scope: "built_private_local_demo_renderer_deterministic_fixtures",
      browser_version: browser.version(),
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
