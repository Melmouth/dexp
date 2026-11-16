import { test } from "node:test";
import assert from "node:assert/strict";
import {
  documentMention,
  mentionQuery,
  mentionedDocumentNames,
  matchingDocuments,
  resolveDocumentMentions,
} from "./document-mentions";
import type { ConversationDocument } from "./documents";
const doc = (
  id: string,
  name: string,
  extraction_status: ConversationDocument["extraction_status"] = "ready",
) => ({ id, name, extraction_status }) as ConversationDocument;
test("document references preserve names, brace escapes and email text", () => {
  const name = "Achats } et \\ sources.pdf";
  assert.deepEqual(
    mentionedDocumentNames(`Lis ${documentMention(name)} puis réponds.`),
    [name],
  );
  assert.deepEqual(mentionQuery("Compte fournisseur @ach"), {
    length: 4,
    query: "ach",
  });
  assert.deepEqual(mentionQuery("Lis @{Contrats 2026"), {
    length: 15,
    query: "Contrats 2026",
  });
  assert.equal(mentionQuery("personne@entreprise.fr"), null);
});
test("document suggestions use names and references bind only available ready versions", () => {
  const first = doc("a", "Échéances.pdf"),
    second = doc("b", "Échéances.pdf"),
    pending = doc("c", "Achats.csv", "running");
  assert.deepEqual(matchingDocuments([first], "echeances"), [first]);
  assert.equal(
    resolveDocumentMentions("Lis @{Absent.pdf}", [first], []).error?.includes(
      "disponible",
    ),
    true,
  );
  assert.equal(
    resolveDocumentMentions(
      "Lis @{Échéances.pdf}",
      [first, second],
      [],
    ).error?.includes("versions"),
    true,
  );
  assert.deepEqual(
    resolveDocumentMentions("Lis @{Échéances.pdf}", [first, second], [second])
      .documents,
    [second],
  );
  assert.equal(
    resolveDocumentMentions("Lis @{Achats.csv}", [pending], []).error?.includes(
      "terminée",
    ),
    true,
  );
});
