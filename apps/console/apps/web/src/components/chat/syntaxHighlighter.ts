import DOMPurify from "dompurify";
import type { HighlighterCore } from "shiki/types";

// A fixed local grammar set keeps lazy imports and the engine's retained state
// bounded. Unknown languages remain readable as their original code text.
const languageLoaders = {
  sql: () => import("shiki/langs/sql.mjs"),
  json: () => import("shiki/langs/json.mjs"),
  javascript: () => import("shiki/langs/javascript.mjs"),
  typescript: () => import("shiki/langs/typescript.mjs"),
  python: () => import("shiki/langs/python.mjs"),
  bash: () => import("shiki/langs/bash.mjs"),
  yaml: () => import("shiki/langs/yaml.mjs"),
  html: () => import("shiki/langs/html.mjs"),
  css: () => import("shiki/langs/css.mjs"),
  markdown: () => import("shiki/langs/markdown.mjs"),
  toml: () => import("shiki/langs/toml.mjs"),
  xml: () => import("shiki/langs/xml.mjs"),
  diff: () => import("shiki/langs/diff.mjs"),
};
type Language = keyof typeof languageLoaders;
const aliases: Record<string, Language> = {
  js: "javascript",
  ts: "typescript",
  py: "python",
  sh: "bash",
  shell: "bash",
  yml: "yaml",
  md: "markdown",
  htm: "html",
};
class RegexCache extends Map<string, RegExp | Error> {
  override set(key: string, value: RegExp | Error) {
    if (!this.has(key) && this.size >= 2048)
      this.delete(this.keys().next().value!);
    return super.set(key, value);
  }
}
let core: Promise<HighlighterCore> | null = null;
const languages = new Map<Language, Promise<HighlighterCore>>();
function getCore() {
  core ??= Promise.all([
    import("shiki/core"),
    import("shiki/engine/javascript"),
    import("shiki/themes/github-dark.mjs"),
    import("shiki/themes/github-light.mjs"),
  ])
    .then(
      ([
        { createHighlighterCore },
        { createJavaScriptRegexEngine },
        dark,
        light,
      ]) =>
        createHighlighterCore({
          themes: [dark, light],
          langs: [],
          // Native RegExp compilation is admitted by script-src 'self'. The default
          // Oniguruma engine requires WebAssembly compilation and is excluded.
          engine: createJavaScriptRegexEngine({ cache: new RegexCache() }),
        }),
    )
    .catch((error) => {
      core = null;
      throw error;
    });
  return core;
}
function getLanguage(language: Language) {
  let ready = languages.get(language);
  if (!ready) {
    ready = getCore()
      .then(async (highlighter) => {
        await highlighter.loadLanguage(languageLoaders[language]);
        return highlighter;
      })
      .catch((error) => {
        languages.delete(language);
        throw error;
      });
    languages.set(language, ready);
  }
  return ready;
}
const results = new Map<string, { promise: Promise<string>; weight: number }>();
let retainedCharacters = 0;
function trimResults() {
  while (results.size > 64 || retainedCharacters > 4_000_000) {
    const oldest = results.keys().next().value;
    if (oldest === undefined) break;
    retainedCharacters -= results.get(oldest)!.weight;
    results.delete(oldest);
  }
}
/** One lazy JS engine and local grammars; no WASM, eval, CDN or provider calls. */
export function highlightSyntax(
  code: string,
  language: string,
  theme: "light" | "dark",
): Promise<string | null> {
  const normalized = language.toLowerCase();
  const canonical =
    aliases[normalized] ??
    (Object.hasOwn(languageLoaders, normalized)
      ? (normalized as Language)
      : null);
  if (!canonical || code.length > 100_000) return Promise.resolve(null);
  const key = `${theme}\0${canonical}\0${code}`;
  const cached = results.get(key);
  if (cached) return cached.promise;
  const entry = { promise: Promise.resolve(""), weight: key.length };
  entry.promise = getLanguage(canonical)
    .then((highlighter) => {
      const raw = highlighter.codeToHtml(code, {
        lang: canonical,
        theme: theme === "dark" ? "github-dark" : "github-light",
      });
      const html = DOMPurify.sanitize(raw, {
        ALLOWED_TAGS: ["pre", "code", "span"],
        ALLOWED_ATTR: ["class", "style", "tabindex"],
      });
      if (results.get(key) === entry) {
        entry.weight += html.length;
        retainedCharacters += html.length;
        trimResults();
      }
      return html;
    })
    .catch((error) => {
      if (results.get(key) === entry) {
        retainedCharacters -= entry.weight;
        results.delete(key);
      }
      throw error;
    });
  results.set(key, entry);
  retainedCharacters += entry.weight;
  trimResults();
  return entry.promise;
}
