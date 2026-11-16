import type { ConversationDocument } from "./documents";

export function documentMention(name: string): string {
  return `@{${name.replace(/\\/g, "\\\\").replace(/}/g, "\\}")}}`;
}

export function mentionedDocumentNames(text: string): string[] {
  return [...text.matchAll(/(?:^|[\s(])@\{((?:\\.|[^}\\\n])*)\}/g)].map(
    (match) => match[1]!.replace(/\\([}\\])/g, "$1"),
  );
}

export function mentionQuery(beforeCaret: string) {
  const match = /(?:^|[\s(])(@\{((?:\\.|[^}\\\n])*)|@([^\s@{}]*))$/.exec(
    beforeCaret,
  );
  if (!match) return null;
  const token = match[1]!;
  return {
    length: token.length,
    query: (match[2] ?? match[3] ?? "").replace(/\\([}\\])/g, "$1"),
  };
}

export function matchingDocuments(
  documents: readonly ConversationDocument[],
  query: string,
) {
  const normalize = (text: string) =>
    text
      .normalize("NFD")
      .replace(/\p{Diacritic}/gu, "")
      .toLocaleLowerCase();
  const terms = normalize(query).split(/\s+/).filter(Boolean);
  return documents.filter((document) =>
    terms.every((term) => normalize(document.name).includes(term)),
  );
}

export function resolveDocumentMentions(
  text: string,
  documents: readonly ConversationDocument[],
  selected: readonly ConversationDocument[],
): { documents: ConversationDocument[]; error?: string } {
  const result = new Map(selected.map((document) => [document.id, document]));
  for (const name of new Set(mentionedDocumentNames(text))) {
    const chosen = [...result.values()].filter(
      (document) => document.name === name,
    );
    const matches = chosen.length
      ? chosen
      : documents.filter((document) => document.name === name);
    if (!matches.length)
      return {
        documents: [],
        error: `Le document « ${name} » n’est pas disponible dans cette conversation.`,
      };
    if (matches.length > 1)
      return {
        documents: [],
        error: `Plusieurs versions portent le nom « ${name} ». Choisissez le document dans la liste @.`,
      };
    const document = matches[0]!;
    if (document.extraction_status !== "ready")
      return {
        documents: [],
        error: `La lecture de « ${name} » doit être terminée avant l’envoi.`,
      };
    result.set(document.id, document);
  }
  if (result.size > 20)
    return {
      documents: [],
      error: "Un message peut référencer au maximum 20 documents.",
    };
  return { documents: [...result.values()] };
}
