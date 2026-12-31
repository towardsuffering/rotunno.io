// Every post, cut into passages and read by the embedding model at build time, for the search by meaning
// in src/components/ask/AskField.astro.
import { readFile } from "node:fs/promises";

import type { APIRoute } from "astro";

import { defaultLocale } from "@/config/siteSettings.json";
import { getAllPosts } from "@/js/blogUtils";
import { DIM, embed, type Mind, readModel } from "@/js/mind";

export const prerender = true;

// prose only: no imports, components, tables, code, headings or lists of links
function passages(body: string): string[] {
  const text = body.replace(/```[\s\S]*?```/g, "").replace(/^(import|export) .*$/gm, "").replace(/<(style|script|table|svg)[\s\S]*?<\/\1>/g, "");
  return text
    .split(/\n\s*\n/)
    .map((p) => p.trim())
    .filter((p) => /^[A-Za-z0-9"'*_[\u201C$]/.test(p) && !/[{}|]|<\w/.test(p) && !/^\d+\.\s|^[*-]\s/.test(p))
    .map((p) => p.replace(/!\[[^\]]*\]\([^)]*\)/g, "").replace(/\[([^\]]+)\]\([^)]*\)/g, "$1").replace(/\[\^?\d+\]/g, "").replace(/[*`]|(?<!\w)_|_(?!\w)/g, "").replace(/\\([$&%#])/g, "$1").replace(/&amp;/g, "&").replace(/&mdash;/g, "\u2014").replace(/&nbsp;/g, " ").replace(/\s+/g, " ").trim())
    .filter((p) => p.length > 90 && !/in bold\.|^(Source|Figure|Photo|Note)s?\b/.test(p) && /[.!?]["')\u201D]?$/.test(p));
}

export const GET: APIRoute = async () => {
  const [bin, vocab, posts] = await Promise.all([readFile("public/mind/model.bin"), readFile("public/mind/vocab.txt", "utf8"), getAllPosts(defaultLocale)]);
  const model = readModel(bin.buffer.slice(bin.byteOffset, bin.byteOffset + bin.byteLength) as ArrayBuffer, vocab);
  const mind: Mind = { posts: posts.map((p) => ({ t: p.data.title, u: `/blog/${p.id}/` })), passages: [], vectors: "" };
  posts.forEach((post, p) => [post.data.description, ...passages(post.body ?? "")].forEach((t) => mind.passages.push({ p, t })));
  const vectors = new Int8Array(mind.passages.length * DIM);
  mind.passages.forEach(({ p, t }, i) => {
    // the title goes in with the passage, so a paragraph that says "it" still knows its subject
    embed(`${mind.posts[p].t}. ${t}`, model).forEach((x, d) => (vectors[i * DIM + d] = Math.round(x * 127)));
  });
  mind.vectors = Buffer.from(vectors.buffer).toString("base64");
  return new Response(JSON.stringify(mind), { headers: { "content-type": "application/json" } });
};
