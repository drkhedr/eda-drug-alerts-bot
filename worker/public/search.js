// Matching for names typed in Arabic or English, and for batch numbers.

/** Same letters whatever the keyboard: أ/ا, ة/ه, ى/ي, Arabic digits, accents, capitals. */
export function plain(s) {
  return String(s ?? "").normalize("NFKC").toLowerCase()
    .replace(/[\u064b-\u065f\u0670\u0640]/g, "")
    .replace(/[أإآٱ]/g, "ا").replace(/ى/g, "ي").replace(/ة/g, "ه").replace(/ؤ/g, "و").replace(/ئ/g, "ي")
    .replace(/[٠-٩]/g, (d) => d.charCodeAt(0) - 0x660).replace(/[۰-۹]/g, (d) => d.charCodeAt(0) - 0x6f0)
    .replace(/\s+/g, " ").trim();
}
const tight = (s) => s.replace(/[^\p{L}\p{N}]/gu, "");

const ARABIC = { ب: "b", پ: "b", ت: "t", ط: "t", ث: "t", د: "d", ض: "d", ج: "g", چ: "g", غ: "g", ش: "x", س: "s", ص: "s", ز: "s",
  ذ: "s", ظ: "s", ف: "f", ڤ: "f", ك: "k", ق: "k", خ: "k", ل: "l", م: "m", ن: "n", ر: "r" };
const LATIN = { b: "b", p: "b", t: "t", d: "d", g: "g", j: "g", s: "s", z: "s", f: "f", v: "f", k: "k", c: "k", q: "k",
  l: "l", m: "m", n: "n", r: "r", X: "x" };

/** The consonants as heard, so كونفنتين and Conventin are both "knfntn". */
export function sound(word) {
  const w = plain(word).replace(/ph/g, "f").replace(/th/g, "t").replace(/[sc]h/g, "X").replace(/[kg]h/g, "g")
    .replace(/ck/g, "k").replace(/x/g, "ks").replace(/c(?=[eiy])/g, "s");
  return [...w].map((c) => ARABIC[c] ?? LATIN[c] ?? "").join("").replace(/(.)\1+/g, "$1");
}

const SEARCHED = new Set(["product", "company", "batch_numbers", "registration_number", "other", "reason"]);
const words = (s) => plain(s).split(/[^\p{L}\p{N}]+/u).filter((w) => /\p{L}{3}/u.test(w));

export function index(notice) {
  const get = (key) => notice.fields.find((f) => f[0] === key)?.[2] ?? "";
  const names = `${notice.title} ${get("product")}`;
  const list = words(names);
  return {
    notice,
    text: plain([notice.title, notice.type, notice.id, `${notice.number}/${notice.year}`,
      ...notice.fields.filter((f) => SEARCHED.has(f[0])).map((f) => f[2])].join(" ")),
    // Spaces and dashes inside names and batch numbers vary, so these are also compared without them.
    joined: [names, ...get("batch_numbers").split(/[,،;|]/)].map((s) => tight(plain(s))).join(" "),
    // Neighbouring words too, for "Normo tears" written as one word.
    sounds: [...list, ...list.slice(1).map((w, i) => list[i] + w)].map(sound),
  };
}

/** -> { exact, close }: literal matches, and names that only sound like the query. */
export function search(items, query) {
  const q = plain(query);
  if (!q) return { exact: items, close: [] };
  const parts = q.split(" ");
  const whole = tight(q);
  const exact = items.filter((i) => parts.every((p) => i.text.includes(p)) || (whole.length > 2 && i.joined.includes(whole)));
  const heard = words(q).map(sound);
  const digits = parts.filter((p) => /\d/.test(p));
  // An English spelling that matches literally needs no guesses; an Arabic one may still miss names.
  // One consonant is too little to go on.
  if (!heard.length || heard.some((h) => h.length < 2) || (exact.length && !/[\u0600-\u06ff]/.test(q))) return { exact, close: [] };
  const alike = (s, h) => (h.length > 2 ? s.startsWith(h) : s === h);
  const close = items.filter((i) => !exact.includes(i) && digits.every((d) => i.text.includes(d))
    && heard.every((h) => i.sounds.some((s) => alike(s, h))));
  return { exact, close };
}

/** Batch numbers as separate stamps, for display only. */
export const lots = (value) => value.split(/[,،;|]/).map((s) => s.trim()).filter(Boolean);
export const lotMatches = (lot, query) => {
  const q = tight(plain(query));
  return /\d/.test(q) && q.length > 2 && tight(plain(lot)).includes(q);
};
