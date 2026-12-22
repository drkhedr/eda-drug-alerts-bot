// The page itself holds nothing private: the Worker checks Telegram's signature on every request.
import { el, ready, telegram } from "./theme.js";

const $ = (id) => document.getElementById(id);
const whole = (n) => (n ?? 0).toLocaleString("en");
const people = (n) => `${whole(n)} ${n === 1 ? "person" : "people"}`;
const COLUMNS = [["joined", "Subscribed"], ["left", "Left"], ["opens", "Web app opens"], ["latest", "/latest used"]];
let data = null, timer = 0, draft = null;

class Refused extends Error {}

async function api(path, body) {
  const r = await fetch(`admin/api/${path}`, {
    method: body ? "POST" : "GET", body: body && JSON.stringify(body),
    headers: { authorization: `tma ${telegram?.initData ?? ""}` },
  });
  if (r.status === 403) throw new Refused();
  if (!r.ok) throw new Error(`HTTP ${r.status}`);
  return r.json();
}

function refused() {
  clearTimeout(timer);
  $("confirm").close();
  $("panel").hidden = true;
  $("health").textContent = "";
  $("gate").hidden = false;
  $("gate").textContent = telegram?.initData
    ? "This panel opens only for the bot's admin. If that's you, close it and send /admin to the bot again."
    : "Open this panel from Telegram: send /admin to the bot.";
}

function ago(ms) {
  const minutes = Math.round((data.now - ms) / 6e4);
  if (minutes < 1) return "just now";
  if (minutes < 120) return `${minutes} min ago`;
  return minutes < 2880 ? `${Math.round(minutes / 60)} hours ago` : `${Math.round(minutes / 1440)} days ago`;
}
const shortDay = (day) => new Date(`${day}T12:00Z`).toLocaleDateString("en-GB", { day: "numeric", month: "short", timeZone: "UTC" });

function health() {
  const s = data.status, box = $("health");
  if (!s) { box.textContent = "The bot hasn't reported a check yet."; return; }
  const late = data.now - s.at > 3 * 36e5;
  const bad = late || !s.listing_ok || s.problems.length > 0 || s.held > 0;
  box.className = bad ? "bad" : "";
  box.textContent = [
    late ? `No check for a while. The last one was ${ago(s.at)}.` : `Last check of the EDA site: ${ago(s.at)}.`,
    !bad && "No problems.",
    s.held > 0 && `${s.held} notices are on hold because too many appeared at once.`,
    s.waiting > 0 && `${s.waiting} alerts are still being sent.`,
    s.problems.length > 0 && `Problems: ${s.problems.join("; ")}`,
  ].filter(Boolean).join(" ");
}

