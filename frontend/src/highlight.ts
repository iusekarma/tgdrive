// Syntax colouring for code files in the viewer. highlight.js (its common
// languages) is loaded only when a code file is opened, so it costs nothing
// until then. The colours are in index.css, under `.hljs-*`.

/** Extensions highlight.js doesn't know by name. */
const ALIASES: Record<string, string> = {
  tsx: "typescript",
  mts: "typescript",
  cts: "typescript",
  jsx: "javascript",
  mjs: "javascript",
  cjs: "javascript",
  htm: "xml",
  svg: "xml",
  vue: "xml",
  conf: "ini",
  cfg: "ini",
  env: "bash",
  zsh: "bash",
  m: "objectivec",
};

/** Plain text: nothing to colour. */
const PLAIN = new Set(["txt", "log", "csv"]);

/** Past this, colouring would make the viewer slow to open; the text shows plain. */
const HIGHLIGHT_LIMIT = 256 * 1024;

const extension = (name: string) => {
  const dot = name.lastIndexOf(".");
  return dot < 0 ? "" : name.slice(dot + 1).toLowerCase();
};

/** `text` as highlighted HTML (escaped by highlight.js), or null when it's
 * plain text, too big, or in a language that isn't known. */
export async function highlightCode(name: string, text: string): Promise<string | null> {
  const ext = extension(name);
  if (!ext || PLAIN.has(ext) || text.length > HIGHLIGHT_LIMIT) return null;
  const { default: hljs } = await import("highlight.js/lib/common");
  const language = ALIASES[ext] ?? ext;
  if (!hljs.getLanguage(language)) return null;
  return hljs.highlight(text, { language, ignoreIllegals: true }).value;
}
