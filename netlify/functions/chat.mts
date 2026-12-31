/**
 * "Ask about Chris" assistant API. Relays to an open model on Cloudflare Workers AI (free daily
 * allowance, resets at 00:00 UTC), so the account token never reaches the browser.
 *
 *   GET  /api/chat                          -> { online } (is the assistant set up?)
 *   POST /api/chat  { messages: [{ role, content }] }  -> streamed text of the reply
 *   POST /api/chat  { mode: "followups", messages }    -> { followups: string[] } (next questions to suggest)
 *
 * The system prompt lives in src/config/assistant.ts. Visitors are rate limited per IP.
 * Env vars: CLOUDFLARE_ACCOUNT_ID, CLOUDFLARE_API_TOKEN (Workers AI permission only),
 * ASSISTANT_MODEL (optional, a Workers AI model id).
 */
import { getStore } from "@netlify/blobs";
import type { Config, Context } from "@netlify/functions";

import { ASSISTANT_FOLLOWUP_PROMPT, ASSISTANT_MAX_CHARS, ASSISTANT_MAX_TURNS, ASSISTANT_SYSTEM_PROMPT } from "../../src/config/assistant";

type Message = { role: "user" | "assistant"; content: string };

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "content-type": "application/json", "cache-control": "no-store" },
  });

const store = () => getStore({ name: "assistant", consistency: "strong" });

// simple fixed-window rate limit keyed by a salted hash of the visitor's IP
async function rateLimited(ip: string, kind: string, max: number, windowMs: number) {
  const data = new TextEncoder().encode(`rotunno-assistant:${ip}`);
  const hash = Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", data)))
    .slice(0, 12)
    .map((b) => b.toString(16).padStart(2, "0"))
    .join("");
  const key = `ratelimit/${kind}/${hash}`;
  const now = Date.now();
  const entry = ((await store().get(key, { type: "json" })) ?? { start: now, count: 0 }) as {
    start: number;
    count: number;
  };
  const current = now - entry.start > windowMs ? { start: now, count: 0 } : entry;
  if (current.count >= max) return true;
  await store().setJSON(key, { ...current, count: current.count + 1 });
  return false;
}

const clean = (s: unknown, max: number) =>
  String(s ?? "")
    .replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F\u007F]/g, "")
    .trim()
    .slice(0, max);

function upstream() {
  const account = Netlify.env.get("CLOUDFLARE_ACCOUNT_ID")?.trim();
  const token = Netlify.env.get("CLOUDFLARE_API_TOKEN")?.trim();
  if (!account || !token) return null;
  return (messages: { role: string; content: string }[], options: Record<string, unknown>, signal: AbortSignal) =>
    fetch(`https://api.cloudflare.com/client/v4/accounts/${account}/ai/v1/chat/completions`, {
      method: "POST",
      headers: { "content-type": "application/json", authorization: `Bearer ${token}` },
      body: JSON.stringify({
        model: Netlify.env.get("ASSISTANT_MODEL") || "@cf/google/gemma-4-26b-a4b-it",
        messages: [{ role: "system", content: ASSISTANT_SYSTEM_PROMPT }, ...messages],
        chat_template_kwargs: { enable_thinking: false }, // answer straight away; thinking would use up the allowance
        ...options,
      }),
      signal,
    });
}

// turn the model's SSE stream into plain text chunks for the widget
function relayText(body: ReadableStream<Uint8Array>) {
  const decoder = new TextDecoder();
  const encoder = new TextEncoder();
  let buffer = "";
  return body.pipeThrough(
    new TransformStream<Uint8Array, Uint8Array>({
      transform(chunk, controller) {
        buffer += decoder.decode(chunk, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop() ?? "";
        for (const line of lines) {
          const data = line.trim();
          if (!data.startsWith("data:") || data === "data: [DONE]") continue;
          try {
            const delta = JSON.parse(data.slice(5)).choices?.[0]?.delta?.content;
            if (delta) controller.enqueue(encoder.encode(delta));
          } catch {
            // partial or non-JSON line; skip it
          }
        }
      },
    }),
  );
}

// three short questions to offer after a reply; empty when the model can't help
async function followups(llm: NonNullable<ReturnType<typeof upstream>>, messages: Message[]) {
  try {
    const r = await llm(
      [...messages, { role: "user", content: ASSISTANT_FOLLOWUP_PROMPT }],
      { max_completion_tokens: 80, temperature: 0.7 },
      AbortSignal.timeout(20000),
    );
    if (!r.ok) return [];
    const text = String((await r.json()).choices?.[0]?.message?.content ?? "");
    return text
      .split("\n")
      .map((l) => l.replace(/^\s*(?:[-*\u2022]|\d+[.)])\s*/, "").replace(/\*/g, "").trim())
      .filter((l) => l.length >= 8 && l.length <= 80 && l.endsWith("?"))
      .slice(0, 3);
  } catch {
    return [];
  }
}

export default async (req: Request, context: Context) => {
  if (req.method === "GET") return json({ online: Boolean(upstream()) });
  if (req.method !== "POST") return json({ error: "Method not allowed" }, 405);

  const llm = upstream();
  if (!llm) return json({ error: "The assistant isn't set up yet." }, 503);

  const body = (await req.json().catch(() => ({}))) as { messages?: unknown; mode?: unknown };
  if (!Array.isArray(body.messages) || body.messages.length === 0) return json({ error: "Ask a question first." }, 400);
  const messages: Message[] = body.messages.slice(-ASSISTANT_MAX_TURNS).map((m) => ({
    role: (m as Message)?.role === "assistant" ? "assistant" : "user",
    content: clean((m as Message)?.content, (m as Message)?.role === "assistant" ? 4000 : ASSISTANT_MAX_CHARS),
  }));
  const ip = context.ip ?? "unknown";

  if (body.mode === "followups") {
    if (messages.at(-1)?.role !== "assistant") return json({ followups: [] });
    if (await rateLimited(ip, "followups", 30, 10 * 60 * 1000)) return json({ followups: [] });
    return json({ followups: await followups(llm, messages) });
  }

  if (messages.at(-1)?.role !== "user" || messages.at(-1)!.content.length < 2) return json({ error: "Ask a question first." }, 400);
  if (await rateLimited(ip, "chat", 20, 10 * 60 * 1000))
    return json({ error: "You're asking quickly. Try again in a few minutes." }, 429);

  // one visitor can't use up the day's free allowance
  if (await rateLimited(ip, "chat-day", 40, 24 * 60 * 60 * 1000))
    return json({ error: "That's the daily limit for one visitor. Use the contact form to reach Chris." }, 429);

  // fail fast when the model doesn't answer; once the reply starts streaming the timer is cleared
  const abort = new AbortController();
  const timer = setTimeout(() => abort.abort(), 20000);
  let r: Response;
  try {
    r = await llm(messages, { stream: true, max_completion_tokens: 400, temperature: 0.6 }, abort.signal);
  } catch {
    return json({ error: "The assistant is offline right now." }, 503);
  } finally {
    clearTimeout(timer);
  }
  if (r.status === 429) return json({ error: "The assistant is busy or has reached its limit for today. The contact form always works." }, 503);
  if (!r.ok || !r.body) {
    console.error("[chat] Workers AI", r.status, (await r.text().catch(() => "")).slice(0, 300));
    return json({ error: "The assistant is offline right now." }, 503);
  }

  return new Response(relayText(r.body), {
    headers: { "content-type": "text/plain; charset=utf-8", "cache-control": "no-store", "x-content-type-options": "nosniff" },
  });
};

export const config: Config = { path: "/api/chat" };
