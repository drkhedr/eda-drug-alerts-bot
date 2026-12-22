import { el, ready, telegram } from "./theme.js";
import { index, lotMatches, lots, search } from "./search.js";

const $ = (id) => document.getElementById(id);
const SHOWN_LOTS = 4;
let items = [], type = "";

const isRecall = (n) => n.type === "سحب";
const field = (n, key) => n.fields.find((f) => f[0] === key)?.[2] ?? "";

function count(n) {
  if (n === 0) return "لا توجد منشورات";
  if (n === 1) return "منشور واحد";
  if (n === 2) return "منشوران";
  return n % 100 >= 3 && n % 100 <= 10 ? `${n} منشورات` : `${n} منشورا`;
}

function lotRow(value, query) {
  // The matching batch comes first, so it is never hidden behind "more".
  const all = lots(value).sort((a, b) => lotMatches(b, query) - lotMatches(a, query));
  const row = el("span", { class: "lots" }, el("span", {}, "التشغيلات"));
  for (const lot of all.slice(0, SHOWN_LOTS)) {
    row.append(el("bdi", { class: `lot${/[\u0600-\u06ff]/.test(lot) ? " all" : ""}${lotMatches(lot, query) ? " hit" : ""}` }, lot));
  }
  if (all.length > SHOWN_LOTS) row.append(el("span", {}, `و${all.length - SHOWN_LOTS} غيرها`));
  return row;
}

function contents(n) {
  const link = (href, text) => el("a", { href, target: "_blank", rel: "noopener" }, text);
  const list = el("dl");
  for (const [key, label, value] of n.fields) {
    // Skip what the row above already shows in full.
    if (key === "product" || (key === "batch_numbers" && lots(value).length <= SHOWN_LOTS)) continue;
    list.append(el("dt", {}, label), el("dd", {}, el("bdi", {}, value)));
  }
  return [
    list,
    !n.readable && el("p", { class: "unread" }, "تفاصيل هذا المنشور غير معروضة هنا. اقرأها في المنشور الأصلي."),
    el("div", { class: "links" }, link(n.file || n.page, n.file ? "المنشور الأصلي" : "صفحة المنشورات"),
      n.photo && link(n.photo, "صور المستحضر")),
  ].filter(Boolean);
}

function row(n, query) {
  const batches = field(n, "batch_numbers");
  const names = (field(n, "product") || n.title).split(" | ");
  const box = el("details", {}, el("summary", {},
    el("span", { class: "what" }, el("span", { class: `tag${isRecall(n) ? " recall" : ""}` }, n.type),
      `منشور ${n.number ?? "بدون رقم"} لسنة ${n.year}`),
    el("span", { class: "name" }, ...names.map((name) => el("span", {}, el("bdi", {}, name)))),
    batches && lotRow(batches, query)));
  box.addEventListener("toggle", () => { if (box.open && box.children.length === 1) box.append(...contents(n)); });
  return box;
}

function draw() {
  const query = $("q").value;
  const wanted = items.filter((i) => !type || (type === "recall") === isRecall(i.notice));
  const { exact, close } = search(wanted, query);
  const out = [];
  let year = null;
  for (const { notice } of exact) {
    if (notice.year !== year) out.push(el("h2", {}, String(year = notice.year)));
    out.push(row(notice, query));
  }
  if (close.length) {
    out.push(el("h2", {}, "أسماء قريبة في النطق"), el("p", {}, "قارن الاسم بالمطبوع على العلبة، فقد يكون دواء آخر."),
      ...close.map((i) => row(i.notice, query)));
  }
  $("list").replaceChildren(...out);
  $("status").textContent = exact.length || !query.trim() ? count(exact.length) : close.length ? "لا يوجد تطابق حرفي" : "";
  $("none").hidden = Boolean(exact.length || close.length);
}

function ago(ms) {
  const minutes = Math.round((ms - Date.now()) / 6e4);
  const format = new Intl.RelativeTimeFormat("ar-EG-u-nu-latn", { numeric: "auto" });
  if (minutes > -60) return format.format(minutes, "minute");
  return minutes > -2880 ? format.format(Math.round(minutes / 60), "hour") : format.format(Math.round(minutes / 1440), "day");
}

async function load() {
  $("retry").hidden = true;
  $("status").textContent = "جار تحميل المنشورات…";
  try {
    const r = await fetch("notices.json");
    if (!r.ok) throw new Error(r.status);
    const { checked, notices } = await r.json();
    if (!notices.length) throw new Error("empty");
    items = notices.map(index);
    const years = notices.map((n) => n.year);
    const from = Math.min(...years), to = Math.max(...years);
    $("checked").textContent = `المعروض هنا منشورات ${from === to ? from : `${from} إلى ${to}`}.`
      + (checked ? ` آخر فحص لموقع الهيئة: ${ago(checked)}.` : "");
    $("foot").hidden = false;
    draw();
  } catch {
    $("status").textContent = "تعذر تحميل المنشورات. تأكد من اتصالك بالإنترنت ثم أعد المحاولة.";
    $("retry").hidden = false;
  }
}

$("q").addEventListener("input", () => { if (items.length) draw(); });
$("q").addEventListener("keydown", (e) => { if (e.key === "Enter") e.target.blur(); });   // closes the phone's keyboard
$("retry").addEventListener("click", load);
for (const b of document.querySelectorAll("[data-type]")) {
  b.addEventListener("click", () => {
    type = b.dataset.type;
    for (const other of document.querySelectorAll("[data-type]")) other.setAttribute("aria-pressed", other === b);
    if (items.length) draw();
  });
}
document.addEventListener("click", (e) => {
  const a = e.target.closest("a[target]");
  if (a && telegram?.initData) { e.preventDefault(); telegram.openLink(a.href); }
});
ready.then(() => {
  // On phones only: on a computer this would take over the whole monitor.
  if (telegram?.initData && ["ios", "android"].includes(telegram.platform) && telegram.isVersionAtLeast("8.0")) {
    telegram.requestFullscreen();
  }
});
load();
