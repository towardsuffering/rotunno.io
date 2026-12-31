// Search by meaning, small enough to run in the reader's browser. A static embedding model (public/mind) turns
// text into 128 numbers by averaging one vector per word piece. The posts are read at build time
// (src/pages/mind.json.ts); a question is read on the device, so it never leaves it.

export const DIM = 128;

export type Mind = { posts: { t: string; u: string }[]; passages: { p: number; t: string }[]; vectors: string };
export type Model = { vocab: Map<string, number>; scale: Float32Array; table: Int8Array };
export type Hit = { title: string; url: string; text: string; sentence: string; score: number };

export function readModel(bin: ArrayBuffer, vocabText: string): Model {
  const words = vocabText.split("\n");
  return {
    vocab: new Map(words.map((w, i) => [w, i])),
    scale: new Float32Array(bin, 0, words.length),
    table: new Int8Array(bin, words.length * 4),
  };
}

// the model's own tokenizer: lowercase, split on spaces and punctuation, then the longest known pieces
function pieces(text: string, vocab: Map<string, number>): number[] {
  const words = text.toLowerCase().normalize("NFD").replace(/\p{Mn}/gu, "").match(/[\p{L}\p{N}]+|[^\s\p{L}\p{N}]/gu) ?? [];
  const ids: number[] = [];
  for (const word of words) {
    const found: number[] = [];
    let start = 0;
    while (start < word.length) {
      let end = word.length, id: number | undefined;
      for (; end > start; end--) if ((id = vocab.get((start ? "##" : "") + word.slice(start, end))) !== undefined) break;
      if (id === undefined) break;
      found.push(id);
      start = end;
    }
    if (start >= word.length) ids.push(...found);
  }
  return ids;
}

export function embed(text: string, m: Model): Float32Array {
  const v = new Float32Array(DIM);
  for (const id of pieces(text, m.vocab)) for (let d = 0; d < DIM; d++) v[d] += m.table[id * DIM + d] * m.scale[id];
  const len = Math.hypot(...v) || 1;
  return v.map((x) => x / len);
}

const dot = (a: Float32Array, b: ArrayLike<number>, at = 0) => {
  let s = 0;
  for (let d = 0; d < DIM; d++) s += a[d] * b[at + d];
  return s;
};

export const sentences = (text: string) =>
  [...new Intl.Segmenter("en", { granularity: "sentence" }).segment(text)].map((s) => s.segment.trim()).filter(Boolean);

const STOP = new Set("a an and are as at be but by can did do does for from had has have how i in into is it its me my of on or our should so that the their them they this to was we were what when where which who why will with would you your about tell".split(" "));
const terms = (s: string) => (s.toLowerCase().match(/[a-z0-9]+/g) ?? []).filter((w) => !STOP.has(w) && w.length > 1).map((w) => w.replace(/(ing|ed|es|s)$/, ""));

export function createSearch(mind: Mind) {
  const raw = Uint8Array.from(atob(mind.vectors), (c) => c.charCodeAt(0));
  const vectors = new Int8Array(raw.buffer);
  const bags = mind.passages.map((x) => new Set(terms(`${mind.posts[x.p].t} ${x.t}`)));
  const seen = new Map<string, number>();
  for (const bag of bags) for (const w of bag) seen.set(w, (seen.get(w) ?? 0) + 1);
  const weight = (w: string) => Math.log(1 + bags.length / (seen.get(w) ?? 0.5));

  // words found, weighted by how rare they are; with the model loaded, meaning leads and words break ties
  return (question: string, model: Model | null, count = 3): Hit[] => {
    const ask = [...new Set(terms(question))];
    const total = ask.reduce((s, w) => s + weight(w), 0) || 1;
    const q = model && embed(question, model);
    const scored = mind.passages.map((x, i) => {
      const words = ask.reduce((s, w) => s + (bags[i].has(w) ? weight(w) : 0), 0) / total;
      return { x, score: q ? 0.68 * (dot(q, vectors, i * DIM) / 127) + 0.32 * words : words };
    });
    scored.sort((a, b) => b.score - a.score);
    const hits: Hit[] = [];
    const used = new Set<number>();
    for (const { x, score } of scored) {
      if (used.has(x.p)) continue; // one passage per post, so the answers come from different places
      used.add(x.p);
      const best = sentences(x.t)
        .map((s) => ({ s, v: (q && model ? dot(q, embed(s, model)) : 0) + ask.filter((w) => terms(s).includes(w)).length * 0.12 - (s.length < 40 ? 0.3 : 0) }))
        .sort((a, b) => b.v - a.v)[0].s;
      hits.push({ title: mind.posts[x.p].t, url: mind.posts[x.p].u, text: x.t, sentence: best, score });
      if (hits.length === count) break;
    }
    return hits;
  };
}

// ---- finding and marking text on a page, whatever tags it is broken up by ----

const plain = (s: string) => s.replace(/[\u2018\u2019]/g, "'").replace(/[\u201C\u201D]/g, '"').replace(/[\u2013\u2014]/g, "-").replace(/\u2026/g, ".").replace(/\u00a0/g, " ").toLowerCase();

/** The range covering `needle` inside `root`, ignoring curly quotes, case and extra spaces. */
export function findText(root: Element, needle: string): Range | null {
  const at: [Text, number][] = [];
  let hay = "";
  const walk = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  while (walk.nextNode()) {
    const node = walk.currentNode as Text;
    const text = plain(node.data);
    for (let i = 0; i < text.length; i++) {
      if (/\s/.test(text[i])) {
        if (hay.endsWith(" ")) continue;
        hay += " ";
      } else hay += text[i];
      at.push([node, i]);
    }
  }
  const want = plain(needle).replace(/\s+/g, " ").trim();
  let i = hay.indexOf(want), len = want.length;
  if (i < 0) {
    len = Math.min(48, want.length);
    i = hay.indexOf(want.slice(0, len));
  }
  if (i < 0 || !len) return null;
  const range = document.createRange();
  range.setStart(...at[i]);
  const [endNode, endAt] = at[i + len - 1];
  range.setEnd(endNode, endAt + 1);
  return range;
}
