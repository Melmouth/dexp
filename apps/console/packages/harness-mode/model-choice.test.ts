import { test } from "node:test";
import assert from "node:assert/strict";
import {
  nextModelOptions,
  selectionRevision,
  toModelChoice,
  changeModelOption,
  normalizedModelOptions,
} from "./model-choice";
const option = {
  id: "reasoning_effort",
  label: "Réflexion",
  type: "select" as const,
  default: "high",
  options: [
    { value: "high", label: "High" },
    { value: "max", label: "Max" },
  ],
};
const selected = {
  catalog_revision: "fixture",
  provider_instance_id: "codex",
  model_id: "a",
  model_options: { reasoning_effort: "max" },
};
test("model switch preserves compatible settings only within the same backend instance", () => {
  assert.deepEqual(nextModelOptions(selected, "codex", [option]), {
    reasoning_effort: "max",
  });
  assert.deepEqual(nextModelOptions(selected, "other", [option]), {
    reasoning_effort: "high",
  });
  assert.deepEqual(
    nextModelOptions(
      { ...selected, model_options: { reasoning_effort: "ultra" } },
      "codex",
      [option],
    ),
    { reasoning_effort: "high" },
  );
  assert.deepEqual(nextModelOptions(selected, "codex", []), {});
});

test("mode and effort changes remove inactive advanced options before submitting without mutating prior state", () => {
  const options = [
    {
      ...option,
      default: "none",
      options: ["none", "high", "max"].map((value) => ({
        value,
        label: value,
      })),
    },
    {
      id: "reasoning_mode",
      label: "Mode",
      type: "select" as const,
      default: "standard",
      options: ["standard", "pro"].map((value) => ({ value, label: value })),
    },
    {
      id: "temperature",
      label: "Température",
      type: "number" as const,
      min: 0,
      max: 1,
      step: 0.1,
      default: 0.5,
      available_when: { reasoning_effort: ["none"] },
    },
  ];
  const prior = {
    ...selected,
    model_options: {
      reasoning_effort: "none",
      reasoning_mode: "standard",
      temperature: 0.7,
    },
  };
  const changed = changeModelOption(prior, options, "reasoning_effort", "max");
  assert.deepEqual(changed.model_options, {
    reasoning_effort: "max",
    reasoning_mode: "standard",
  });
  assert.equal(prior.model_options.temperature, 0.7);
  assert.deepEqual(
    changeModelOption(changed, options, "reasoning_mode", "pro").model_options,
    { reasoning_effort: "max", reasoning_mode: "pro" },
  );
  assert.deepEqual(normalizedModelOptions(options, { invented: true }), {
    reasoning_effort: "none",
    reasoning_mode: "standard",
    temperature: 0.5,
  });
  assert.deepEqual(nextModelOptions(changed, "codex", []), {});
});

test("effort changes project server selections onto the closed HTTP request without changing the model", () => {
  const response = {
    ...selected,
    driver_kind: "codex",
    qualification_sha256: "server-only-proof",
    requested: selected,
    effective: { ...selected, status: "submitted_not_confirmed" },
  };
  assert.deepEqual(toModelChoice(response), selected);
  for (const effort of ["low", "medium", "high", "xhigh", "max"]) {
    const next = { ...response, model_options: { reasoning_effort: effort } };
    assert.deepEqual(selectionRevision("personal", next), {
      ...selected,
      account_id: "personal",
      model_options: { reasoning_effort: effort },
    });
    assert.equal(response.model_options.reasoning_effort, "max");
    assert.notEqual(
      toModelChoice(response).model_options,
      response.model_options,
    );
  }
});
