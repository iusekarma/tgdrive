// Finding names in a list the page already has. The same rules as the server's
// searches (backend/app/fuzzy.py), so a word finds the same everywhere.

/** The most letters left out in a row inside a word. */
const GAP = 3;

/** Without case or accents. */
const fold = (text: string) => text.normalize("NFKD").replace(/[\u0300-\u036f]/g, "").toLowerCase();

/** The edits (a swap of neighbours is one) from `term` to the nearest start of `word`. */
function distance(term: string, word: string): number {
  const to = word.slice(0, term.length + 2);
  let before: number[] = [];
  let row = Array.from({ length: to.length + 1 }, (_, i) => i);
  for (let i = 1; i <= term.length; i += 1) {
    const last = row;
    row = [i];
    for (let j = 1; j <= to.length; j += 1) {
      let best = Math.min(last[j] + 1, row[j - 1] + 1, last[j - 1] + (term[i - 1] === to[j - 1] ? 0 : 1));
      if (i > 1 && j > 1 && term[i - 1] === to[j - 2] && term[i - 2] === to[j - 1]) best = Math.min(best, before[j - 2] + 1);
      row.push(best);
    }
    before = last;
  }
  return Math.min(...row);
}

const letter = (c: string) => /\p{L}/u.test(c);
const digit = (c: string) => /\p{Nd}/u.test(c);
const wordly = (c: string) => /[\p{L}\p{N}]/u.test(c);

/** Whether `term` is in `text` with letters left out: in order, the first starting a word, and
 * each later one close after the one before or starting a word further on. */
function skips(term: string, text: string): boolean {
  if (![...term].some(letter)) return false;
  const starts = (i: number) => wordly(text[i]) && (i === 0 || !wordly(text[i - 1]) || digit(text[i]) !== digit(text[i - 1]));
  let at: number[] = [];
  for (let i = 0; i < text.length; i += 1) if (text[i] === term[0] && starts(i)) at.push(i);
  for (let n = 1; n < term.length && at.length > 0; n += 1) {
    const number = digit(term[n - 1]) && digit(term[n]);
    const ends = new Set(at);
    const after: number[] = [];
    for (let i = at[0] + 1; i < text.length; i += 1) {
      if (text[i] !== term[n]) continue;
      const near = () => {
        for (let p = i - 2; p >= Math.max(0, i - 1 - GAP) && wordly(text[p + 1]); p -= 1) if (ends.has(p) && wordly(text[p])) return true;
        return false;
      };
      if (ends.has(i - 1) || (!number && (starts(i) || near()))) after.push(i);
    }
    at = after;
  }
  return at.length > 0;
}

function close(term: string, text: string): boolean {
  if (text.includes(term)) return true;
  if (term.length >= 4 && /^\p{L}+$/u.test(term)) {
    const most = term.length < 8 ? 1 : 2;
    if ((text.match(/\p{L}+/gu) ?? []).some((word) => term.slice(0, 2).includes(word[0]) && distance(term, word) <= most)) return true;
  }
  return term.length >= 3 && skips(term, text);
}

/** Whether something that goes by `names` has every word of `typed`, in any of them; with `fuzzy`, something close will do. */
export function matcher(typed: string, fuzzy: boolean): (...names: string[]) => boolean {
  const plain = fuzzy ? fold : (text: string) => text.toLowerCase();
  const terms = plain(typed).split(/\s+/).filter(Boolean);
  return (...names) => {
    const texts = names.map(plain);
    return terms.every((term) => texts.some((text) => (fuzzy ? close(term, text) : text.includes(term))));
  };
}
