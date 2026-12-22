const bytes = (s) => new TextEncoder().encode(s);

export async function same(a, b) {
  const [x, y] = await Promise.all([a, b].map((s) => crypto.subtle.digest("SHA-256", bytes(s ?? ""))));
  return Boolean(b) && crypto.subtle.timingSafeEqual(x, y);
}

/** Calls the Bot API. Never throws, and never logs the URL, because it contains the token. */
export async function telegram(env, method, body) {
  try {
    const r = await fetch(`${env.TELEGRAM_API ?? "https://api.telegram.org"}/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
      method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
      signal: AbortSignal.timeout(20_000),
    });
    const answer = await r.json().catch(() => ({}));
    if (r.ok) return { ok: true };
    console.error(`${method} failed: ${r.status}`);
    return { ok: false, code: r.status, description: answer.description ?? "", retryAfter: answer.parameters?.retry_after ?? 5 };
  } catch (e) {
    console.error(`${method} failed: ${e.name}`);
    return { ok: false, code: 0, description: "" };
  }
}

async function hmac(key, text) {
  const k = await crypto.subtle.importKey("raw", key, { name: "HMAC", hash: "SHA-256" }, false, ["sign"]);
  return new Uint8Array(await crypto.subtle.sign("HMAC", k, bytes(text)));
}

export const isAdmin = (env, id) => Boolean(id) && (env.ADMIN_IDS ?? "").split(",").includes(String(id));

/** The admin's Telegram id if initData was signed by Telegram for this bot, recently, for an admin. */
export async function adminFrom(initData, env, maxAge = 6 * 3600) {
  if (!initData || !env.TELEGRAM_BOT_TOKEN) return null;
  const params = new URLSearchParams(initData);
  const hash = params.get("hash");
  params.delete("hash");
  const check = [...params].map(([k, v]) => `${k}=${v}`).sort().join("\n");
  const signed = await hmac(await hmac(bytes("WebAppData"), env.TELEGRAM_BOT_TOKEN), check);
  const expected = [...signed].map((b) => b.toString(16).padStart(2, "0")).join("");
  if (!(await same(hash, expected))) return null;
  if (!(Date.now() / 1000 - Number(params.get("auth_date")) < maxAge)) return null;
  const id = JSON.parse(params.get("user") ?? "{}").id;
  return isAdmin(env, id) ? id : null;
}
