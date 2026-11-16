import assert from "node:assert/strict";
import test from "node:test";
import { conversationDocumentLink } from "./document-links";
import type { ConversationOutput, MessageDocument } from "./documents";

const origin = "http://127.0.0.1:18780";
function output(id: string, task: string, version: number): ConversationOutput {
  return {
    id,
    task_id: task,
    name: "synthese_flux_acheteurs.pdf",
    path: "output/synthese_flux_acheteurs.pdf",
    path_version: version,
    bytes: 42,
    url: `/api/v1/artifacts/${id}/content`,
  };
}
const current = output("a".repeat(32), "current", 2);
const prior = output("b".repeat(32), "previous", 1);

test("the exact historical output link resolves to its authenticated conversation download", () => {
  for (const href of [
    "output/synthese_flux_acheteurs.pdf",
    "./output/synthese_flux_acheteurs.pdf",
    "/output/synthese_flux_acheteurs.pdf",
    `${origin}/output/synthese_flux_acheteurs.pdf`,
    current.url,
    `${origin}${current.url}`,
  ]) {
    assert.deepEqual(conversationDocumentLink(href, origin, [current]), {
      url: current.url,
      name: current.name,
    });
  }
});

test("path links bind to their originating task and never silently choose another version", () => {
  const later = output("c".repeat(32), "current", 3);
  assert.deepEqual(
    conversationDocumentLink(
      current.path!,
      origin,
      [prior, current, later],
      [],
      "current",
    ),
    { url: later.url, name: later.name },
  );
  assert.deepEqual(
    conversationDocumentLink(
      current.path!,
      origin,
      [prior, current, later],
      [],
      "previous",
    ),
    { url: prior.url, name: prior.name },
  );
  assert.equal(
    conversationDocumentLink(current.path!, origin, [prior, current]),
    null,
  );
  assert.equal(
    conversationDocumentLink(
      current.path!,
      origin,
      [prior, current],
      [],
      "unknown",
    ),
    null,
  );
  assert.deepEqual(
    conversationDocumentLink(prior.url, origin, [prior, current]),
    {
      url: prior.url,
      name: prior.name,
    },
  );
});

test("legacy publications can be identified by their sole authorized file name", () => {
  const legacy: ConversationOutput = {
    ...current,
    path: undefined,
    path_version: undefined,
  };
  assert.deepEqual(conversationDocumentLink(current.path!, origin, [legacy]), {
    url: legacy.url,
    name: legacy.name,
  });
  assert.deepEqual(conversationDocumentLink(current.name, origin, [legacy]), {
    url: legacy.url,
    name: legacy.name,
  });
  assert.equal(
    conversationDocumentLink(
      "output/other/synthese_flux_acheteurs.pdf",
      origin,
      [legacy],
    ),
    null,
  );
});

test("a basename shared by different output paths cannot choose a path by version number", () => {
  const left = {
    ...current,
    path: "output/left/synthese_flux_acheteurs.pdf",
    path_version: 99,
  };
  const right = {
    ...current,
    id: "f".repeat(32),
    path: "output/right/synthese_flux_acheteurs.pdf",
    path_version: 1,
    url: `/api/v1/artifacts/${"f".repeat(32)}/content`,
  };
  assert.equal(
    conversationDocumentLink(
      current.name,
      origin,
      [left, right],
      [],
      "current",
    ),
    null,
  );
  assert.deepEqual(
    conversationDocumentLink(left.path, origin, [left, right], [], "current"),
    { url: left.url, name: left.name },
  );
  const legacy = { ...current, path: undefined, path_version: undefined };
  assert.equal(
    conversationDocumentLink(
      current.name,
      origin,
      [legacy, current],
      [],
      "current",
    ),
    null,
  );
  assert.equal(
    conversationDocumentLink(
      current.path!,
      origin,
      [legacy, current],
      [],
      "current",
    ),
    null,
  );
});

