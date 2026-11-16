import test from "node:test";
import assert from "node:assert/strict";
import {
  catalogGroups,
  modelSettingsSummary,
  modelUnavailableReason,
} from "./model-catalog";
import type { CatalogModel, ModelCatalog } from "./contracts";

const reasoning = {
  id: "reasoning_effort",
  role: "reasoning",
  label: "Raisonnement",
  type: "select" as const,
  default: "medium",
  options: ["low", "medium", "high", "max"].map((value) => ({
    value,
    label: value,
  })),
};
const conversation: CatalogModel = {
  id: "gpt-6.1-sol",
  label: "GPT 6.1 Sol",
  group: "Conversation",
  qualified: true,
  availability: "unknown",
  options: [reasoning],
};
const catalog: ModelCatalog = {
  presentation_version: 2,
  catalog_revision: "v1",
  defaults: null,
  instances: [
    {
      id: "gateway",
      driver_kind: "litellm",
      label: "Passerelle entreprise",
      connection_mode: "enterprise_api",
      billing_mode: "metered",
      status: "ready",
      models: [
        conversation,
        {
          id: "image-latest",
          label: "Image",
          group: "Images",
          qualified: false,
          harness_compatible: false,
          disabled_reason: "unsupported_modality",
          options: [],
        },
        {
          id: "older-chat",
          label: "Ancien modèle",
          group: "Archives",
          qualified: false,
          lifecycle: "retired",
          options: [],
        },
      ],
    },
  ],
};

test("configuration models are grouped and searchable by identifier, label or family without mutation", () => {
  const before = JSON.stringify(catalog);
  assert.deepEqual(
    catalogGroups(catalog, "").map((group) => group.label),
    ["Conversation", "Images", "Archives"],
  );
  for (const query of ["gpt6.1sol", "GPT 6.1", "conversation"])
    assert.deepEqual(
      catalogGroups(catalog, query).flatMap((group) =>
        group.models.map((model) => model.id),
      ),
      [conversation.id],
    );
  assert.equal(catalogGroups(catalog, "introuvable").length, 0);
  assert.equal(JSON.stringify(catalog), before);
});

test("unknown entitlement is not an invented failure, while unsupported or retired models stay explicitly unavailable", () => {
  const instance = catalog.instances[0];
  assert.equal(modelUnavailableReason(instance, conversation), null);
  assert.match(
    modelUnavailableReason(instance, instance.models[1])!,
    /autre usage/,
  );
  assert.match(modelUnavailableReason(instance, instance.models[2])!, /retiré/);
  assert.match(
    modelUnavailableReason(instance, {
      ...conversation,
      availability: "unavailable",
    })!,
    /pas disponible/,
  );
  assert.match(
    modelUnavailableReason(
      {
        ...instance,
        status: "unavailable",
        reason: "api_credential_unavailable",
      },
      conversation,
    )!,
    /administrateur/,
  );
  assert.doesNotMatch(
    modelUnavailableReason(instance, {
      ...conversation,
      disabled_reason: "internal_secret_path_error",
    })!,
    /internal_secret/,
  );
});

test("thinking mode and effort stay independent and native effort-only presentation is preserved", () => {
  const value = {
    provider_instance_id: "gateway",
    model_id: conversation.id,
    model_options: { reasoning_effort: "max", reasoning_mode: "pro" },
    catalog_revision: "v1",
  };
  assert.equal(modelSettingsSummary(conversation, value), "max");
  const pro = {
    ...conversation,
    options: [
      {
        id: "reasoning_mode",
        role: "reasoning_mode",
        label: "Mode",
        type: "select" as const,
        default: "standard",
        options: [
          { value: "standard", label: "Standard" },
          { value: "pro", label: "Pro" },
        ],
      },
      reasoning,
    ],
  };
  assert.equal(modelSettingsSummary(pro, value), "Pro · max");
  assert.equal(
    modelSettingsSummary({ ...conversation, options: [] }, value),
    null,
  );
});
