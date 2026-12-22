// Starts the GitHub job that looks for new notices. GitHub's own schedule proved unreliable, so
// this keeps the time, and leaves GitHub alone when a check already ran recently.
import { telegram } from "./telegram.js";

const DUE = 25 * 60_000;        // looked at every 10 minutes, so a check runs about every 30
const REMIND = 24 * 3600_000;
const REFUSED = "The bot can't start its checks: GitHub refused the token. New alerts may stop or come late. "
  + "Create a new token, save it as the GitHub secret CHECK_TRIGGER_TOKEN, then run the workflow with setup.";

export async function startCheck(env, store) {
  if (!env.CHECK_TRIGGER_TOKEN || !env.GITHUB_REPO) return;
  if (Date.now() - (await store.lastCheck()) < DUE) return;
  let status = 0;
  try {
    const url = `${env.GITHUB_API ?? "https://api.github.com"}/repos/${env.GITHUB_REPO}/actions/workflows/bot.yml/dispatches`;
    const r = await fetch(url, {
      method: "POST", signal: AbortSignal.timeout(20_000),
      headers: { authorization: `Bearer ${env.CHECK_TRIGGER_TOKEN}`, accept: "application/vnd.github+json",
        "content-type": "application/json", "user-agent": "eda-drug-alerts-bot" },
      body: JSON.stringify({ ref: "main", inputs: { action: "scheduled-check" } }),
    });
    status = r.status;
    await r.body?.cancel();
    if (r.ok) return store.checkStarted();
  } catch (e) {
    console.error(`GitHub: ${e.name}`);
  }
  console.error(`GitHub did not start the check: ${status}`);   // tried again in 10 minutes
  if ([401, 403, 404].includes(status) && (await store.mayRemind(REMIND))) {
    for (const id of (env.ADMIN_IDS ?? "").split(",").filter(Boolean)) {
      await telegram(env, "sendMessage", { chat_id: Number(id), text: REFUSED });
    }
  }
}
