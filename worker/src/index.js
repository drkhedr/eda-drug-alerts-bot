// Answers Telegram at once and keeps the subscriber list. GitHub finds and sends the alerts.
//   POST /telegram         Telegram's webhook, accepted only with the secret header
//   /api/*                 the GitHub job, accepted only with the API key
import { DurableObject } from "cloudflare:workers";

const HELP = `هذا بوت غير رسمي ينقل منشورات السحب والغش التجاري التي تنشرها هيئة الدواء المصرية.

/start للاشتراك في التنبيهات
/stop لإلغاء الاشتراك
/latest لعرض أحدث المنشورات

للتأكد من أي مستحضر اتصل بالخط الساخن لهيئة الدواء 15301.`;
const SUBSCRIBED = "تم اشتراكك. سيصلك كل منشور جديد من هيئة الدواء المصرية بعد رصده.\n\n" + HELP;
const ALREADY = "أنت مشترك بالفعل.\n\n" + HELP;
const UNSUBSCRIBED = "تم إلغاء اشتراكك ولن تصلك تنبيهات أخرى. أرسل /start للاشتراك من جديد.";
const NOT_SUBSCRIBED = "أنت غير مشترك. أرسل /start للاشتراك.";
const NO_LATEST = "أحدث المنشورات غير متاحة الآن. أعد المحاولة لاحقا.";

export class Store extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.sql = ctx.storage.sql;
    this.sql.exec("CREATE TABLE IF NOT EXISTS subscribers (id INTEGER PRIMARY KEY)");
  }
  add(id) {
    return this.sql.exec("INSERT OR IGNORE INTO subscribers VALUES (?) RETURNING id", id).toArray().length > 0;
  }
  remove(ids) {
    let n = 0;
    for (const id of ids) n += this.sql.exec("DELETE FROM subscribers WHERE id = ? RETURNING id", id).toArray().length;
    return n;
  }
  list() {
    return this.sql.exec("SELECT id FROM subscribers ORDER BY id").toArray().map((r) => r.id);
  }
  async setLatest(messages) { await this.ctx.storage.put("latest", messages); }
  async getLatest() { return (await this.ctx.storage.get("latest")) ?? []; }
}

async function same(a, b) {
  const digest = (s) => crypto.subtle.digest("SHA-256", new TextEncoder().encode(s ?? ""));
  const [x, y] = await Promise.all([digest(a), digest(b)]);
  return Boolean(b) && crypto.subtle.timingSafeEqual(x, y);
}

async function telegram(env, method, body) {
  const r = await fetch(`${env.TELEGRAM_API ?? "https://api.telegram.org"}/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(body),
  });
  if (!r.ok) console.error(`${method} failed: ${r.status}`);
  await r.body?.cancel();
}

async function handle(update, env, store) {
  const member = update.my_chat_member;
  if (member) {
    const { chat, from, new_chat_member: now } = member;
    if (chat.type === "private" && now.status === "kicked") await store.remove([chat.id]);
    if (chat.type === "channel" && now.status === "administrator") {
      // Tells whoever added the bot the value a private channel needs in TELEGRAM_CHANNEL.
      await telegram(env, "sendMessage", { chat_id: from.id, text: `Channel id: ${chat.id}` });
    }
    return;
  }
  const m = update.message;
  if (m?.chat?.type !== "private") return;
  const id = m.chat.id;
  const say = (text) => telegram(env, "sendMessage", { chat_id: id, text });
  const command = (m.text ?? "").trim().split(/\s+/)[0].split("@")[0].toLowerCase();
  if (command === "/start") return say((await store.add(id)) ? SUBSCRIBED : ALREADY);
  if (command === "/stop") return say((await store.remove([id])) ? UNSUBSCRIBED : NOT_SUBSCRIBED);
  if (command === "/latest") {
    const latest = await store.getLatest();
    if (!latest.length) return say(NO_LATEST);
    for (const { text, buttons } of latest) {
      await telegram(env, "sendMessage", { chat_id: id, text, parse_mode: "HTML",
        link_preview_options: { is_disabled: true }, reply_markup: { inline_keyboard: buttons } });
    }
    return;
  }
  return say(HELP);
}

export default {
  async fetch(request, env) {
    const { pathname } = new URL(request.url);
    const route = `${request.method} ${pathname}`;
    const store = env.STORE.get(env.STORE.idFromName("main"));
    if (route === "POST /telegram") {
      if (!(await same(request.headers.get("x-telegram-bot-api-secret-token"), env.WEBHOOK_SECRET))) {
        return new Response("Forbidden", { status: 403 });
      }
      await handle(await request.json(), env, store);
      return new Response("ok");
    }
    if (pathname.startsWith("/api/")) {
      if (!(await same(request.headers.get("authorization"), env.API_KEY && `Bearer ${env.API_KEY}`))) {
        return new Response("Forbidden", { status: 403 });
      }
      if (route === "GET /api/subscribers") return Response.json(await store.list());
      if (route === "POST /api/unsubscribe") return Response.json(await store.remove(await request.json()));
      if (route === "PUT /api/latest") {
        await store.setLatest(await request.json());
        return Response.json(true);
      }
    }
    return new Response("Not found", { status: 404 });
  },
};
