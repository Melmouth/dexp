/** Actual renderer with deterministic enterprise/API and collaboration fixtures.
 * No login, model, source connection or external network is used.
 */
import { chromium } from "../../apps/console/node_modules/playwright/index.mjs";
import AxeBuilder from "../../apps/console/node_modules/@axe-core/playwright/dist/index.mjs";
import assert from "node:assert/strict";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { mkdir, readFile, writeFile } from "node:fs/promises";

// Test entrypoints also run through npm --prefix from the console directory.
process.chdir(fileURLToPath(new URL("../..", import.meta.url)));

const web = path.resolve(
  process.env.HARNESS_COLLAB_WEB ?? "apps/console/dist/web",
);
const out = path.resolve(
  process.env.HARNESS_COLLAB_OUTPUT ??
    "apps/console/dist/qualification/collaboration-api",
);
await mkdir(out, { recursive: true });
const csp = /response\.headers\['Content-Security-Policy'\]="([^"]+)"/.exec(
  await readFile("src/harness/product/app.py", "utf8"),
)![1];
let nativeReady = false,
  preferNative = false,
  nativeVisible = true,
  revoked = false,
  secretMissing = false,
  loginCalls = 0,
  currentUser = "camille";
let participants: any[] = [];
const writes: { url: string; body: any }[] = [];
const errors: string[] = [],
  checks: string[] = [];
const selection = (id = "astra", effort = "high") => ({
  provider_instance_id: "gateway",
  connection_id: "gateway",
  connection_mode: "enterprise_api",
  driver_kind: "litellm",
  model_id: id,
  model_options: { reasoning_effort: effort },
  catalog_revision: "collaboration-v1",
});
const model = (id: string, label: string) => ({
  id,
  label,
  qualified: true,
  options: [
    {
      id: "reasoning_effort",
      label: "Raisonnement",
      role: "reasoning",
      type: "select",
      default: "high",
      options: ["low", "medium", "high", "xhigh", "max"].map((value) => ({
        value,
        label: value,
      })),
    },
  ],
});
const catalog = () => ({
  presentation_version: 2,
  catalog_revision: "collaboration-v1",
  defaults: preferNative
    ? {
        provider_instance_id: "native",
        model_id: "native-model",
        model_options: { reasoning_effort: "max" },
        catalog_revision: "collaboration-v1",
      }
    : selection(),
  instances: [
    {
      id: "gateway",
      connection_id: "gateway",
      driver_kind: "litellm",
      label: "API entreprise",
      connection_mode: "enterprise_api",
      billing_mode: "metered",
      status: secretMissing ? "unavailable" : "ready",
      reason: secretMissing ? "api_credential_unavailable" : undefined,
      models: [
        model("astra", "GPT Astra"),
        model("sol", "GPT Sol"),
        {
          ...model("gpt-6.1-terra", "GPT 6.1 Terra"),
          group: "Conversation",
          options: [
            {
              id: "reasoning_mode",
              role: "reasoning_mode",
              label: "Mode",
              type: "select",
              default: "standard",
              options: [
                { value: "standard", label: "Standard" },
                { value: "pro", label: "Pro" },
              ],
            },
            {
              id: "reasoning_effort",
              role: "reasoning",
              label: "Raisonnement",
              type: "select",
              default: "medium",
              options: ["none", "low", "medium", "high", "xhigh", "max"].map(
                (value) => ({ value, label: value }),
              ),
            },
          ],
        },
        {
          id: "gpt-4.1",
          label: "GPT 4.1",
          group: "Conversation",
          qualified: true,
          options: [],
        },
        ...Array.from({ length: 100 }, (_, index) => ({
          ...model(
            "custom/backend-model-" + index,
            "Modèle configuré " + index,
          ),
          group: "Modèles configurés",
        })),
        {
          id: "image-generation",
          label: "Modèle image",
          group: "Images",
          qualified: false,
          harness_compatible: false,
          disabled_reason: "unsupported_modality",
          options: [],
        },
        {
          id: "retired-model",
          label: "Modèle retiré",
          group: "Archives",
          qualified: false,
          lifecycle: "retired",
          options: [],
        },
      ],
    },
    {
      id: "gateway-second",
      connection_id: "gateway-second",
      driver_kind: "litellm",
      label: "Seconde passerelle",
      connection_mode: "enterprise_api",
      billing_mode: "metered",
      status: "ready",
      models: [model("sol", "GPT Sol")],
    },
    {
      id: "missing",
      connection_id: "missing",
      driver_kind: "openai_responses",
      label: "API à configurer",
      connection_mode: "enterprise_api",
      billing_mode: "metered",
      status: "unavailable",
      reason: "api_credential_unavailable",
      models: [model("astra", "GPT Astra")],
    },
    {
      id: "native",
      driver_kind: "codex",
      label: "Codex abonnement",
      connection_mode: "native_subscription",
      billing_mode: "subscription",
      status: nativeReady ? "ready" : "unavailable",
      reason: nativeReady ? undefined : "catalog_qualification_mismatch",
      models: nativeReady
        ? [
            {
              ...model("native-first", "Autre modèle Codex"),
              is_default: true,
            },
            model("native-model", "Codex sélectionné"),
          ]
        : [],
    },
  ],
});
const session = (
  id: string,
  title: string,
  role = "owner",
  workspaceRole = "owner",
) => ({
  id,
  title,
  binding_id: "binding-" + id,
  user_id: role === "owner" ? "camille" : "alex",
  workspace_id: "business",
  provider: "litellm",
  account_id: "",
  connection_id: "gateway",
  selection: selection(),
  title_revision: 0,
  status: "active",
  created_at: Date.now() / 1000,
  access: {
    access: role,
    effective_sources: ["achats"],
    workspace_role: workspaceRole,
    can_publish_knowledge:
      role !== "reader" && ["owner", "curator"].includes(workspaceRole),
    can_execute: role !== "reader",
    requires_own_binding: role !== "owner",
    membership_revision: 1,
    participant_revision: role === "owner" ? 0 : 1,
  },
});
let sessions: any[] = [
  session("owner", "Analyse achats"),
  session("reader", "Rapport partagé", "reader"),
  session("contributor", "Analyse collaborative", "contributor"),
  session("analyst", "Proposition de connaissance", "owner", "analyst"),
];
let members: any[] = [
  {
    user_id: "camille",
    display_name: "Camille",
    role: "owner",
    status: "active",
    sources: ["achats"],
    connections: ["gateway"],
    revision: 1,
  },
  {
    user_id: "alex",
    display_name: "Alex Martin",
    role: "analyst",
    status: "active",
    sources: ["achats"],
    connections: ["gateway"],
    revision: 1,
  },
];
let adminRevision = 1;
const adminOperations = new Map<string, { request: string; result: unknown }>();
const adminPermissions = [
  "product.admin",
  "identity.manage",
  "conversation.read",
  "conversation.execute",
  "connection.use",
];
const adminState = () => ({
  revision: adminRevision,
  actions: { manage_profiles: true, create_workspace: true },
  permissions: adminPermissions.map((id) => ({ id, label: id })),
  profiles: [
    {
      id: "admin",
      label: "Administrateur",
      permissions: adminPermissions,
      system: true,
      revision: 1,
    },
    {
      id: "analyst",
      label: "Analyste",
      permissions: [
        "conversation.read",
        "conversation.execute",
        "connection.use",
      ],
      system: true,
      revision: 1,
    },
  ],
  users: members.map((member) => ({
    id: member.user_id,
    display_name: member.display_name,
    status: member.status,
    assignments: [
      {
        workspace_id: "business",
        profile_ids: [member.role === "owner" ? "admin" : "analyst"],
        sources: [...member.sources],
        connections: [...member.connections],
        revision: member.revision,
        active: member.status === "active",
      },
    ],
  })),
  workspaces: [
    {
      id: "business",
      label: "Achats",
      actions: { manage_members: true, manage_workspace: true, manage_policy: true, manage_verification: true },
      sources: ["achats", "qualite"],
      connections: ["gateway", "nouvelle-connexion"],
      managed: true,
      status: "active",
      revision: 1,
    },
  ],
  policies: [],
  verification_profiles: [],
  source_catalog: ["achats", "qualite"].map((id) => ({ id, label: id })),
  connection_catalog: ["gateway", "nouvelle-connexion"].map((id) => ({
    id,
    label: id,
    provider: "openai",
    mode: "enterprise_api",
  })),
});
let workspacePermissions: string[] | undefined;
let knowledge: any | null = null;
const knowledgeOperations = new Map<
  string,
  { request: string; result: unknown }
