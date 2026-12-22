// Telegram's script loads on its own, so the pages still work where telegram.org is slow or blocked.
const system = matchMedia("(prefers-color-scheme: dark)");
export let telegram = null;

function paint() {
  document.documentElement.dataset.theme = telegram?.initData ? telegram.colorScheme : system.matches ? "dark" : "light";
}
system.addEventListener("change", paint);
paint();

export const ready = new Promise((resolve) => {
  const script = document.createElement("script");
  script.src = "https://telegram.org/js/telegram-web-app.js";
  script.onload = () => {
    telegram = window.Telegram?.WebApp ?? null;
    if (telegram?.initData) {
      telegram.onEvent("themeChanged", paint);
      paint();
      const color = getComputedStyle(document.documentElement).getPropertyValue("--green").trim();
      if (telegram.isVersionAtLeast("6.9")) telegram.setHeaderColor(color);
      telegram.ready();
      telegram.expand();
    }
    resolve(telegram);
  };
  script.onerror = () => resolve(null);
  document.head.append(script);
});

/** el("a", { href, class }, child, "text"): text is always set as text, never as HTML. */
export function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) if (v !== false && v != null) node.setAttribute(k, v === true ? "" : v);
  node.append(...children.filter((c) => c != null && c !== false));
  return node;
}
