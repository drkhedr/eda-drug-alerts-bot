// All stored data: subscribers, notices for the web app, daily counts and broadcasts.
import { DurableObject } from "cloudflare:workers";
import { telegram } from "./telegram.js";

const BATCH = 40;        // the free plan allows 50 outgoing requests per run
const MAX_TRIES = 5;     // for one person, when Telegram or the network fails
const HISTORY_DAYS = 30;

const cairoDay = (t = Date.now()) => new Date(t).toLocaleDateString("en-CA", { timeZone: "Africa/Cairo" });

export class Store extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.sql = ctx.storage.sql;
    this.sql.exec(`
      CREATE TABLE IF NOT EXISTS subscribers (id INTEGER PRIMARY KEY);
      CREATE TABLE IF NOT EXISTS notices (key TEXT PRIMARY KEY, year INTEGER, number INTEGER,
        pending INTEGER, json TEXT);
      CREATE TABLE IF NOT EXISTS counts (day TEXT, name TEXT, n INTEGER, PRIMARY KEY (day, name)) WITHOUT ROWID;
      CREATE TABLE IF NOT EXISTS broadcasts (id TEXT PRIMARY KEY, text TEXT, created INTEGER, finished INTEGER,
        status TEXT, total INTEGER, cursor INTEGER DEFAULT 0, sent INTEGER DEFAULT 0,
        blocked INTEGER DEFAULT 0, failed INTEGER DEFAULT 0, tries INTEGER DEFAULT 0)`);
  }

  rows(query, ...args) { return this.sql.exec(query, ...args).toArray(); }
  count(name, n = 1) {
    if (n) this.sql.exec(`INSERT INTO counts VALUES (?, ?, ?)
      ON CONFLICT (day, name) DO UPDATE SET n = n + excluded.n`, cairoDay(), name, n);
  }

  // --- subscribers ---
  add(id) {
    const added = this.rows("INSERT OR IGNORE INTO subscribers VALUES (?) RETURNING id", id).length > 0;
    if (added) this.count("joined");
    return added;
  }
  remove(ids) {
    let n = 0;
    for (const id of ids) n += this.rows("DELETE FROM subscribers WHERE id = ? RETURNING id", id).length;
    this.count("left", n);
    return n;
  }
  list() { return this.rows("SELECT id FROM subscribers ORDER BY id").map((r) => r.id); }
  subscribers() { return this.rows("SELECT count(*) AS n FROM subscribers")[0].n; }

  async setLatest(messages) { await this.ctx.storage.put("latest", messages); }
  async getLatest() {
    this.count("latest");
    return (await this.ctx.storage.get("latest")) ?? [];
  }

  // --- notices ---
  noticeIndex() { return this.rows("SELECT key, year, pending FROM notices"); }
  updateNotices({ put = [], remove = [] }) {
    for (const key of remove) this.sql.exec("DELETE FROM notices WHERE key = ?", key);
    for (const { key, pending, notice } of put) {
      this.sql.exec("INSERT OR REPLACE INTO notices VALUES (?, ?, ?, ?, ?)",
        key, notice.year, notice.number, pending, JSON.stringify(notice));
    }
    this.page = null;
    return true;
  }
  async setStatus(status) {
    await this.ctx.storage.put("status", { ...status, at: Date.now() });
    if (status.listing_ok) await this.ctx.storage.put("checked", Date.now());
    this.page = null;
  }
  // When the last check finished or was started from here, whichever is later.
  async lastCheck() {
    const status = await this.ctx.storage.get("status");
    return Math.max(status?.at ?? 0, (await this.ctx.storage.get("started")) ?? 0);
  }
  async checkStarted() { await this.ctx.storage.put("started", Date.now()); }
  async mayRemind(every) {
    if (Date.now() - ((await this.ctx.storage.get("reminded")) ?? 0) < every) return false;
    await this.ctx.storage.put("reminded", Date.now());
    return true;
  }
  async notices(etag) {
    this.count("opens");
    if (!this.page) {
      const checked = (await this.ctx.storage.get("checked")) ?? null;
      const list = this.rows("SELECT json FROM notices ORDER BY year DESC, number DESC").map((r) => r.json);
      const body = `{"checked":${checked},"notices":[${list.join(",")}]}`;
      const hash = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(body));
      this.page = { body, etag: [...new Uint8Array(hash, 0, 12)].map((b) => b.toString(16).padStart(2, "0")).join("") };
    }
    return this.page.etag === etag ? { etag } : this.page;
  }

  // --- admin ---
  async overview() {
    const days = {};
    for (let i = HISTORY_DAYS - 1; i >= 0; i--) days[cairoDay(Date.now() - i * 864e5)] = {};
    for (const { day, name, n } of this.rows("SELECT * FROM counts WHERE day >= ?", Object.keys(days)[0])) {
      if (days[day]) days[day][name] = n;
    }
    const [notices] = this.rows("SELECT count(*) AS total, coalesce(sum(pending > 0), 0) AS waiting FROM notices");
    return {
      now: Date.now(), subscribers: this.subscribers(), notices,
      days: Object.entries(days).map(([day, n]) => ({ day, ...n })),
      status: (await this.ctx.storage.get("status")) ?? null,
      broadcasts: this.rows(`SELECT id, text, created, finished, status, total, sent, blocked, failed
        FROM broadcasts ORDER BY created DESC LIMIT 20`),
    };
  }
  async startBroadcast(id, text) {
    // The page picks the id, so tapping twice or retrying after a lost reply cannot send twice.
    if (this.rows("SELECT 1 FROM broadcasts WHERE id = ?", id).length) return "ok";
    if (this.rows("SELECT 1 FROM broadcasts WHERE status = 'sending'").length) return "busy";
    const total = this.subscribers();
    if (!total) return "empty";
    this.sql.exec("INSERT INTO broadcasts (id, text, created, status, total) VALUES (?, ?, ?, 'sending', ?)",
      id, text, Date.now(), total);
    await this.ctx.storage.setAlarm(Date.now());
    return "ok";
  }
  finish(id, status) {
    this.sql.exec("UPDATE broadcasts SET status = ?, finished = ? WHERE id = ? AND status = 'sending'",
      status, Date.now(), id);
  }
  cancelBroadcast(id) { this.finish(id, "stopped"); }

  // Sends the running broadcast in batches. The position is saved after every person.
  async alarm() {
    for (let i = 0; i < BATCH; i++) {
      const [b] = this.rows("SELECT * FROM broadcasts WHERE status = 'sending'");
      if (!b) return;
      const [next] = this.rows("SELECT id FROM subscribers WHERE id > ? ORDER BY id LIMIT 1", b.cursor);
      if (!next) return this.finish(b.id, "done");
      const r = await telegram(this.env, "sendMessage", { chat_id: next.id, text: b.text });
      let outcome = "failed";
      if (r.ok) outcome = "sent";
      else if (r.code === 401 || r.code === 404) return this.finish(b.id, "error");   // the bot token no longer works
      else if (r.code === 403 || r.description.includes("chat not found")) {
        this.remove([next.id]);
        outcome = "blocked";
      } else if (r.code === 429) {
        return this.ctx.storage.setAlarm(Date.now() + (r.retryAfter + 1) * 1000);
      } else if ((r.code === 0 || r.code >= 500) && b.tries + 1 < MAX_TRIES) {
        this.sql.exec("UPDATE broadcasts SET tries = tries + 1 WHERE id = ?", b.id);
        return this.ctx.storage.setAlarm(Date.now() + 10_000);
      }
      this.sql.exec(`UPDATE broadcasts SET cursor = ?, tries = 0, ${outcome} = ${outcome} + 1 WHERE id = ?`, next.id, b.id);
      await new Promise((done) => setTimeout(done, 40));   // Telegram allows about 30 messages a second
    }
    await this.ctx.storage.setAlarm(Date.now() + 500);
  }
}