>();
const knowledgeRecord = () =>
  knowledge && {
    ...knowledge,
    capabilities: {
      can_accept:
        currentUser === knowledge.requester_id &&
        knowledge.status === "proposed" &&
        workspacePermissions?.includes("knowledge.accept"),
      can_refuse:
        currentUser === knowledge.requester_id &&
        knowledge.status === "proposed" &&
        workspacePermissions?.includes("knowledge.accept"),
      can_review: workspacePermissions?.includes("knowledge.review") ?? false,
      can_certify:
        knowledge.status === "personal" &&
        knowledge.certification_status !== "certified" &&
        workspacePermissions?.includes("knowledge.review") &&
        workspacePermissions?.includes("knowledge.certify"),
    },
  };
const events: any[] = [];
const streams = new Set<http.ServerResponse>();
let sequence = 0;
const emit = (sid: string, type: string, payload: any = {}) => {
  const event = {
    sequence: ++sequence,
    session_id: sid,
    task_id: "task-" + sid,
    type,
    payload,
    created_at: Date.now() / 1000,
  };
  events.push(event);
  for (const response of streams)
    if ((response as any).sid === sid)
      response.write(`data: ${JSON.stringify(event)}\n\n`);
};
const logical = (sid: string) => {
  const messages = new Map<string, any>(),
    activity = new Map<string, any>(),
    extra: any[] = [];
  for (const event of events.filter((e) => e.session_id === sid)) {
    const payload = event.payload;
    if (event.type === "user.message" || event.type.startsWith("assistant.")) {
      const previous = messages.get(payload.message_id);
      messages.set(payload.message_id, {
        kind: "message",
        id: payload.message_id,
        task_id: event.task_id,
        role: event.type === "user.message" ? "user" : "assistant",
        channel: payload.channel ?? "user",
        sources: [],
        text:
          event.type === "assistant.delta"
            ? (previous?.text ?? "") + payload.text
            : payload.text,
        complete: event.type !== "assistant.delta",
        first_sequence: previous?.first_sequence ?? event.sequence,
        last_sequence: event.sequence,
      });
    } else if (event.type.startsWith("tool.")) {
      const previous = activity.get(payload.activity_id);
      activity.set(payload.activity_id, {
        ...previous,
        ...payload,
        kind: "activity",
        id: payload.activity_id,
        task_id: event.task_id,
        status: event.type === "tool.started" ? "running" : "completed",
        first_sequence: previous?.first_sequence ?? event.sequence,
        last_sequence: event.sequence,
      });
    } else
      extra.push({
        kind: "event",
        id: "event-" + event.sequence,
        type: event.type,
        payload,
        task_id: event.task_id,
        first_sequence: event.sequence,
        last_sequence: event.sequence,
      });
  }
  return [...messages.values(), ...activity.values(), ...extra].sort(
    (a, b) => a.first_sequence - b.first_sequence,
  );
};
const server = http.createServer(async (request, response) => {
  try {
    const url = new URL(request.url!, "http://localhost"),
      method = request.method;
    const json = (value: unknown, status = 200) => {
      response.writeHead(status, { "Content-Type": "application/json" });
      response.end(JSON.stringify(value));
    };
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
        providers: [
          {
            id: "codex",
            status: nativeReady ? "ready" : "unavailable",
            reason: nativeReady ? undefined : "catalog_qualification_mismatch",
          },
        ],
      });
    if (url.pathname === "/api/v1/me")
      return json({
        user_id: currentUser,
        can_admin: currentUser === "camille",
        display_name: currentUser === "camille" ? "Camille" : "Zoé",
        roles: ["business"],
        workspaces: [
          {
            id: "business",
            label: "Achats",
            managed: true,
            role: "owner",
            ...(workspacePermissions
              ? { permissions: workspacePermissions }
              : {}),
            capabilities: ["read", "legacy", "legacy.write"],
          },
        ],
        accounts: nativeVisible
          ? [
              {
                provider: "codex",
                account_id: "personal",
                workspace_id: "business",
                label: "Codex de Camille",
                status: "connected",
              },
            ]
          : [],
      });
    if (url.pathname === "/api/v1/model-catalog") return json(catalog());
    if (url.pathname === "/api/v1/admin/state" && method === "GET")
      return currentUser === "camille"
        ? json(adminState())
        : json({ detail: { code: "administration_scope_denied" } }, 403);
    if (
      url.pathname === "/api/v1/workspaces/business/knowledge/inbox" &&
      method === "GET"
    ) {
      const items =
        knowledge?.status === "proposed" &&
        knowledge.requester_id === currentUser
          ? [knowledgeRecord()]
          : [];
      return json({
        workspace_id: "business",
        pending_count: items.length,
        items,
        notifications: [],
      });
    }
    if (
      url.pathname === "/api/v1/workspaces/business/knowledge" &&
      method === "GET"
    ) {
      const view = url.searchParams.get("view");
      const permitted =
        view !== "review" || workspacePermissions?.includes("knowledge.review");
      if (!permitted)
        return json({ detail: { code: "knowledge_scope_denied" } }, 403);
      const item =
        knowledge &&
        (knowledge.requester_id === currentUser ||
          knowledge.certification_status === "certified" ||
          (knowledge.status === "personal" &&
            workspacePermissions?.includes("knowledge.review")))
          ? knowledgeRecord()
          : null;
      const items =
        item &&
        (view === "proposals"
          ? item.status === "proposed"
          : view === "certified"
            ? item.certification_status === "certified"
            : view === "review"
              ? item.status === "personal" &&
                item.certification_status !== "certified"
              : view === "personal"
                ? item.status === "personal"
                : true)
          ? [item]
          : [];
      return json({ items, total: items.length, next_cursor: null });
    }
    if (
      knowledge &&
      url.pathname ===
        `/api/v1/workspaces/business/knowledge/${knowledge.id}` &&
      method === "GET"
    )
      return knowledge.requester_id === currentUser ||
        knowledge.certification_status === "certified" ||
        (knowledge.status === "personal" &&
          workspacePermissions?.includes("knowledge.review"))
        ? json({ item: knowledgeRecord() })
        : json({}, 404);
    if (url.pathname === "/api/v1/usage")
      return json({
        presentation_version: 2,
        context: { status: "unavailable" },
        usage: { status: "unavailable" },
        cost: { status: "unavailable" },
        quota: { status: "unavailable", windows: [] },
        limits: [],
      });
    if (url.pathname.endsWith("/login")) {
      loginCalls++;
      return json({ status: "unsupported" }, 503);
    }
    if (url.pathname === "/api/v1/workspaces/business/access")
      return json({
        role: "owner",
        sources: ["achats"],
        configured_sources: ["achats", "qualite"],
        configured_connections: ["gateway", "nouvelle-connexion"],
        workspace_revision: 1,
        revision: 1,
      });
    if (
      url.pathname === "/api/v1/workspaces/business/members" &&
      method === "GET"
    )
      return json({ members });
    if (url.pathname === "/api/v1/sessions" && method === "GET")
      return json({
        sessions:
          currentUser === "camille"
            ? sessions.filter((s) => !revoked || s.id !== "reader")
            : [],
      });
    const sid = /\/sessions\/([^/]+)/.exec(url.pathname)?.[1];
    if (revoked && sid === "reader")
      return json(
        {
          detail: {
            code: "session_source_scope_denied",
            message: "Accès retiré.",
          },
        },
        403,
      );
    if (url.pathname.endsWith("/history"))
      return json({
        presentation_version: 2,
        snapshot_sequence: sequence,
        items: logical(sid!),
        has_more: false,
        next_cursor: null,
      });
    if (url.pathname.endsWith("/events"))
      return json({
        events: events.filter(
          (e) =>
            e.session_id === sid &&
            e.sequence > Number(url.searchParams.get("after") ?? 0),
        ),
      });
    if (url.pathname.endsWith("/stream")) {
      response.writeHead(200, { "Content-Type": "text/event-stream" });
      (response as any).sid = sid;
      streams.add(response);
      response.write(": ready\n\n");
      response.on("close", () => streams.delete(response));
      return;
    }
    if (url.pathname.endsWith("/participants") && method === "GET")
      return json({ participants });
    if (method === "POST" || method === "PUT") {
      let raw = "";
      for await (const chunk of request) raw += chunk;
      const body = JSON.parse(raw || "{}");
      writes.push({ url: url.pathname, body });
      if (
        /^\/api\/v1\/workspaces\/business\/knowledge\/[^/]+\/(decisions|certification)$/.test(
          url.pathname,
        )
      ) {
        if (!knowledge || url.pathname.split("/").at(-2) !== knowledge.id)
          return json({}, 404);
        const action = url.pathname.split("/").at(-1);
        if (
          action === "certification" &&
          (!workspacePermissions?.includes("knowledge.review") ||
            !workspacePermissions?.includes("knowledge.certify"))
        )
          return json({ detail: { code: "knowledge_permission_denied" } }, 403);
        if (typeof body.idempotency_key !== "string" || !body.idempotency_key)
          return json({ detail: { code: "invalid_command" } }, 400);
        const fingerprint = JSON.stringify({ path: url.pathname, body });
        const previous = knowledgeOperations.get(body.idempotency_key);
        if (previous)
          return previous.request === fingerprint
            ? json(previous.result)
            : json({ detail: { code: "idempotency_conflict" } }, 409);
        if (
          body.version_id !== knowledge.version_id ||
          body.expected_revision !== knowledge.state_revision
        )
          return json({ detail: { code: "knowledge_revision_conflict" } }, 409);
        if (
          action === "decisions" &&
          body.action === "accept" &&
          knowledgeRecord().capabilities.can_accept
        )
          knowledge.status = "personal";
        else if (
          action === "certification" &&
          body.action === "certify" &&
          knowledgeRecord().capabilities.can_certify
        )
          knowledge.certification_status = "certified";
        else
          return json({ detail: { code: "knowledge_permission_denied" } }, 403);
        knowledge.state_revision++;
        const result = { item: knowledgeRecord() };
        knowledgeOperations.set(body.idempotency_key, {
          request: fingerprint,
          result,
        });
        return json(result);
      }
      if (url.pathname === "/api/v1/admin/users/alex/assignments") {
        if (currentUser !== "camille")
          return json({ detail: { code: "administration_scope_denied" } }, 403);
        if (typeof body.idempotency_key !== "string" || !body.idempotency_key)
          return json({ detail: { code: "invalid_command" } }, 400);
        const fingerprint = JSON.stringify({ path: url.pathname, body });
        const previous = adminOperations.get(body.idempotency_key);
        if (previous)
          return previous.request === fingerprint
            ? json(previous.result)
            : json({ detail: { code: "idempotency_conflict" } }, 409);
        if (body.expected_revision !== adminRevision)
          return json(
            {
              detail: {
                code: "administration_conflict",
                message: "Les droits ont changé ; actualisez.",
              },
            },
            409,
          );
        if (
          body.workspace_id !== "business" ||
          JSON.stringify(body.profile_ids) !== '["analyst"]' ||
          !Array.isArray(body.sources) ||
          body.sources.some(
            (value: string) => !["achats", "qualite"].includes(value),
          ) ||
          !Array.isArray(body.connections) ||
          body.connections.some(
            (value: string) =>
              !["gateway", "nouvelle-connexion"].includes(value),
          ) ||
          typeof body.active !== "boolean"
        )
          return json({ detail: { code: "invalid_assignment" } }, 400);
        members = members.map((member) =>
          member.user_id === "alex"
            ? {
                ...member,
                sources: [...body.sources],
                connections: [...body.connections],
                status: body.active ? "active" : "revoked",
                revision: member.revision + 1,
              }
            : member,
        );
        adminRevision++;
        const result = adminState();
        adminOperations.set(body.idempotency_key, {
          request: fingerprint,
          result,
        });
        return json(result);
      }
      if (url.pathname.includes("/participants/")) {
        const user = url.pathname.split("/").at(-1)!;
        const previous = participants.find((p) => p.user_id === user);
        if ((previous?.revision ?? 0) !== body.expected_revision)
          return json(
            {
              detail: {
                code: "share_revision_conflict",
                message: "Les droits ont changé ; actualisez.",
              },
            },
            409,
          );
        const updated = {
          user_id: user,
          display_name: members.find((m) => m.user_id === user)?.display_name,
          role: body.role,
          status: body.active ? "active" : "revoked",
          revision: body.expected_revision + 1,
        };
        participants = [
          ...participants.filter((p) => p.user_id !== user),
          updated,
        ];
        return json(updated);
      }
      if (url.pathname.includes("/members/")) {
        return json(
          {
            detail: {
              code: "administration_route_required",
              message: "Modifiez les profils et accès depuis Administration.",
            },
          },
          409,
        );
      }
      if (url.pathname.endsWith("/readmit")) {
        assert.equal(body.connection_id, "gateway");
        assert.equal(body.account_id, undefined);
        const target = sessions.find((s) => s.id === sid);
        target.selection = { ...selection(), ...body };
        target.binding_id += "-revised";
        target.access.requires_own_binding = false;
        return json(target);
      }
      if (url.pathname === "/api/v1/sessions") {
        assert.equal(body.connection_id, "gateway");
        assert.equal(body.account_id, undefined);
        const target = session(
          "new-" + sessions.length,
          "Nouvelle conversation",
        );
        target.selection = { ...selection(), ...body };
        sessions.unshift(target);
        return json(target, 201);
      }
      if (url.pathname.endsWith("/messages")) {
        emit(sid!, "user.message", {
          message_id: "user-" + sid,
          text: body.text,
        });
        emit(sid!, "task.running");
        json({ task_id: "task-" + sid, status: "queued" }, 202);
        setTimeout(() => {
          emit(sid!, "assistant.message", {
            message_id: "welcome",
            channel: "commentary",
            text: "🔧 Harness — Bonjour !",
          });
          emit(sid!, "tool.completed", {
            activity_id: "transport-capabilities",
            name: "harness_capabilities",
            label: "Consulter les capacités de Data Explorer",
            status: "completed",
            counts_as_operation: false,
          });
          emit(sid!, "tool.started", {
            activity_id: "first",
            name: "etl_get_sql",
            label: "Récupérer le SQL de l’intégrateur",
          });
          emit(sid!, "tool.completed", {
            activity_id: "first",
            name: "etl_get_sql",
            status: "completed",
          });
          emit(sid!, "assistant.message", {
            message_id: "progress",
            channel: "commentary",
            text: "Les alimentations sont vérifiées. Je vérifie les transformations.",
          });
          emit(sid!, "tool.started", {
            activity_id: "second",
            name: "data_lineage",
            label: "Parcourir le lignage des données",
          });
          emit(sid!, "tool.completed", {
            activity_id: "second",
            name: "data_lineage",
            status: "completed",
          });
          emit(sid!, "assistant.final", {
            message_id: "answer",
            channel: "final",
            text: "## Flux achats\n\n```mermaid\nflowchart LR\n A[Bronze] --> B[Silver]\n```\n\nLes achats proviennent de Bronze.",
            complete: true,
          });
          emit(sid!, "task.completed");
        }, 50);
        return;
      }
    }
    if (url.pathname.startsWith("/api/")) return json({}, 404);
    const relative = url.pathname.startsWith("/console/")
      ? url.pathname.slice(9)
      : "index.html";
    const file = path.resolve(web, relative || "index.html");
    if (!file.startsWith(web + path.sep)) return json({}, 404);
    const types: Record<string, string> = {
      ".html": "text/html",
      ".js": "text/javascript",
      ".css": "text/css",
      ".woff2": "font/woff2",
      ".svg": "image/svg+xml",
      ".png": "image/png",
    };
    response.writeHead(200, {
      "Content-Type": types[path.extname(file)] ?? "application/octet-stream",
      "Content-Security-Policy": csp,
    });
    response.end(await readFile(file));
  } catch (error) {
    console.error(
      "Collaboration fixture failed",
      request.method,
      request.url,
      error,
    );
    response.writeHead(500);
    response.end(String(error));
  }
});
await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
const address = server.address();
assert(address && typeof address !== "string");
const browser = await chromium.launch({ headless: true });
const browserContext = await browser.newContext({
  viewport: { width: 1360, height: 920 },
});
const page = await browserContext.newPage();
page.on("pageerror", (error) => errors.push(error.message));
page.on("requestfailed", (request) => {
  if (request.failure()?.errorText !== "net::ERR_ABORTED")
    console.error(
      "Collaboration request failed",
      request.method(),
      request.url(),
      request.failure()?.errorText,
    );
});
page.setDefaultTimeout(12000);
try {
  await page.goto(`http://127.0.0.1:${address.port}/console/`);
  await page
    .locator("button.session")
    .filter({ hasText: "Analyse achats" })
    .click();
  await page
    .getByRole("button", { name: "Nouvelle conversation", exact: true })
    .click();
  let dialog = page.getByRole("dialog", {
    name: "Nouvelle conversation",
    exact: true,
  });
  await dialog.getByRole("button", { name: /GPT Astra/ }).waitFor();
  assert.equal(
    await dialog.getByRole("combobox").first().inputValue(),
    "api:gateway",
  );
  checks.push("initial_connection_waits_for_catalog_and_prefers_admitted_api");
  assert.match(
    await dialog.getByRole("combobox").first().innerText(),
    /Codex de Camille · Compte personnel — indisponible/,
  );
  await dialog
    .getByRole("combobox")
    .first()
    .selectOption('native:["codex","personal"]');
  await dialog.getByText(/Cette intégration doit être vérifiée/).waitFor();
  assert.equal(
    await dialog
      .getByRole("button", { name: "Ouvrir la conversation" })
      .isDisabled(),
    true,
  );
  checks.push("connected_native_visible_when_execution_disabled");
  await dialog.getByRole("combobox").first().selectOption("api:missing");
  await dialog.getByText(/configurée par l’administrateur/).waitFor();
  assert.equal(
    await dialog
      .getByRole("button", { name: "Ouvrir la conversation" })
      .isDisabled(),
    true,
  );
  checks.push("missing_api_secret_is_actionable_without_oauth_fallback");
  await dialog.getByRole("combobox").first().selectOption("api:gateway");
  await page.screenshot({
    path: path.join(out, "api-new-conversation.png"),
    fullPage: true,
  });
  await dialog.getByRole("button", { name: "Ouvrir la conversation" }).click();
  await page
    .getByRole("heading", { name: "Nouvelle conversation", exact: true })
    .waitFor();
  checks.push(
    "api_conversation_creation_has_connection_id_without_fake_native_account",
  );
  await page.getByRole("button", { name: /GPT Astra/ }).click();
  await page.getByRole("menuitem", { name: "GPT Sol", exact: true }).click();
  await page.getByRole("button", { name: /GPT Sol/ }).waitFor();
  await page.getByRole("button", { name: /Réglages :/ }).click();
  await page.getByRole("menuitemradio", { name: "max", exact: true }).click();
  await page
    .getByRole("button", { name: "Réglages : max", exact: true })
    .waitFor();
  await page.keyboard.press("Escape");
  assert.equal(sessions[0].selection.model_id, "sol");
  assert.equal(sessions[0].selection.model_options.reasoning_effort, "max");
  checks.push("api_model_and_effort_are_applied_through_backend_readmission");

  const initialWrites = writes.length;
  const localDraft = "Brouillon conservé pendant le choix";
  await page.getByTestId("composer-editor").fill(localDraft);
  await page.getByRole("button", { name: "GPT Sol", exact: true }).click();
  const popupBounds = await page
    .locator('[data-slot="menu-popup"]')
    .last()
    .boundingBox();
  assert.ok(
    popupBounds && popupBounds.height <= 460 && popupBounds.width <= 420,
  );
  await page.screenshot({
    path: path.join(out, "configured-model-roster.png"),
    fullPage: true,
  });
  const rosterAxe = await new AxeBuilder({ page }).analyze();
  assert.deepEqual(
    rosterAxe.violations
      .filter((violation) =>
        ["serious", "critical"].includes(violation.impact ?? ""),
      )
      .map((violation) => violation.id),
    [],
  );
  await page
    .getByRole("menuitem", {
      name: "Nouvelle conversation avec une autre connexion",
      exact: true,
    })
    .click();
  const otherConnection = page.getByRole("dialog", {
    name: "Nouvelle conversation",
    exact: true,
  });
  await otherConnection
    .getByRole("combobox")
    .first()
    .selectOption("api:gateway-second");
  assert.equal(writes.length, initialWrites);
  await page.keyboard.press("Escape");
  await otherConnection.waitFor({ state: "hidden" });
  assert.equal(
    await page.getByTestId("composer-editor").innerText(),
    localDraft,
  );
  checks.push(
    "another_connection_opens_a_new_conversation_without_mutating_the_existing_context",
  );
  await page.getByRole("button", { name: "GPT Sol", exact: true }).click();
  const search = page.getByRole("textbox", {
    name: "Rechercher un modèle",
    exact: true,
  });
  await search.fill("backend-model-99");
  await page
    .getByRole("menuitem", { name: "Modèle configuré 99", exact: true })
    .waitFor();
  assert.equal(await page.getByRole("menuitem").count(), 1);
  checks.push("full_configured_roster_is_searchable_by_model_identifier");
  await search.fill("image-generation");
  const unsupported = page.getByRole("menuitem", { name: /Modèle image/ });
  assert.equal(await unsupported.getAttribute("aria-disabled"), "true");
  await page
    .getByText("Ce modèle est réservé à un autre usage.", { exact: true })
    .waitFor();
  assert.equal(writes.length, initialWrites);
  await search.fill("retired-model");
  assert.equal(
    await page
      .getByRole("menuitem", { name: /Modèle retiré/ })
      .getAttribute("aria-disabled"),
    "true",
  );
  checks.push(
    "unsupported_and_retired_models_are_visible_without_becoming_executable",
  );
  await search.fill("gpt6.1terra");
  await page
    .getByRole("menuitem", { name: "GPT 6.1 Terra", exact: true })
    .click();
  await page
    .getByRole("button", { name: "GPT 6.1 Terra", exact: true })
    .waitFor();
  assert.equal(
    await page.getByTestId("composer-editor").innerText(),
    localDraft,
  );
  await page
    .getByRole("button", { name: "Réglages : Standard · max", exact: true })
    .click();
  await page.getByRole("menuitemradio", { name: "Pro", exact: true }).click();
  await page
    .getByRole("button", { name: "Réglages : Pro · max", exact: true })
    .waitFor();
  await page.keyboard.press("Escape");
  await page
    .getByRole("button", { name: "Réglages : Pro · max", exact: true })
    .click();
  await page.screenshot({
    path: path.join(out, "thinking-mode-effort.png"),
    fullPage: true,
  });
  const optionAxe = await new AxeBuilder({ page }).analyze();
  assert.deepEqual(
    optionAxe.violations
      .filter((violation) =>
        ["serious", "critical"].includes(violation.impact ?? ""),
      )
      .map((violation) => violation.id),
    [],
  );
  await page.getByRole("menuitemradio", { name: "none", exact: true }).click();
  await page
    .getByRole("button", { name: "Réglages : Pro · none", exact: true })
    .waitFor();
  await page.keyboard.press("Escape");
  assert.deepEqual(sessions[0].selection.model_options, {
    reasoning_mode: "pro",
    reasoning_effort: "none",
  });
  assert.equal(
    await page.getByTestId("composer-editor").innerText(),
    localDraft,
  );
  const modeWrite = writes
    .filter((write) => write.url.endsWith("/readmit"))
    .at(-1)!;
  assert.deepEqual(modeWrite.body.model_options, {
    reasoning_mode: "pro",
    reasoning_effort: "none",
  });
  checks.push(
    "thinking_mode_and_effort_are_independent_server_declared_options_preserving_draft",
  );
  await page
    .getByRole("button", { name: "GPT 6.1 Terra", exact: true })
    .click();
  await page
    .getByRole("textbox", { name: "Rechercher un modèle", exact: true })
    .fill("gpt4.1");
  await page.getByRole("menuitem", { name: "GPT 4.1", exact: true }).click();
  await page.getByRole("button", { name: "GPT 4.1", exact: true }).waitFor();
  assert.deepEqual(sessions[0].selection.model_options, {});
  assert.equal(
    await page.getByRole("button", { name: /Réglages :/ }).count(),
    0,
  );
  checks.push(
    "nonreasoning_model_drops_previous_thinking_settings_without_inventing_options",
  );
  await page.getByRole("button", { name: "GPT 4.1", exact: true }).click();
  await page
    .getByRole("textbox", { name: "Rechercher un modèle", exact: true })
    .fill("GPT Sol");
  await page.getByRole("menuitem", { name: "GPT Sol", exact: true }).click();
  await page.getByRole("button", { name: "GPT Sol", exact: true }).waitFor();
  await page.screenshot({
    path: path.join(out, "configured-model-selector.png"),
    fullPage: true,
  });
  const editor = page.getByTestId("composer-editor");
  await editor.fill("Explique le flux achats");
  await editor.press("Enter");
  await page.locator("[data-markdown-mermaid] svg").waitFor();
  await page
    .getByText(
      "Les alimentations sont vérifiées. Je vérifie les transformations.",
      { exact: true },
    )
    .waitFor();
  assert.equal(await page.locator("[data-activity-group]").count(), 2);
  assert.equal((await editor.innerText()).trim(), "");
  assert.equal(loginCalls, 0);
  await page.screenshot({
    path: path.join(out, "api-streaming-mermaid.png"),
    fullPage: true,
  });
  checks.push(
    "welcome_intermediate_tool_groups_mermaid_and_composer_remain_fluid",
  );
  await page.reload();
  await page.locator("button.session").first().click();
  await page.locator("[data-markdown-mermaid] svg").waitFor();
  assert.equal(await page.locator("[data-activity-group]").count(), 2);
  assert.equal(
    await page
      .getByText("Consulter les capacités de Data Explorer", { exact: true })
      .count(),
    0,
  );
  checks.push(
    "reopened_history_preserves_business_tool_groups_and_excludes_transport_operations",
  );
  await page
    .getByRole("button", { name: "Actions de la conversation" })
    .click();
  await page.getByRole("menuitem", { name: "Partager", exact: true }).click();
  dialog = page.getByRole("dialog", {
    name: "Partager la conversation",
    exact: true,
  });
  await dialog.getByLabel("Membre", { exact: true }).selectOption("alex");
  await dialog
    .getByLabel("Droits", { exact: true })
    .selectOption("contributor");
  await dialog.getByRole("button", { name: "Partager", exact: true }).click();
  await dialog.getByText("Alex Martin", { exact: true }).waitFor();
  await page.screenshot({
    path: path.join(out, "conversation-sharing.png"),
    fullPage: true,
  });
  assert.equal(participants[0].role, "contributor");
  await dialog.getByRole("button", { name: "Retirer", exact: true }).click();
  await page.waitForFunction(
    () =>
      !Array.from(document.querySelectorAll('[role="dialog"] li')).some(
        (node) => node.textContent?.includes("Alex Martin"),
      ),
  );
  assert.equal(participants[0].status, "revoked");
  checks.push(
    "named_participant_contribution_and_revocation_use_optimistic_revisions",
  );
  await page.keyboard.press("Escape");
  await page
    .getByRole("button", { name: "Membres de l’espace", exact: true })
    .click();
  dialog = page.getByRole("dialog", {
    name: "Membres de l’espace",
    exact: true,
  });
  await dialog.getByText("Alex Martin", { exact: true }).waitFor();
  assert.equal(
    await dialog.getByRole("button", { name: "Modifier", exact: true }).count(),
    0,
  );
  assert.equal(await dialog.locator("form").count(), 0);
  assert.equal(
    writes.filter((write) => write.url.includes("/members/")).length,
    0,
  );
  const ownerBefore = structuredClone(
    members.find((member) => member.user_id === "camille"),
  );
  await page.screenshot({
    path: path.join(out, "workspace-members.png"),
    fullPage: true,
  });
  checks.push(
    "workspace_directory_is_readonly_and_never_uses_legacy_membership_writes",
  );
  await dialog
    .getByRole("button", { name: "Gérer les comptes et profils", exact: true })
    .click();
  const administration = page.getByRole("region", {
    name: "Administration",
    exact: true,
  });
  await administration.getByRole("button", { name: /Alex Martin/ }).click();
  await administration
    .getByRole("combobox", { name: /^Espace/ })
    .selectOption("business");
  await administration
    .getByRole("checkbox", { name: "qualite", exact: true })
    .check();
  await administration
    .getByRole("checkbox", { name: "nouvelle-connexion", exact: true })
    .check();
  await administration
    .getByRole("button", { name: "Enregistrer l’affectation", exact: true })
    .click();
  await administration
    .getByRole("status")
    .filter({ hasText: "Modification enregistrée." })
    .waitFor();
  assert.deepEqual(members.find((m) => m.user_id === "alex").sources, [
    "achats",
    "qualite",
  ]);
  assert.ok(
    members
      .find((m) => m.user_id === "alex")
      .connections.includes("nouvelle-connexion"),
  );
  assert.deepEqual(
    members.find((member) => member.user_id === "camille"),
    ownerBefore,
  );
  const assignmentWrites = writes.filter(
    (write) => write.url === "/api/v1/admin/users/alex/assignments",
  );
  assert.equal(assignmentWrites.length, 1);
  assert.equal(assignmentWrites[0].body.expected_revision, 1);
  assert.equal(typeof assignmentWrites[0].body.idempotency_key, "string");
  assert.ok(assignmentWrites[0].body.idempotency_key.length > 0);
  assert.deepEqual(assignmentWrites[0].body.profile_ids, ["analyst"]);
  assert.equal(
    writes.filter((write) => write.url.includes("/members/")).length,
    0,
  );
  const backend = `http://127.0.0.1:${address.port}`;
  const admittedRevision = adminRevision;
  const replay = await page.request.put(backend + assignmentWrites[0].url, {
    data: assignmentWrites[0].body,
  });
  assert.equal(replay.status(), 200);
  assert.equal(adminRevision, admittedRevision);
  const changedReplay = await page.request.put(
    backend + assignmentWrites[0].url,
    {
      data: { ...assignmentWrites[0].body, sources: ["achats"] },
    },
  );
  assert.equal(changedReplay.status(), 409);
  assert.equal(
    (await changedReplay.json()).detail.code,
    "idempotency_conflict",
  );
  const staleRevision = await page.request.put(
    backend + assignmentWrites[0].url,
    {
      data: {
        ...assignmentWrites[0].body,
        idempotency_key: "stale-assignment",
      },
    },
  );
  assert.equal(staleRevision.status(), 409);
  assert.equal(
    (await staleRevision.json()).detail.code,
    "administration_conflict",
  );
  const legacyWrite = await page.request.put(
    backend + "/api/v1/workspaces/business/members/alex",
    {
      data: {
        role: "owner",
        sources: ["achats"],
        connections: ["gateway"],
        active: true,
        expected_revision: 1,
      },
    },
  );
  assert.equal(legacyWrite.status(), 409);
  assert.equal(
    (await legacyWrite.json()).detail.code,
    "administration_route_required",
  );
  assert.equal(adminRevision, admittedRevision);
  assert.deepEqual(
    members.find((member) => member.user_id === "camille"),
    ownerBefore,
  );
  checks.push(
    "administrator_grants_configured_sources_and_connections_without_growing_own_grants",
    "administration_assignment_preserves_revision_idempotence_and_rejects_legacy_route",
  );
  await page.screenshot({
    path: path.join(out, "workspace-assignment.png"),
    fullPage: true,
  });
  const axe = await new AxeBuilder({ page }).analyze();
  await writeFile(path.join(out, "axe.json"), JSON.stringify(axe, null, 2));
  assert.deepEqual(
    axe.violations
      .filter((v) => ["serious", "critical"].includes(v.impact ?? ""))
      .map((v) => v.id),
    [],
  );
  await page.keyboard.press("Escape");
  await page
    .locator("button.session")
    .filter({ hasText: "Analyse collaborative" })
    .click();
  await editor.fill("Brouillon avant ma connexion");
  assert.equal(
    await page
      .getByRole("button", { name: "Envoyer la question", exact: true })
      .isDisabled(),
    true,
  );
  const previousCount = sessions.length;
  await page
    .getByRole("button", { name: "Choisir ma connexion", exact: true })
    .click();
  const connectDialog = page.getByRole("dialog", {
    name: "Choisir ma connexion",
    exact: true,
  });
  await connectDialog.getByRole("combobox").first().selectOption("api:gateway");
  await page.screenshot({
    path: path.join(out, "own-connection.png"),
    fullPage: true,
  });
  await connectDialog
    .getByRole("button", { name: "Utiliser cette connexion", exact: true })
    .click();
  await connectDialog.waitFor({ state: "hidden" });
  assert.equal(sessions.length, previousCount);
  assert.equal(
    sessions.find((value) => value.id === "contributor").access
      .requires_own_binding,
    false,
  );
  assert.equal(await editor.innerText(), "Brouillon avant ma connexion");
  assert.equal(
    await page
      .getByRole("button", { name: "Envoyer la question", exact: true })
      .isDisabled(),
    false,
  );
  checks.push(
    "contributor_readmits_own_api_connection_without_new_session_or_lost_draft",
  );
  await page
    .locator("button.session")
    .filter({ hasText: "Proposition de connaissance" })
    .click();
  for (
    let attempts = 0;
    ![...streams].some((response: any) => response.sid === "analyst");
    attempts++
  ) {
    assert.ok(
      attempts < 100,
      "analyst SSE subscription must be ready before emitting",
    );
    await new Promise((resolve) => setTimeout(resolve, 20));
  }
  const modelWorkBeforeKnowledge = writes.filter((write) =>
    /\/(messages|verify)$/.test(write.url),
  ).length;
  workspacePermissions = [
    "conversation.read",
    "conversation.execute",
    "conversation.share",
    "conversation.rename",
    "conversation.delete",
    "connection.use",
    "document.read",
    "document.upload",
    "knowledge.consult",
    "knowledge.accept",
    "knowledge.propose",
  ];
  knowledge = {
    id: "analyst-proposal",
    kind: "annotation",
    version_id: "analyst-proposal-v1",
    revision: 1,
    state_revision: 1,
    policy_revision: 1,
    status: "proposed",
    category: "warning",
    content: "Proposition à valider par un référent",
    scope: { resource: "data://achats/public/invoice" },
    sources: ["achats"],
    requester_id: "camille",
    session_id: "analyst",
    certification_status: "none",
    policy: { consult: ["*"], exploit: ["*"] },
  };
  emit("analyst", "knowledge.proposed", { id: knowledge.id });
  await page
    .getByRole("button", { name: "Actualiser les disponibilités", exact: true })
    .click();
  await page.getByRole("button", { name: "KM", exact: true }).click();
  assert.equal(
    await page.getByRole("tab", { name: "À certifier", exact: true }).count(),
    0,
  );
  await page
    .getByRole("tab", { name: "Mes propositions", exact: true })
    .click();
  await page
    .getByRole("button", { name: knowledge.content, exact: true })
    .click();
  dialog = page.getByRole("dialog", {
    name: "Fiche d’annotation",
    exact: true,
  });
  assert.equal(
    await dialog
      .getByRole("button", { name: "Certifier pour cet espace", exact: true })
      .count(),
    0,
  );
  await dialog.getByRole("button", { name: "Accepter", exact: true }).click();
  await dialog.waitFor({ state: "hidden" });
  assert.equal(knowledge.status, "personal");
  assert.equal(knowledge.certification_status, "none");
  await page
    .getByRole("tab", { name: "Mes connaissances", exact: true })
    .click();
  await page
    .getByRole("button", { name: knowledge.content, exact: true })
    .click();
  await dialog.waitFor({ state: "visible" });
  assert.equal(
    await dialog
      .getByRole("button", { name: "Certifier pour cet espace", exact: true })
      .count(),
    0,
  );
  const deniedCertification = await page.request.post(
    backend +
      "/api/v1/workspaces/business/knowledge/analyst-proposal/certification",
    {
      data: {
        action: "certify",
        version_id: knowledge.version_id,
        expected_revision: knowledge.state_revision,
        idempotency_key: "analyst-certification-denied",
      },
    },
  );
  assert.equal(deniedCertification.status(), 403);
  assert.equal(knowledge.certification_status, "none");
  await page.keyboard.press("Escape");
  await dialog.waitFor({ state: "hidden" });
  workspacePermissions.push("knowledge.review", "knowledge.certify");
  await page
    .getByRole("button", { name: "Actualiser les disponibilités", exact: true })
    .click();
  await page.getByRole("tab", { name: "À certifier", exact: true }).click();
  await page
    .getByRole("button", { name: knowledge.content, exact: true })
    .click();
  await dialog
    .getByRole("button", { name: "Certifier pour cet espace", exact: true })
    .click();
  await dialog.waitFor({ state: "hidden" });
  assert.equal(knowledge.certification_status, "certified");
  const knowledgeWrites = writes.filter((write) =>
    write.url.includes("/knowledge/analyst-proposal/"),
  );
  assert.deepEqual(
    knowledgeWrites.map((write) => write.body.action),
    ["accept", "certify", "certify"],
  );
  assert.deepEqual(
    knowledgeWrites.map((write) => write.body.expected_revision),
    [1, 2, 2],
  );
  assert.ok(
    knowledgeWrites.every(
      (write) =>
        write.body.version_id === "analyst-proposal-v1" &&
        typeof write.body.idempotency_key === "string" &&
        write.body.idempotency_key.length > 0,
    ),
  );
  assert.equal(
    writes.filter((write) => /\/(messages|verify)$/.test(write.url)).length,
    modelWorkBeforeKnowledge,
  );
  checks.push(
    "knowledge_acceptance_is_personal_and_certification_follows_current_permission_without_model_call",
  );
  await page
    .locator("button.session")
    .filter({ hasText: "Rapport partagé" })
    .click();
  await page
    .getByText("Conversation partagée en lecture.", { exact: true })
    .waitFor();
  assert.equal(await editor.getAttribute("contenteditable"), "false");
  await page
    .getByRole("button", { name: "Actions de la conversation" })
    .click();
  assert.equal(
    await page.getByRole("menuitem", { name: /Renommer/ }).count(),
    0,
  );
  await page
    .getByRole("menuitem", { name: "Quitter la conversation", exact: true })
    .waitFor();
  await page.keyboard.press("Escape");
  checks.push(
    "shared_reader_has_no_composer_rename_or_shared_credential_action",
  );
  knowledge = {
    id: "shared-proposal",
    kind: "annotation",
    version_id: "shared-proposal-v1",
    revision: 1,
    state_revision: 1,
    policy_revision: 1,
    status: "proposed",
    category: "warning",
    content: "Connaissance partagée à confirmer",
    scope: { resource: "data://achats/public/invoice" },
    sources: ["achats"],
    requester_id: "alex",
    session_id: "reader",
    certification_status: "none",
  };
  emit("reader", "knowledge.proposed", { id: knowledge.id });
  emit("reader", "consent.requested", {
    id: "another-actor-decision",
    fingerprint: "a".repeat(64),
    actor_user_id: "alex",
    expires_at: Date.now() / 1000 + 300,
    status: "pending",
    content: { message: "Publication d’Alex" },
  });
  await page
    .getByText(
      "La confirmation est attendue du membre à l’origine de l’analyse.",
      { exact: true },
    )
    .waitFor();
  assert.equal(
    await page
      .getByRole("button", { name: "Confirmer cette action", exact: true })
      .count(),
    0,
  );
  assert.equal(
    await page
      .getByRole("button", { name: "Enregistrer", exact: true })
      .count(),
    0,
  );
  assert.equal(
    await page
      .getByRole("button", { name: "Certifier pour cet espace", exact: true })
      .count(),
    0,
  );
  assert.equal(
    await page.getByText(knowledge.content, { exact: true }).count(),
    0,
  );
  const readerKnowledgeWrites = writes.filter((write) =>
    write.url.includes("/knowledge/"),
  ).length;
  assert.equal(readerKnowledgeWrites, knowledgeWrites.length);
  for (const action of ["accept", "certify"]) {
    const denied = await page.request.post(
      backend +
        `/api/v1/workspaces/business/knowledge/${knowledge.id}/${action === "accept" ? "decisions" : "certification"}`,
      {
        data: {
          action,
          version_id: knowledge.version_id,
          expected_revision: knowledge.state_revision,
          idempotency_key: `reader-other-actor-${action}`,
        },
      },
    );
    assert.equal(denied.status(), 403);
  }
  assert.equal(knowledge.requester_id, "alex");
  assert.equal(knowledge.status, "proposed");
  assert.equal(knowledge.certification_status, "none");
  assert.equal(knowledge.state_revision, 1);
  await page
    .getByRole("button", { name: "Actions de la conversation" })
    .click();
  assert.notEqual(
    await page
      .getByRole("menuitem", { name: "Quitter la conversation", exact: true })
      .getAttribute("aria-disabled"),
    "true",
  );
  await page.keyboard.press("Escape");
  checks.push(
    "reader_cannot_confirm_or_publish_and_may_leave_while_another_member_works",
  );
  revoked = true;
  for (const response of streams)
    if ((response as any).sid === "reader") {
      response.write(
        'event: presentation.invalidated\ndata: {"code":"membership_revoked"}\n\n',
      );
      response.write(
        `data: ${JSON.stringify({ sequence: ++sequence, session_id: "reader", task_id: "late", type: "assistant.delta", payload: { message_id: "leak", channel: "final", text: "Réponse tardive interdite" }, created_at: 1 })}\n\n`,
      );
      response.end();
    }
  await page.getByRole("heading", { name: /Data Explorer/ }).waitFor();
  assert.equal(
    await page.getByText("Réponse tardive interdite", { exact: true }).count(),
    0,
  );
  assert.equal(
    await page
      .locator("button.session")
      .filter({ hasText: "Rapport partagé" })
      .count(),
    0,
  );
  checks.push(
    "revocation_control_discards_late_stream_frames_and_clears_private_view",
  );
  nativeReady = true;
  preferNative = true;
  const nativeConversation = {
    ...session("native-owned", "Échange abonnement"),
    provider: "codex",
    account_id: "personal",
    connection_id: undefined,
    selection: {
      provider_instance_id: "native",
      model_id: "native-model",
      model_options: { reasoning_effort: "high" },
      catalog_revision: "collaboration-v1",
    },
  };
  sessions.unshift(nativeConversation);
  emit("native-owned", "assistant.final", {
    message_id: "native-history",
    channel: "final",
    text: "Historique abonnement privé",
    complete: true,
  });
  await page.reload();
  await page
    .getByRole("button", { name: "Nouvelle conversation", exact: true })
    .first()
    .click();
  const nativeDefaultDialog = page.getByRole("dialog", {
    name: "Nouvelle conversation",
    exact: true,
  });
  await nativeDefaultDialog
    .getByRole("button", { name: "Codex sélectionné", exact: true })
    .waitFor();
  assert.equal(
    await nativeDefaultDialog.getByRole("combobox").first().inputValue(),
    'native:["codex","personal"]',
  );
  assert.match(
    await nativeDefaultDialog.getByRole("combobox").first().innerText(),
    /API entreprise/,
  );
  await nativeDefaultDialog
    .getByText("Compte IA personnel · abonnement", { exact: true })
    .waitFor();
  await nativeDefaultDialog
    .getByRole("button", { name: "Réglages : max", exact: true })
    .waitFor();
  await page.screenshot({
    path: path.join(out, "hybrid-default-keeps-native.png"),
    fullPage: true,
  });
  await page.keyboard.press("Escape");
  checks.push(
    "adding_paid_api_preserves_an_admitted_native_administrator_default",
  );
  await page
    .locator("button.session")
    .filter({ hasText: "Échange abonnement" })
    .click();
  await page
    .getByText("Historique abonnement privé", { exact: true })
    .waitFor();
  const nativeDraft = "Brouillon natif privé";
  await page.getByTestId("composer-editor").fill(nativeDraft);
  const nativeWrites = writes.length;
  await page
    .getByRole("button", { name: "Codex sélectionné", exact: true })
    .click();
  await page
    .getByRole("menuitem", {
      name: "Nouvelle conversation avec une autre connexion",
      exact: true,
    })
    .click();
  const apiFromNative = page.getByRole("dialog", {
    name: "Nouvelle conversation",
    exact: true,
  });
  await apiFromNative.getByRole("combobox").first().selectOption("api:gateway");
  await apiFromNative
    .getByRole("button", { name: "GPT Astra", exact: true })
    .waitFor();
  assert.equal(writes.length, nativeWrites);
  await page.screenshot({
    path: path.join(out, "native-to-api-connection.png"),
    fullPage: true,
  });
  await apiFromNative
    .getByRole("button", { name: "Ouvrir la conversation", exact: true })
    .click();
  await apiFromNative.waitFor({ state: "hidden" });
  assert.equal(
    (await page.getByTestId("composer-editor").innerText()).trim(),
    "",
  );
  assert.equal(
    await page
      .getByText("Historique abonnement privé", { exact: true })
      .count(),
    0,
  );
  const apiCreate = writes.slice(nativeWrites);
  assert.equal(apiCreate.length, 1);
  assert.equal(apiCreate[0].url, "/api/v1/sessions");
  assert.equal(apiCreate[0].body.connection_id, "gateway");
  assert.equal(apiCreate[0].body.account_id, undefined);
  assert.equal(apiCreate[0].body.history, undefined);
  assert.equal(apiCreate[0].body.messages, undefined);
  assert.equal(apiCreate[0].body.text, undefined);
  await page.screenshot({
    path: path.join(out, "native-to-api-isolated-conversation.png"),
    fullPage: true,
  });
  await page
    .locator("button.session")
    .filter({ hasText: "Échange abonnement" })
    .click();
  await page
    .getByText("Historique abonnement privé", { exact: true })
    .waitFor();
  assert.equal(
    await page.getByTestId("composer-editor").innerText(),
    nativeDraft,
  );
  assert.equal(nativeConversation.selection.provider_instance_id, "native");
  checks.push(
    "native_to_api_explicit_creation_keeps_histories_drafts_and_native_binding_isolated",
  );
  sessions = sessions.filter((item) => item.id !== "native-owned");
  nativeReady = false;
  preferNative = false;
  nativeVisible = false;
  secretMissing = false;
  await page.reload();
  await page
    .getByRole("button", { name: "Nouvelle conversation", exact: true })
    .first()
    .click();
  dialog = page.getByRole("dialog", {
    name: "Nouvelle conversation",
    exact: true,
  });
  await dialog.getByRole("combobox").first().selectOption("api:gateway");
  assert.equal(
    await dialog
      .getByRole("button", { name: "Ouvrir la conversation" })
      .isDisabled(),
    false,
  );
  checks.push("enterprise_api_is_usable_with_zero_personal_oauth_accounts");
  await page.keyboard.press("Escape");
  await page
    .locator("button.session")
    .filter({ hasText: "Analyse achats" })
    .click();
  await editor.fill("Brouillon privé Camille");
  emit("owner", "assistant.final", {
    message_id: "private-history",
    channel: "final",
    text: "Historique privé Camille",
    complete: true,
  });
  await page.getByText("Historique privé Camille", { exact: true }).waitFor();
  const previousStreams = [...streams].filter(
    (response) => (response as any).sid === "owner",
  );
  currentUser = "zoe";
  await page
    .getByRole("button", { name: "Actualiser les disponibilités", exact: true })
    .click();
  await page.getByRole("heading", { name: "Zoé", exact: true }).waitFor();
  for (const response of previousStreams)
    response.write(
      `data: ${JSON.stringify({
        sequence: ++sequence,
        session_id: "owner",
        type: "assistant.delta",
        task_id: "old",
        payload: {
          message_id: "old-identity",
          channel: "final",
          text: "Ancienne identité tardive",
        },
        created_at: 1,
      })}\n\n`,
    );
  assert.equal(
    await page.getByText("Historique privé Camille", { exact: true }).count(),
    0,
  );
  assert.equal(
    await page.getByText("Ancienne identité tardive", { exact: true }).count(),
    0,
  );
  assert.equal(await page.locator("button.session").count(), 0);
  checks.push(
    "identity_change_removes_history_drafts_sessions_and_old_live_stream",
  );
  assert.equal(loginCalls, 0);
  assert.deepEqual(errors, []);
  await writeFile(
    path.join(out, "result.json"),
    JSON.stringify(
      {
        status: "passed",
        scope:
          "Built renderer with deterministic backend fixtures; no external provider or source",
        checks,
        writes,
      },
      null,
      2,
    ),
  );
  console.log(JSON.stringify({ status: "passed", checks }));
} catch (error) {
  await page.screenshot({
    path: path.join(out, "failure.png"),
    fullPage: true,
  });
  throw error;
} finally {
  await browser.close();
  for (const stream of streams) stream.end();
  server.closeAllConnections();
  await new Promise<void>((resolve) => server.close(() => resolve()));
}
