// Answers Telegram at once, keeps the subscriber list and serves the web app and admin panel.
// GitHub finds and sends the alerts. Files in public/ are served without reaching this code.
//   every 10 minutes       starts the GitHub job when a check is due
//   POST /telegram         Telegram's webhook, accepted only with the secret header
//   /api/*                 the GitHub job, accepted only with the API key
//   GET /notices.json      what the web app shows; public, like the notices themselves
//   /admin/api/*           the admin panel, accepted only with Telegram's signed proof of who is asking
import { startCheck } from "./schedule.js";
import { adminFrom, isAdmin, same, telegram } from "./telegram.js";
export { Store } from "./store.js";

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

const button = (text, url) => ({ reply_markup: { inline_keyboard: [[{ text, web_app: { url } }]] } });

async function handle(update, env, store, origin) {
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
  const say = (text, extra) => telegram(env, "sendMessage", { chat_id: id, text, ...extra });
  const browse = button("تصفح المنشورات وابحث فيها", `${origin}/`);
  const command = (m.text ?? "").trim().split(/\s+/)[0].split("@")[0].toLowerCase();
  if (command === "/start") return say((await store.add(id)) ? SUBSCRIBED : ALREADY, browse);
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
  if (command === "/admin" && isAdmin(env, m.from?.id)) {
    return say("Stats and broadcasts:", button("Open admin panel", `${origin}/admin`));
  }
  return say(HELP, browse);
}

async function admin(route, request, env, store) {
  const id = await adminFrom(request.headers.get("authorization")?.replace(/^tma /, ""), env);
  if (!id) return new Response("Forbidden", { status: 403 });
  if (route === "GET /admin/api/overview") return Response.json(await store.overview());
  if (request.method !== "POST") return new Response("Not found", { status: 404 });
  const body = await request.json();
  if (route === "POST /admin/api/stop") {
    await store.cancelBroadcast(String(body.id));
    return Response.json("ok");
  }
  const text = String(body.text ?? "").trim();
  if (!text || text.length > 4096) return Response.json("length", { status: 400 });
  if (route === "POST /admin/api/test") {
    return Response.json((await telegram(env, "sendMessage", { chat_id: id, text })).ok ? "ok" : "failed");
  }
  if (route === "POST /admin/api/broadcast" && /^[\w-]{16,64}$/.test(body.id)) {
    return Response.json(await store.startBroadcast(body.id, text));
  }
  return new Response("Not found", { status: 404 });
}

export default {
  async fetch(request, env) {
    const { pathname, origin } = new URL(request.url);
    const route = `${request.method} ${pathname}`;
    const store = env.STORE.get(env.STORE.idFromName("main"));
    if (route === "POST /telegram") {
      if (!(await same(request.headers.get("x-telegram-bot-api-secret-token"), env.WEBHOOK_SECRET))) {
        return new Response("Forbidden", { status: 403 });
      }
      await handle(await request.json(), env, store, origin);
      return new Response("ok");
    }
    if (route === "GET /notices.json") {
      const known = request.headers.get("if-none-match")?.match(/"(.*)"/)?.[1];
      const { body, etag } = await store.notices(known);
      const headers = { etag: `W/"${etag}"`, "cache-control": "no-cache", "content-type": "application/json; charset=utf-8" };
      return new Response(body ?? null, { status: body ? 200 : 304, headers });
    }
    if (pathname.startsWith("/admin/api/")) return admin(route, request, env, store);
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
      if (route === "GET /api/notices") return Response.json(await store.noticeIndex());
      if (route === "PUT /api/notices") return Response.json(await store.updateNotices(await request.json()));
      if (route === "PUT /api/status") {
        await store.setStatus(await request.json());
        return Response.json(true);
      }
    }
    return new Response("Not found", { status: 404 });
  },
  async scheduled(event, env) {
    await startCheck(env, env.STORE.get(env.STORE.idFromName("main")));
  },
};