function chart(key, title) {
  const NS = "http://www.w3.org/2000/svg";
  const shape = (tag, attrs) => {
    const node = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    return node;
  };
  const values = data.days.map((d) => d[key] ?? 0), max = Math.max(...values, 1);
  const W = 640, H = 110, step = W / values.length;
  const total = `${whole(values.reduce((a, b) => a + b, 0))} in 30 days`;
  const out = el("output", {}, total);
  const svg = shape("svg", { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none", role: "img", "aria-label": `${title}: ${total}. Daily numbers are in the table below.` });
  const cursor = shape("rect", { class: "cursor", y: 0, width: step, height: H, visibility: "hidden" });
  svg.append(cursor, shape("line", { class: "base", x1: 0, x2: W, y1: H - .5, y2: H - .5 }));
  values.forEach((v, i) => {
    const h = v / max * (H - 6), x = i * step + 2, w = step - 4, r = Math.min(4, h);
    if (v) svg.append(shape("path", { class: "bar", d: `M${x} ${H}v${r - h}q0 ${-r} ${r} ${-r}h${w - 2 * r}q${r} 0 ${r} ${r}v${h - r}z` }));
  });
  const point = (e) => {
    const box = svg.getBoundingClientRect();
    const i = Math.min(values.length - 1, Math.max(0, Math.floor((e.clientX - box.left) / box.width * values.length)));
    cursor.setAttribute("x", i * step);
    cursor.setAttribute("visibility", "visible");
    out.textContent = `${shortDay(data.days[i].day)}: ${whole(values[i])}`;
  };
  const leave = () => { cursor.setAttribute("visibility", "hidden"); out.textContent = total; };
  svg.addEventListener("pointermove", point);
  svg.addEventListener("pointerdown", point);
  svg.addEventListener("pointerleave", (e) => { if (e.pointerType === "mouse") leave(); });
  return el("figure", { class: key }, el("figcaption", {}, title, out), svg,
    el("div", { class: "axis" }, el("span", {}, shortDay(data.days[0].day)), el("span", {}, "Today")));
}

function stats() {
  const today = data.days.at(-1), n = data.notices;
  $("numbers").replaceChildren(...[
    ["subscribers", "Subscribers", whole(data.subscribers)], ["joined", "Subscribed today", whole(today.joined)],
    ["opens", "Web app opens today", whole(today.opens)],
    ["notices", n.waiting ? `Notices (${n.waiting} PDFs still to read)` : "Notices in the web app", whole(n.total)],
  ].map(([name, k, v]) => el("div", { class: name }, el("dt", {}, k), el("dd", {}, v))));
  $("charts").replaceChildren(chart("joined", "New subscribers per day"), chart("opens", "Web app opens per day"));
  $("table").replaceChildren(
    el("thead", {}, el("tr", {}, el("th", {}, "Day"), ...COLUMNS.map(([, name]) => el("th", {}, name)))),
    el("tbody", {}, ...data.days.toReversed().map((d) =>
      el("tr", {}, el("td", {}, shortDay(d.day)), ...COLUMNS.map(([key]) => el("td", {}, whole(d[key])))))));
}

function history() {
  const names = { sending: "Sending", done: "Sent", stopped: "Stopped", error: "Failed" };
  const items = data.broadcasts.map((b) => {
    const handled = b.sent + b.blocked + b.failed;
    const item = el("li", {}, el("p", { class: "message", dir: "auto" }, b.text),
      el("p", { class: "note" }, el("span", { class: `state ${b.status}` }, names[b.status]),
        [`${whole(b.sent)} of ${people(b.total)}, ${ago(b.created)}.`,
        b.status === "error" && "Telegram refused the bot's token.",
        b.blocked && `${b.blocked} had blocked the bot and were removed.`,
        b.failed && `${b.failed} failed.`].filter(Boolean).join(" ")));
    if (b.status === "sending") {
      const stop = el("button", { type: "button" }, "Stop sending");
      stop.addEventListener("click", () => act(stop, () => api("stop", { id: b.id })));
      item.append(el("progress", { max: b.total, value: handled, "aria-label": "Progress" }), stop);
    }
    return item;
  });
  $("history").replaceChildren(...(items.length ? items : [el("li", { class: "note" }, "Nothing sent yet.")]));
}

function compose() {
  const text = $("text").value.trim(), busy = data.broadcasts.some((b) => b.status === "sending");
  $("length").textContent = `${whole(text.length)} of 4,096 characters`;
  $("test").disabled = !text;
  $("review").disabled = !text || busy || !data.subscribers;
  if (busy) $("length").textContent += ". Wait for the current broadcast to finish.";
  else if (!data.subscribers) $("length").textContent += ". There are no subscribers yet.";
}

async function refresh() {
  clearTimeout(timer);
  try {
    const running = data?.broadcasts.some((b) => b.status === "sending");
    data = await api("overview");
    $("gate").hidden = true;
    $("panel").hidden = false;
    health();
    if (!running) stats();   // while sending, only the progress changes
    history();
    compose();
    if (data.broadcasts.some((b) => b.status === "sending")) timer = setTimeout(refresh, 2000);
    else if (running) {
      stats();
      $("said").textContent = "";
    }
  } catch (e) {
    if (e instanceof Refused) return refused();
    if (!data) $("gate").textContent = "The panel didn't load. Check your connection. Trying again…";
    timer = setTimeout(refresh, 5000);
  }
}

async function act(button, step) {
  button.disabled = true;
  try {
    return await step();
  } catch (e) {
    if (e instanceof Refused) refused();
    else return "network";
  } finally {
    button.disabled = false;
    await refresh();
  }
}

$("text").addEventListener("input", compose);
$("test").addEventListener("click", async () => {
  const answer = await act($("test"), () => api("test", { text: $("text").value }));
  $("said").textContent = answer === "ok" ? "Sent to you. Check your chat with the bot."
    : "Not sent. Make sure you've sent /start to the bot, then try again.";
});
$("review").addEventListener("click", () => {
  const text = $("text").value.trim();
  // The same text keeps its id, so trying again after a lost reply cannot send it twice.
  if (draft?.text !== text) draft = { id: crypto.randomUUID(), text };
  $("said").textContent = "";
  $("confirm-h").textContent = `Send this to ${people(data.subscribers)}?`;
  $("preview").textContent = text;
  $("send").textContent = `Send to ${people(data.subscribers)}`;
  $("confirm").showModal();
});
$("back").addEventListener("click", () => $("confirm").close());
$("send").addEventListener("click", async () => {
  const answer = await act($("send"), () => api("broadcast", draft));
  $("confirm").close();
  if (answer === "ok") {
    draft = null;
    $("text").value = "";
    compose();
  }
  $("said").textContent = {
    ok: "Sending has started. You can close this panel and it will continue.",
    busy: "Not sent. Another broadcast is still being sent.",
    empty: "Not sent. There are no subscribers yet.",
  }[answer] ?? "No answer from the server. Check the list below before you try again.";
});

ready.then(refresh);
