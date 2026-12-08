/** Real local backend/worker/renderer; provider is an explicit deterministic double. */
import { chromium } from "playwright";
import assert from "node:assert/strict";
import { readFile, writeFile, mkdir, readdir, rm } from "node:fs/promises";
import { createHash } from "node:crypto";
import path from "node:path";
const base = process.env.HARNESS_REAL_URL!;
const state = process.env.HARNESS_REAL_STATE!;
assert(base?.startsWith("http://127.0.0.1:"));
assert(state?.startsWith("/tmp/harness-runtime-"));
const out = path.resolve("dist/qualification/installed-runtime");
await mkdir(out, { recursive: true });
const repo = path.resolve("../..");
const atLaunch = JSON.parse(
  await readFile(path.join(state, "backend-code-at-launch.json"), "utf8"),
);
await writeFile(
  path.join(out, "backend-code-at-launch.json"),
  JSON.stringify(atLaunch, null, 2),
);
async function backendFiles(directory: string): Promise<string[]> {
  const files: string[] = [];
  for (const item of await readdir(directory, { withFileTypes: true })) {
    if (
      item.name === "__pycache__" ||
      item.name === "product_manifest.json" ||
      /\.(pyc|pyo)$/.test(item.name)
    )
      continue;
    const full = path.join(directory, item.name);
    if (item.isDirectory()) files.push(...(await backendFiles(full)));
    else if (item.isFile()) files.push(full);
  }
  return files;
}
async function verifyBackendTree() {
  const paths = [
    ...(await backendFiles(path.join(repo, "src/harness"))),
    path.join(repo, "tests/e2e/runtime_backend.py"),
  ];
  const files: Record<string, string> = {};
  for (const file of paths.sort())
    files[path.relative(repo, file).replaceAll(path.sep, "/")] = createHash(
      "sha256",
    )
      .update(await readFile(file))
      .digest("hex");
  const changed = [
    ...new Set([...Object.keys(atLaunch.files), ...Object.keys(files)]),
  ].filter((name) => atLaunch.files[name] !== files[name]);
  const treeSha256 = createHash("sha256")
    .update(JSON.stringify(files))
    .digest("hex");
  const result = {
    status: changed.length ? "changed" : "unchanged",
    launch_tree_sha256: atLaunch.tree_sha256,
    final_tree_sha256: treeSha256,
    file_count: Object.keys(files).length,
    changed,
  };
  await writeFile(
    path.join(out, "backend-code-at-end.json"),
    JSON.stringify(result, null, 2),
  );
  assert.deepEqual(
    changed,
    [],
    "Backend behavior changed during the real recipe",
  );
  assert.equal(treeSha256, atLaunch.tree_sha256);
  return result;
}
const browser = await chromium.launch({ headless: true });
const context = await browser.newContext({
  viewport: { width: 1440, height: 1000 },
});
const page = await context.newPage();
page.setDefaultTimeout(20000);
const errors: string[] = [];
page.on("pageerror", (e) => errors.push(e.message));
const checks: string[] = [];
const startedAt = new Date().toISOString();
const snapshot = async () => {
  await page.screenshot({
    path: path.join(out, "current.png"),
    fullPage: true,
  });
  await writeFile(
    path.join(out, "body.txt"),
    await page.locator("body").innerText(),
  );
};
async function login(username: string) {
  await page.getByLabel("Identifiant", { exact: true }).fill(username);
  await page.getByLabel("Mot de passe", { exact: true }).fill("1234");
  const posted = page.waitForResponse(
    (response) =>
      response.url().endsWith("/auth/local/login") &&
      response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Se connecter", exact: true }).click();
  const response = await posted;
  assert.equal(response.status(), 200, await response.text());
  await page.getByRole("region", { name: "Accueil", exact: true }).waitFor();
}
async function switchAccount(username: string) {
  await page.getByRole("button", { name: /Menu utilisateur/ }).click();
  const signedOut = page.waitForResponse(
    (response) =>
      response.url().endsWith("/auth/logout") &&
      response.request().method() === "POST",
  );
  await page
    .getByRole("menuitem", { name: "Se déconnecter", exact: true })
    .click();
  assert.equal((await signedOut).status(), 200);
  await page
    .getByRole("button", { name: "Se connecter", exact: true })
    .waitFor();
  await login(username);
}
try {
  await page.goto(base + "/console/");
  assert.equal(await page.getByLabel("Identité de démonstration").count(), 0);
  await login("admin");
  const meResponse = await context.request.get(base + "/api/v1/me");
  assert.equal(meResponse.status(), 200);
  const admin = await meResponse.json();
  assert.equal(admin.can_admin, true);
  await page.screenshot({
    path: path.join(out, "hub-admin.png"),
    fullPage: true,
  });
  checks.push("real_demo_login_admin");
  await page.getByRole("button", { name: "Admin", exact: true }).click();
  await page
    .getByRole("tab", { name: "Politiques et vérification", exact: true })
    .click();
  await page.getByLabel("Espace", { exact: true }).selectOption("business");
  await page
    .getByRole("textbox", { name: "Consultation", exact: true })
    .fill("*");
  await page
    .getByRole("textbox", { name: "Exploitation", exact: true })
    .fill("*");
  await page
    .getByRole("button", { name: "Enregistrer la politique", exact: true })
    .click();
  await page.getByText("Modification enregistrée.", { exact: true }).waitFor();
  checks.push("real_canonical_workspace_policy");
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
    .fill("local-fixture");
  const verificationProfilePosted = page.waitForResponse(
    (response) =>
      response.url().endsWith("/verification-profile") &&
      response.request().method() === "PUT",
  );
  await page
    .getByRole("button", {
      name: "Enregistrer le profil de vérification",
      exact: true,
    })
    .click();
  const verificationProfileResponse = await verificationProfilePosted;
  assert.equal(
    verificationProfileResponse.status(),
    200,
    await verificationProfileResponse.text(),
  );
  assert.equal(
    "account_id" in
      JSON.parse(verificationProfileResponse.request().postData()!),
    false,
  );
  await page.getByText("Modification enregistrée.", { exact: true }).waitFor();
  checks.push("real_native_verification_profile_uses_requesters_own_account");
  await page
    .getByRole("button", { name: "Nouvelle conversation", exact: true })
    .first()
    .click();
  await page
    .getByRole("button", { name: "Ouvrir la conversation", exact: true })
    .click();
  await page.getByTestId("composer-editor").waitFor();
  await page
    .getByTestId("composer-editor")
    .fill("Consulter le référentiel local de recette");
  await page
    .getByRole("button", { name: "Envoyer la question", exact: true })
    .click();
  await page
    .getByRole("link", { name: "Fournisseurs", exact: true })
    .first()
    .waitFor();
  const sessions = (
    await (await context.request.get(base + "/api/v1/sessions")).json()
  ).sessions;
  assert.equal(sessions.length, 1);
  const sid = sessions[0].id;
  checks.push("real_task_model_context_creates_proposal");
  await page.getByRole("button", { name: /1 propositions en attente/ }).click();
  await page
    .getByRole("button", {
      name: "Les montants du référentiel de recette sont exprimés hors taxes.",
      exact: true,
    })
    .click();
  await page.getByRole("button", { name: "Accepter", exact: true }).click();
  await page
    .getByRole("dialog", { name: /Fiche d/ })
    .waitFor({ state: "hidden" });
  await page.keyboard.press("Escape");
  await page.getByRole("dialog").waitFor({ state: "hidden" });
  await page.getByRole("button", { name: "KM", exact: true }).click();
  await page.getByRole("tab", { name: "À certifier", exact: true }).click();
  await page
    .getByRole("button", {
      name: "Les montants du référentiel de recette sont exprimés hors taxes.",
      exact: true,
    })
    .click();
  await page
    .getByRole("button", { name: "Certifier pour cet espace", exact: true })
    .click();
  await page.getByRole("dialog").waitFor({ state: "hidden" });
  checks.push("real_acceptance_then_steward_certification");
  await page
    .getByRole("tab", { name: "Certifiées dans cet espace", exact: true })
    .click();
  await page
    .getByRole("button", {
      name: "Les montants du référentiel de recette sont exprimés hors taxes.",
      exact: true,
    })
    .waitFor();
  await page
    .getByRole("button", {
      name: "Les montants du référentiel de recette sont exprimés hors taxes.",
      exact: true,
    })
    .click();
  await page
    .getByRole("dialog", { name: "Fiche d’annotation", exact: true })
    .waitFor();
  assert.equal(
    await page
      .getByRole("button", { name: "Certifier pour cet espace", exact: true })
      .count(),
    0,
  );
  assert.equal(
    await page
      .getByRole("button", { name: "Refuser la certification", exact: true })
      .count(),
    0,
  );
  await page.screenshot({
    path: path.join(out, "certified-detail.png"),
    fullPage: true,
  });
  await page.keyboard.press("Escape");
  checks.push(
    "certified_current_version_has_no_redundant_certification_actions",
  );
  await page.screenshot({
    path: path.join(out, "knowledge-certified.png"),
    fullPage: true,
  });
  await page.locator("button.session").first().click();
  await page
    .getByRole("navigation", { name: "Vue de la conversation" })
    .getByRole("button", { name: "Documents", exact: true })
    .click();
  await page
    .getByRole("button", { name: "Ajouter des documents", exact: true })
    .waitFor();
  await page.waitForFunction(() => {
    const button = [...document.querySelectorAll("button")].find(
      (b) => b.textContent === "Ajouter des documents",
    );
    return button && !button.disabled;
  });
  await page.locator('input[type="file"]').setInputFiles({
    name: "contexte.md",
    mimeType: "text/markdown",
    buffer: Buffer.from(
      "# Contexte local\nCe document synthétique appartient uniquement à la recette.",
    ),
  });
  await page
    .getByRole("button", { name: "Référencer", exact: true })
    .click({ timeout: 30000 });
  await page
    .getByTestId("composer-editor")
    .fill("Utiliser le document partagé dans cette demande @{contexte.md}");
  const messagePosted = page.waitForResponse(
    (response) =>
      response.url().endsWith("/messages") &&
      response.request().method() === "POST",
  );
  await page
    .getByRole("button", { name: "Envoyer la question", exact: true })
    .click();
  assert.equal((await messagePosted).status(), 202);
  await page
    .getByRole("link", { name: "Fournisseurs", exact: true })
    .nth(1)
    .waitFor();
  const calls = (
    await readFile(path.join(state, "provider-calls.jsonl"), "utf8")
  )
    .trim()
    .split("\n")
    .map((v) => JSON.parse(v));
  assert.ok(calls.some((c) => c.documents_in_prompt));
  assert.ok(calls.some((c) => c.document_read_via_private_mcp));
  checks.push("real_upload_worker_extraction_bound_document_prompt");
  await page.screenshot({
    path: path.join(out, "chat-documents-mcp.png"),
    fullPage: true,
  });
  await page
    .getByRole("link", { name: "Fournisseurs", exact: true })
    .first()
    .click();
  await page
    .getByRole("heading", { name: "fournisseurs", exact: true })
    .waitFor();
  await page
    .getByRole("button", { name: "Afficher un échantillon", exact: true })
    .click();
  await page.getByRole("cell", { name: "Atlas", exact: true }).waitFor();
  await page.keyboard.press("Escape");
  checks.push("real_sqlite_inspector_and_sample");
  const pending = await (
    await context.request.get(
      base +
        `/api/v1/workspaces/business/knowledge?view=proposals&session_id=${sid}`,
    )
  ).json();
  assert.equal(pending.total, 1);
  const nextInsight =
    "Le référentiel de recette identifie chaque fournisseur par une clé unique.";
  assert.equal(pending.items[0].content, nextInsight);
  checks.push(
    "real_certified_fact_deduplicates_and_distinct_fact_remains_proposed",
  );
  const disconnected = path.join(state, "fixture-account-disconnected");
  const sessionsBeforeAccountFailure = (
    await (await context.request.get(base + "/api/v1/sessions")).json()
  ).sessions.length;
  const callsBeforeAccountFailure = await readFile(
    path.join(state, "provider-calls.jsonl"),
    "utf8",
  );
  try {
    await writeFile(disconnected, "explicit local provider fixture status\n");
    const denied = await context.request.post(
      base +
        `/api/v1/workspaces/business/knowledge/${pending.items[0].id}/verify`,
      {
        headers: { Origin: base },
        data: {
          version_id: pending.items[0].version_id,
          expected_revision: pending.items[0].state_revision,
          idempotency_key: "recipe-disconnected-account",
        },
      },
    );
    assert.equal(denied.status(), 409, await denied.text());
    assert.equal(
      (await denied.json()).detail.code,
      "verification_account_unavailable",
    );
    assert.equal(
      (await (await context.request.get(base + "/api/v1/sessions")).json())
        .sessions.length,
      sessionsBeforeAccountFailure,
    );
    assert.equal(
      await readFile(path.join(state, "provider-calls.jsonl"), "utf8"),
      callsBeforeAccountFailure,
    );
  } finally {
    await rm(disconnected, { force: true });
  }
  checks.push(
    "real_disconnected_account_refuses_verification_without_model_or_new_session",
  );
  await page.getByRole("button", { name: /1 propositions en attente/ }).click();
  await page
    .getByRole("button", {
      name: nextInsight,
      exact: true,
    })
    .click();
  const verificationPosted = page.waitForResponse(
    (response) =>
      response.url().endsWith("/verify") &&
      response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Vérifier", exact: true }).click();
  const verificationResponse = await verificationPosted;
  assert.equal(verificationResponse.status(), 200);
  const verification = await verificationResponse.json();
  assert.notEqual(verification.session_id, sid);
  await page.waitForURL((url) => url.hash.includes(verification.session_id));
  const original = await (
    await context.request.get(
      base + `/api/v1/workspaces/business/knowledge/${pending.items[0].id}`,
    )
  ).json();
  assert.equal(original.item.status, "proposed");
  const replay = await context.request.post(verificationResponse.url(), {
    headers: { Origin: base },
    data: JSON.parse(verificationResponse.request().postData()!),
  });
  assert.equal(replay.status(), 200);
  assert.equal((await replay.json()).session_id, verification.session_id);
  checks.push(
    "real_verification_operation_preserves_original_and_replays_once",
  );
  const adminState = await (
    await context.request.get(base + "/api/v1/admin/state")
  ).json();
  const stewardUser = adminState.users.find(
    (item: any) => item.display_name === "Utilisateur 1",
  );
  assert.ok(stewardUser);
  const assignment = stewardUser.assignments.find(
    (item: any) => item.workspace_id === "business",
  );
  assert.ok(assignment);
  const stewardAssignment = await context.request.put(
    base + `/api/v1/admin/users/${stewardUser.id}/assignments`,
    {
      headers: { Origin: base },
      data: {
        workspace_id: "business",
        profile_ids: ["user", "steward"],
        sources: assignment.sources,
        connections: assignment.connections,
        active: true,
        expected_revision: adminState.revision,
        idempotency_key: "recipe-non-admin-steward",
      },
    },
  );
  assert.equal(stewardAssignment.status(), 200, await stewardAssignment.text());
  await switchAccount("user1");
  const user = await (await context.request.get(base + "/api/v1/me")).json();
  assert.notEqual(user.user_id, admin.user_id);
  assert.equal(user.can_admin, false);
  assert.equal(
    (await context.request.get(base + "/api/v1/admin/state")).status(),
    403,
  );
  await page.getByRole("button", { name: "KM", exact: true }).click();
  await page
    .getByRole("button", {
      name: "Les montants du référentiel de recette sont exprimés hors taxes.",
      exact: true,
    })
    .waitFor();
  checks.push("real_user_certified_knowledge_and_admin_denial");
  await page
    .getByRole("button", {
      name: "Les montants du référentiel de recette sont exprimés hors taxes.",
      exact: true,
    })
    .click();
  await page.getByRole("button", { name: "Droits", exact: true }).click();
  await page
    .getByRole("checkbox", { name: "Utilisateur 1", exact: true })
    .first()
    .waitFor();
  assert.equal(
    (
      await context.request.get(base + "/api/v1/workspaces/business/directory")
    ).status(),
    200,
  );
  assert.equal(
    (
      await context.request.get(base + "/api/v1/workspaces/business/members")
    ).status(),
    403,
  );
  await page.screenshot({
    path: path.join(out, "steward-directory.png"),
    fullPage: true,
  });
  await page.keyboard.press("Escape");
  checks.push(
    "real_non_admin_steward_named_directory_with_legacy_members_denied",
  );
  await switchAccount("viewer1");
  const viewer = await (await context.request.get(base + "/api/v1/me")).json();
  assert.notEqual(viewer.user_id, user.user_id);
  assert.equal(
    await page
      .getByRole("button", { name: "Nouvelle conversation", exact: true })
      .count(),
    0,
  );
  await page.keyboard.press("Alt+n");
  assert.equal(await page.getByRole("dialog").count(), 0);
  assert.equal(
    (
      await context.request.post(base + "/api/v1/sessions", {
        headers: { Origin: base },
        data: {
          workspace_id: "business",
          provider: "codex",
          account_id: "fixture-personal",
        },
      })
    ).status(),
    403,
  );
  assert.equal(
    (
      await context.request.get(base + `/api/v1/sessions/${sid}/history`)
    ).status(),
    404,
  );
  checks.push("real_viewer_execution_and_private_conversation_denials");
  checks.push("real_viewer_has_no_create_action_or_keyboard_bypass");
  await snapshot();
  await switchAccount("admin");
  await page.getByRole("button", { name: "KM", exact: true }).click();
  await page
    .getByRole("button", {
      name: "Les montants du référentiel de recette sont exprimés hors taxes.",
      exact: true,
    })
    .click();
  await page.getByRole("button", { name: "Archiver", exact: true }).click();
  const archiveDialog = page.getByRole("dialog", {
    name: "Archiver cette connaissance",
    exact: true,
  });
  await archiveDialog
    .getByRole("button", { name: "Annuler", exact: true })
    .click();
  // The certified object is distinct from the later private proposal verified by the loupe.
  const certifiedBefore = (
    await (
      await context.request.get(
        base + "/api/v1/workspaces/business/knowledge?view=certified",
      )
    ).json()
  ).items[0];
  assert.ok(certifiedBefore);
  assert.equal(certifiedBefore.status, "certified");
  await page.getByRole("button", { name: "Archiver", exact: true }).click();
  assert.equal(
    await archiveDialog
      .getByRole("button", { name: "Confirmer l’archivage", exact: true })
      .isDisabled(),
    true,
  );
  await archiveDialog
    .getByRole("textbox", { name: "Motif de l’archivage", exact: true })
    .fill("Règle remplacée après revue de recette");
  const archivePosted = page.waitForResponse(
    (response) =>
      response.url().endsWith(`/knowledge/${certifiedBefore.id}/decisions`) &&
      response.request().method() === "POST",
  );
  await archiveDialog
    .getByRole("button", { name: "Confirmer l’archivage", exact: true })
    .click();
  const archiveResponse = await archivePosted;
  assert.equal(archiveResponse.status(), 200, await archiveResponse.text());
  const archiveCommand = JSON.parse(archiveResponse.request().postData()!);
  assert.equal(archiveCommand.version_id, certifiedBefore.version_id);
  assert.equal(
    archiveCommand.expected_revision,
    certifiedBefore.state_revision,
  );
  assert.equal(archiveCommand.reason, "Règle remplacée après revue de recette");
  const archived = (await archiveResponse.json()).item;
  assert.equal(archived.status, "archived");
  assert.equal(archived.capabilities.can_archive, false);
  assert.equal(archived.capabilities.can_exploit, false);
  await archiveDialog.waitFor({ state: "hidden" });
  await page.screenshot({
    path: path.join(out, "archive-completed.png"),
    fullPage: true,
  });
  checks.push("real_archive_confirmation_cancel_reason_exact_version_and_cas");
  assert.deepEqual(errors, []);
  const backendCode = await verifyBackendTree();
  checks.push("backend_behavior_tree_unchanged_from_launch_to_end");
  await writeFile(
    path.join(out, "result.json"),
    JSON.stringify(
      {
        status: "passed",
        started_at: startedAt,
        scope:
          "Real loopback backend, SQLite source, worker parsers and built renderer. Provider explicitly deterministic; no external model or account qualification.",
        checks,
        backend: base,
        state,
        version: (
          await (await context.request.get(base + "/api/v1/about")).json()
        ).version,
        page_errors: errors,
        backend_code: backendCode,
      },
      null,
      2,
    ),
  );
  console.log(JSON.stringify({ checks, backend: base }));
} catch (e) {
  await snapshot();
  const backendCode = await verifyBackendTree().catch(() => ({
    status: "changed_or_unverified",
  }));
  await writeFile(
    path.join(out, "result.json"),
    JSON.stringify(
      {
        status: "failed",
        started_at: startedAt,
        scope:
          "Real isolated backend recipe; failed attempt is not qualification evidence",
        checks,
        backend: base,
        state,
        page_errors: errors,
        backend_code: backendCode,
      },
      null,
      2,
    ),
  );
  console.error("Fixture screen:", await page.locator("body").innerText());
  throw e;
} finally {
  await browser.close();
}
