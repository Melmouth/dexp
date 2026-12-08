import assert from "node:assert/strict";
import { test } from "node:test";
import {
  knowledgeRelationCardinality,
  relationCardinalityLabel,
  type KnowledgeItem,
  type KnowledgeRelationCardinality,
} from "./knowledge";

const relation: KnowledgeItem = {
  id: "relation",
  kind: "relation",
  version_id: "current-version",
  revision: 2,
  state_revision: 2,
  policy_revision: 1,
  status: "proposed",
  content: { cardinality: "unknown", source: "invoices", target: "suppliers" },
  scope: {},
  sources: ["warehouse"],
  requester_id: "requester",
  certification_status: "none",
  capabilities: {},
};
const projection: KnowledgeRelationCardinality = {
  expected: "unknown",
  status: "observed",
  observation: {
    reference: "internal-validation",
    cardinality: "N:1",
    version_id: "current-version",
    relation_revision: "revision-fingerprint",
    measured_at: "2026-11-16T09:30:00Z",
    validation_status: "valid",
    current_version: true,
    scope: {
      population: "invoices_2026",
      source: "warehouse.billing.invoices",
      target: "warehouse.billing.suppliers",
      source_rows: 12,
      target_rows: 3,
      source_grain: ["invoice_id"],
      target_grain: ["supplier_sk"],
      keys: [{ source: "supplier_id", target: "supplier_id" }],
      predicate: {
        op: "eq",
        left: "organisation_id",
        right: "organisation_id",
      },
    },
    freshness: "not_assumed",
  },
  can_complete: false,
};

test("unknown expected cardinality stays distinct from an observed many-to-one relation", () => {
  const item = { ...relation, relation_cardinality: projection };
  const original = JSON.stringify(item);
  const display = knowledgeRelationCardinality(item)!;
  assert.equal(display.expected, "Non définie");
  assert.equal(display.observed, "Plusieurs vers un (N:1)");
  assert.equal(display.statusLabel, "Mesurée sur le périmètre contrôlé");
  assert.equal(display.measuredAt?.toISOString(), "2026-11-16T09:30:00.000Z");
  assert.deepEqual(display.scope, projection.observation!.scope);
  assert.equal(JSON.stringify(item), original);
  assert.doesNotMatch(
    JSON.stringify(display),
    /internal-validation|revision-fingerprint/,
  );
});

test("old-server records and arbitrary evidence never create a measured cardinality", () => {
  const item = {
    ...relation,
    content: {
      ...(relation.content as object),
      cardinality: "many_to_one",
      evidence: {
        observed_cardinality: "1:1",
        measured_at: "2026-11-16T09:30:00Z",
      },
    },
    provenance: { support: { observed_cardinality: "N:M" } },
  };
  const display = knowledgeRelationCardinality(item)!;
  assert.equal(display.expected, "Plusieurs vers un (N:1)");
  assert.equal(display.observed, "Non mesurée");
  assert.equal(display.status, "unmeasured");
  assert.equal(display.scope, null);
  assert.equal(display.measuredAt, null);
});

test("previous-version and inconclusive controls remain distinguishable from a current result", () => {
  const observation = projection.observation!;
  const previous = knowledgeRelationCardinality({
    ...relation,
    relation_cardinality: {
      ...projection,
      status: "previous_version",
      observation: {
        ...observation,
        version_id: "old-version",
        current_version: false,
      },
    },
  })!;
  assert.equal(previous.statusLabel, "Contrôle d’une version antérieure");
  assert.equal(previous.observed, "Plusieurs vers un (N:1)");
  const incomplete = knowledgeRelationCardinality({
    ...relation,
    relation_cardinality: {
      ...projection,
      status: "inconclusive",
      observation: {
        ...observation,
        cardinality: "unknown",
        validation_status: "incomplete",
        measured_at: "invalid",
      },
    },
  })!;
  assert.equal(incomplete.statusLabel, "Contrôle non concluant");
  assert.equal(incomplete.observed, "Non déterminée");
  assert.equal(incomplete.measuredAt, null);
});

test("compatibility and contradiction use the server assessment rather than string inequality", () => {
  const compatible = knowledgeRelationCardinality({
    ...relation,
    relation_cardinality: {
      ...projection,
      expected: "N:1",
      observation: { ...projection.observation!, cardinality: "1:1" },
    },
  })!;
  assert.equal(compatible.status, "observed");
  const otherAnomalies = knowledgeRelationCardinality({
    ...relation,
    relation_cardinality: {
      ...projection,
      observation: { ...projection.observation!, validation_status: "invalid" },
    },
  })!;
  assert.equal(otherAnomalies.status, "observed");
  assert.equal(otherAnomalies.validationLabel, "Anomalies détectées");
  const incompatible = knowledgeRelationCardinality({
    ...relation,
    relation_cardinality: {
      ...projection,
      expected: "1:1",
      status: "contradictory",
    },
  })!;
  assert.equal(incompatible.statusLabel, "Écart avec la cardinalité attendue");
});

test("labels cover all canonical cardinalities and do not add relation fields to annotations", () => {
  assert.equal(relationCardinalityLabel("1:1"), "Un vers un (1:1)");
  assert.equal(relationCardinalityLabel("1:N"), "Un vers plusieurs (1:N)");
  assert.equal(
    relationCardinalityLabel("N:M"),
    "Plusieurs vers plusieurs (N:M)",
  );
  assert.equal(relationCardinalityLabel(undefined), "Non définie");
  assert.equal(
    knowledgeRelationCardinality({ ...relation, kind: "annotation" }),
    null,
  );
});

test("server timestamps in seconds and snapshot populations render with their actual meaning", () => {
  const display = knowledgeRelationCardinality({
    ...relation,
    relation_cardinality: {
      ...projection,
      observation: {
        ...projection.observation!,
        measured_at: Date.parse("2026-11-16T09:30:00Z") / 1000,
        scope: {
          ...projection.observation!.scope,
          population: "all_visible_rows_in_execution_snapshot",
        },
      },
    },
  })!;
  assert.equal(display.measuredAt?.toISOString(), "2026-11-16T09:30:00.000Z");
  assert.equal(
    display.scope?.population,
    "Toutes les lignes visibles lors du contrôle",
  );
});
