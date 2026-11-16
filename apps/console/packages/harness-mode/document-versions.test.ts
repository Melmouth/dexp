import assert from "node:assert/strict";
import test from "node:test";
import type { Message } from "./contracts";
import {
  groupConversationOutputs,
  matchingOutputGroups,
  outputSource,
  outputsByMessage,
  type ConversationOutput,
} from "./documents";

function artifact(
  index: number,
  path: string,
  version: number,
  task = "first",
): ConversationOutput {
  const id = index.toString(16).padStart(32, "0");
  return {
    id,
    task_id: task,
    name: path.split("/").at(-1)!,
    path,
    path_version: version,
    bytes: 1000 + index,
    url: `/api/v1/artifacts/${id}/content`,
    sha256: index.toString(16).padStart(64, "0"),
  };
}
function pdf(
  index: number,
  version: number,
  source: ConversationOutput,
  task = "first",
) {
  return {
    ...artifact(index, "output/rapport.pdf", version, task),
    source_artifact_id: source.id,
    source_sha256: source.sha256,
  };
}
function lookup(items: readonly ConversationOutput[]) {
  return new Map(items.map((item) => [item.id, item]));
}

test("four workbook revisions and a PDF with its Markdown source are two logical documents", () => {
  const versions = [1, 2, 3, 4].map((version) =>
    artifact(version, "output/dashboard.xlsx", version),
  );
  const source = artifact(5, "output/rapport.md", 1);
  const report = pdf(6, 1, source);
  const items = [
    versions[2]!,
    source,
    report,
    versions[0]!,
    versions[3]!,
    versions[1]!,
  ];
  const before = structuredClone(items);
  const groups = groupConversationOutputs(items);
  assert.equal(groups.length, 2);
  const workbook = groups.find((group) =>
    group.current.name.endsWith(".xlsx"),
  )!;
  assert.equal(workbook.current.id, versions[3]!.id);
  assert.deepEqual(
    workbook.previous.map((item) => item.path_version),
    [3, 2, 1],
  );
  assert.deepEqual(outputSource(report, lookup(items)), {
    path: source.url,
    name: source.name,
  });
  assert.deepEqual(
    items,
    before,
    "projection cannot alter the receipt inventory",
  );
  assert.deepEqual(
    matchingOutputGroups(groups, "RAPPORT.MD", lookup(items)).map(
      (group) => group.current.id,
    ),
    [report.id],
  );
});

test("name collisions, unversioned artifacts and malformed metadata cannot silently replace a document", () => {
  const a = artifact(1, "output/left/report.xlsx", 1);
  const b = artifact(2, "output/right/report.xlsx", 99);
  const legacy = {
    ...artifact(3, "output/report.xlsx", 1),
    path: undefined,
    path_version: undefined,
  };
  const badPath = {
    ...artifact(4, "output/left/report.xlsx", 100),
    path: "output/left/../report.xlsx",
  };
  const badVersion = { ...artifact(5, "output/left/report.xlsx", 0) };
  const duplicateVersion = artifact(6, a.path!, 1);
  const groups = groupConversationOutputs([
    a,
    b,
    legacy,
    badPath,
    badVersion,
    duplicateVersion,
  ]);
  assert.equal(groups.length, 6);
  assert.equal(
    groups.reduce((sum, group) => sum + group.previous.length, 0),
    0,
  );
  assert.deepEqual(
    new Set(groups.map((group) => group.current.id)),
    new Set(
      [a, b, legacy, badPath, badVersion, duplicateVersion].map(
        (item) => item.id,
      ),
    ),
  );
});

test("an edited Markdown stays visible and the PDF keeps its original source", () => {
  const original = artifact(1, "output/rapport.md", 1);
  const report = pdf(2, 1, original);
  const edited = artifact(3, original.path!, 2, "later");
  const items = [original, report, edited];
  const groups = groupConversationOutputs(items);
  assert.deepEqual(
    new Set(groups.map((group) => group.current.id)),
    new Set([report.id, edited.id]),
  );
  assert.equal(outputSource(report, lookup(items))?.path, original.url);
  assert.equal(
    groups.find((group) => group.current.id === edited.id)?.previous[0]?.id,
    original.id,
  );
});

