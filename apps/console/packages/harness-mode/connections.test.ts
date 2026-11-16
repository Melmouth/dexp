import { test } from "node:test";
import assert from "node:assert/strict";
import {
  connectionCatalog,
  connectionReason,
  workConnections,
  defaultWorkConnection,
} from "./connections";
import { selectionRevision } from "./model-choice";
import type { ModelCatalog } from "./contracts";

const model = {
  id: "explicit-model",
  label: "Model",
  qualified: true,
  options: [],
};
const catalog: ModelCatalog = {
  presentation_version: 2,
  catalog_revision: "configured",
  defaults: null,
  instances: [
    {
      id: "company-gateway",
      driver_kind: "litellm",
      label: "Entreprise",
      connection_mode: "enterprise_api",
      billing_mode: "enterprise_api",
      connection_id: "connection-a",
      status: "ready",
      models: [model],
    },
    {
      id: "personal-native",
      driver_kind: "codex",
      label: "Codex",
      connection_mode: "native_subscription",
      billing_mode: "subscription",
      status: "ready",
      models: [model],
    },
  ],
};

test("enterprise API can be selected without a personal OAuth account", () => {
  const choices = workConnections([], "A", [], catalog);
  assert.equal(choices.length, 1);
  assert.equal(choices[0].connection_id, "connection-a");
  assert.equal(choices[0].enabled, true);
  assert.equal(choices[0].account_id, undefined);
  assert.deepEqual(
    connectionCatalog(catalog, choices[0])?.instances.map((i) => i.id),
    ["company-gateway"],
  );
  assert.deepEqual(
    selectionRevision(
      "",
      {
        provider_instance_id: "company-gateway",
        model_id: model.id,
        catalog_revision: "configured",
        model_options: {},
      },
      "connection-a",
    ),
    {
      provider_instance_id: "company-gateway",
      model_id: model.id,
      catalog_revision: "configured",
      model_options: {},
      connection_id: "connection-a",
    },
  );
});

test("an admitted native administrator default is not replaced when a paid API connection is added", () => {
  const values = workConnections(
    [{ account_id: "mine", provider: "codex", status: "connected" }],
    "A",
    [{ id: "codex", status: "ready" }],
    catalog,
  );
  const native = values.find((choice) => choice.kind === "native")!;
  const configured = {
    ...catalog,
    defaults: {
      provider_instance_id: "personal-native",
      model_id: model.id,
      model_options: {},
      catalog_revision: "configured",
    },
  };
  assert.equal(defaultWorkConnection(values, configured), native.id);
  assert.equal(
    defaultWorkConnection(values, {
      ...configured,
      defaults: {
        ...configured.defaults,
        provider_instance_id: "company-gateway",
      },
    }),
    "api:company-gateway",
  );
  assert.equal(
    defaultWorkConnection(
      values.map((choice) => ({ ...choice, enabled: choice.kind === "api" })),
      configured,
    ),
    "api:company-gateway",
  );
});

test("connected native identities stay visible when execution is unavailable without permitting execution", () => {
  const choices = workConnections(
    [{ account_id: "mine", provider: "codex", status: "connected" }],
    "A",
    [
      {
        id: "codex",
        status: "unavailable",
        reason: "catalog_qualification_mismatch",
      },
    ],
    catalog,
  );
  const native = choices.find((c) => c.kind === "native")!;
  assert.equal(native.status, "connected");
  assert.equal(native.enabled, false);
  assert.match(connectionReason(native.reason), /administrateur/);
  assert.deepEqual(
    connectionCatalog(catalog, native)?.instances.map((i) => i.id),
    ["personal-native"],
  );
});

test("source workspace changes remove personal identities and gateway failures never select the native account", () => {
  const accounts = [
    {
      account_id: "mine",
      provider: "codex",
      status: "connected",
      workspace_id: "A",
    },
  ];
  const unavailable = {
    ...catalog,
    instances: catalog.instances
      .filter((i) => i.connection_mode === "enterprise_api")
      .map((i) => ({
        ...i,
        status: "unavailable",
        reason: "secret_unavailable",
      })),
  };
  const choices = workConnections(accounts, "B", [], unavailable);
  assert.equal(choices.length, 1);
  assert.equal(choices[0].enabled, false);
  assert.equal(choices[0].kind, "api");
});