test("known input and PDF source IDs use the protected document endpoint", () => {
  const input: MessageDocument = {
    id: "d".repeat(32),
    name: "Règles achats.md",
    format: "md",
  };
  const url = `/api/v1/documents/${input.id}/content`;
  for (const href of [url, `input/${input.id}.md`, input.name]) {
    assert.deepEqual(conversationDocumentLink(href, origin, [], [input]), {
      url,
      name: input.name,
    });
  }
  assert.deepEqual(
    conversationDocumentLink(url, origin, [
      { ...current, source_document_id: input.id },
    ]),
    { url, name: undefined },
  );
  assert.deepEqual(
    conversationDocumentLink(input.name, origin, [], [input, input]),
    { url, name: input.name },
  );
  assert.equal(
    conversationDocumentLink(
      input.name,
      origin,
      [],
      [input, { ...input, id: "e".repeat(32) }],
    ),
    null,
  );
  assert.equal(
    conversationDocumentLink(
      `input/${input.id}.extracted.md`,
      origin,
      [],
      [input],
    ),
    null,
  );
});

test("a bare name shared by an input and an output cannot choose either document", () => {
  const input: MessageDocument = {
    id: "d".repeat(32),
    name: current.name,
    format: "pdf",
  };
  for (const task of [undefined, "current", "previous"])
    assert.equal(
      conversationDocumentLink(current.name, origin, [current], [input], task),
      null,
    );
  assert.deepEqual(
    conversationDocumentLink(
      current.path!,
      origin,
      [current],
      [input],
      "current",
    ),
    { url: current.url, name: current.name },
  );
  assert.deepEqual(
    conversationDocumentLink(
      `input/${input.id}.pdf`,
      origin,
      [current],
      [input],
    ),
    { url: `/api/v1/documents/${input.id}/content`, name: input.name },
  );
});

test("ambiguous outputs cannot fall back to an input with the same bare name", () => {
  const input: MessageDocument = {
    id: "d".repeat(32),
    name: current.name,
    format: "pdf",
  };
  const left = { ...current, path: `output/left/${current.name}` };
  const right = { ...prior, path: `output/right/${prior.name}` };
  for (const task of [undefined, "current", "previous", "unknown"])
    assert.equal(
      conversationDocumentLink(
        current.name,
        origin,
        [left, right],
        [input],
        task,
      ),
      null,
    );
});

test("unknown file IDs and unsafe document paths cannot become working download links", () => {
  for (const path of [
    `/api/v1/artifacts/${"f".repeat(32)}/content`,
    `/api/v1/documents/${"f".repeat(32)}/content`,
    "output/unknown.pdf",
    "output/../synthese_flux_acheteurs.pdf",
    "output/%2e%2e/synthese_flux_acheteurs.pdf",
    "output//synthese_flux_acheteurs.pdf",
    "output/synthese_flux_acheteurs.pdf?copy=1",
    "output/synthese_flux_acheteurs.pdf#page=1",
    "output/%00synthese_flux_acheteurs.pdf",
    `${origin}${current.url}?copy=1`,
    `${origin}/output/synthese_flux_acheteurs.pdf#page=1`,
    "output%2f..%2fsynthese_flux_acheteurs.pdf",
  ])
    assert.equal(conversationDocumentLink(path, origin, [current]), null, path);
});

test("URL-encoded file names resolve only through matching authorized names", () => {
  const item = {
    ...current,
    name: "Synthèse achats.pdf",
    path: "output/Synthèse achats.pdf",
  };
  for (const href of [
    "output/Synth%C3%A8se%20achats.pdf",
    "Synth%C3%A8se%20achats.pdf",
  ]) {
    assert.deepEqual(conversationDocumentLink(href, origin, [item]), {
      url: item.url,
      name: item.name,
    });
  }
});

test("ordinary web links keep their original handling", () => {
  for (const href of [
    "https://example.com/reports",
    `https://example.com${current.url}`,
    "https://example.com/output/synthese_flux_acheteurs.pdf",
    "/console/",
    "README.md",
    "javascript:alert(1)",
  ])
    assert.equal(
      conversationDocumentLink(href, origin, [current]),
      undefined,
      href,
    );
});