test("PDF histories retain exact sources and grouped Markdown history remains reachable", () => {
  const draft = artifact(1, "output/rapport.md", 1);
  const source = artifact(2, draft.path!, 2);
  const laterSource = artifact(3, draft.path!, 3);
  const earlierPdf = pdf(4, 1, source);
  const currentPdf = pdf(5, 2, laterSource);
  const items = [currentPdf, draft, earlierPdf, source, laterSource];
  const [group] = groupConversationOutputs(items);
  assert.equal(group!.current.id, currentPdf.id);
  assert.deepEqual(
    group!.previous.map((item) => item.id),
    [earlierPdf.id],
  );
  assert.deepEqual(
    group!.sourcePrevious.map((item) => item.id),
    [source.id, draft.id],
  );
  assert.equal(
    outputSource(group!.previous[0]!, lookup(items))?.path,
    source.url,
  );
  assert.equal(
    outputSource(group!.current, lookup(items))?.path,
    laterSource.url,
  );
});

test("shared PDF sources remain reachable under each report without hiding non-Markdown documents", () => {
  const source = artifact(1, "output/rapport.md", 1);
  const report = pdf(2, 1, source);
  const other = {
    ...pdf(3, 1, source),
    name: "other.pdf",
    path: "output/other.pdf",
  };
  const workbook = artifact(4, "output/data.xlsx", 1);
  const falseSource = {
    ...artifact(5, "output/not-source.pdf", 1),
    source_artifact_id: workbook.id,
  };
  const items = [source, report, other, workbook, falseSource];
  assert.equal(groupConversationOutputs(items).length, 4);
  assert.equal(outputSource(report, lookup(items))?.path, source.url);
  assert.equal(outputSource(other, lookup(items))?.path, source.url);
  assert.equal(outputSource(falseSource, lookup(items)), null);
});

test("unsafe URLs, inconsistent source hashes and cycles never hide legitimate files", () => {
  const source = artifact(1, "output/source.md", 1);
  const report = { ...pdf(2, 1, source), source_sha256: "f".repeat(64) };
  assert.equal(groupConversationOutputs([source, report]).length, 2);
  assert.equal(outputSource(report, lookup([source, report])), null);
  const malicious = { ...source, url: "https://attacker.invalid/download" };
  assert.equal(outputSource(pdf(3, 1, source), lookup([malicious])), null);
  assert.equal(groupConversationOutputs([malicious, report]).length, 1);
  const cycle = { ...source, source_artifact_id: report.id };
  assert.equal(outputSource(cycle, lookup([cycle, report])), null);
  assert.equal(groupConversationOutputs([cycle, report]).length, 2);
  const conflicting = { ...pdf(3, 1, source), source_document_id: source.id };
  assert.equal(outputSource(conflicting, lookup([source])), null);
});

test("historical answer attachments stay within their turn while the library advances", () => {
  const original = artifact(1, "output/dashboard.xlsx", 1);
  const completed = artifact(2, original.path!, 2);
  const changed = artifact(3, original.path!, 3, "second");
  const items = [original, changed, completed];
  const messages: Message[] = [
    {
      id: "m1",
      taskId: "first",
      role: "assistant",
      channel: "final",
      complete: true,
      text: "first",
      sources: [],
    },
    {
      id: "m2",
      taskId: "second",
      role: "assistant",
      channel: "final",
      complete: true,
      text: "second",
      sources: [],
    },
  ];
  const byMessage = outputsByMessage(messages, items);
  assert.equal(
    groupConversationOutputs(byMessage.get("m1")!, items)[0]?.current.id,
    completed.id,
  );
  assert.equal(
    groupConversationOutputs(byMessage.get("m2")!, items)[0]?.current.id,
    changed.id,
  );
  assert.equal(groupConversationOutputs(items)[0]?.current.id, changed.id);
});

test("a PDF may reference a shared input without removing independently uploaded documents", () => {
  const report = {
    ...artifact(1, "output/shared.pdf", 1),
    source_document_id: "a".repeat(32),
  };
  assert.equal(groupConversationOutputs([report]).length, 1);
  assert.deepEqual(outputSource(report, new Map()), {
    path: `/api/v1/documents/${report.source_document_id}/content`,
    name: undefined,
  });
});
