#!/usr/bin/env python3
"""Finds new Egyptian Drug Authority notices and sends them to subscribers and one channel.

Runs on GitHub's schedule. The Cloudflare Worker in worker/ answers people and keeps the
subscriber list; this program reads that list from it.

  python bot.py check            # look for new notices, send them
  python bot.py test-channel     # send the newest existing notice to the channel only
  python bot.py send-held        # release notices held back because too many appeared at once
  python bot.py drop-held        # discard them
  python bot.py worker-secrets   # print the Worker's secrets as JSON, for deployment
  python bot.py connect URL      # point Telegram at the deployed Worker

Settings come from the environment: TELEGRAM_BOT_TOKEN (secret), TELEGRAM_CHANNEL (@name or
-100... id, optional), TELEGRAM_ADMIN_ID (optional), STATE_DIR (default ./state), MAX_NEW.
"""
import hashlib, hmac, html, json, logging, os, sys, tempfile, time
from pathlib import Path
from urllib.parse import urlsplit

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent / "crawler"))
import eda_crawler as crawler

log = logging.getLogger("bot")
API = os.environ.get("TELEGRAM_API", "https://api.telegram.org")
TEXT_LIMIT, CAPTION_LIMIT = 4096, 1024
DETAIL_ATTEMPTS = 3   # checks to wait for an unreadable or missing PDF before sending just the link
LATEST = 3
WEB_BATCH = 10        # notices sent to the web app at a time


class TelegramError(Exception):
    def __init__(self, code, text, params=None):
        super().__init__(f"Telegram error {code}: {text}")
        self.code, self.text, self.params = code, text, params or {}


class Telegram:
    def __init__(self, token):
        self.token, self._base = token, f"{API}/bot{token}/"
        self.s = requests.Session()

    def call(self, method, files=None, http_timeout=60, **data):
        data = {k: json.dumps(v) if isinstance(v, (dict, list)) else v for k, v in data.items()}
        for _ in range(4):
            try:
                r = self.s.post(self._base + method, data=data, files=files, timeout=http_timeout)
                body = r.json()
            except (requests.RequestException, ValueError) as e:
                # The original message contains the URL, and the URL contains the token.
                raise TelegramError(0, type(e).__name__) from None
            if body.get("ok"):
                return body["result"]
            params = body.get("parameters", {})
            if body.get("error_code") != 429:
                break
            time.sleep(min(params.get("retry_after", 5), 60) + 1)
        raise TelegramError(body.get("error_code"), body.get("description", ""), params)


def derived(token, purpose):
    """Keys shared with the Worker come from the bot token, so there is one secret to set up."""
    return hmac.new(token.encode(), purpose.encode(), hashlib.sha256).hexdigest()


class Worker:
    """The subscriber list, kept by the Cloudflare Worker."""

    def __init__(self, url, token):
        self.url, self.s = url.rstrip("/"), requests.Session()
        self.s.headers["Authorization"] = "Bearer " + derived(token, "api")

    def call(self, method, path, body=None):
        try:
            r = self.s.request(method, f"{self.url}/api/{path}", json=body, timeout=30)
            if r.status_code == 200:
                return r.json()
            problem = f"HTTP {r.status_code}"
        except (requests.RequestException, ValueError) as e:
            problem = type(e).__name__
        raise RuntimeError(f"Cloudflare Worker: {problem} on {path}")

    def subscribers(self):
        return self.call("GET", "subscribers")

    def unsubscribe(self, chat):
        self.call("POST", "unsubscribe", [chat])

    def set_latest(self, messages):
        self.call("PUT", "latest", messages)

    def notice_index(self):
        """What the web app holds: a list of {key, year, pending}."""
        return self.call("GET", "notices")

    def update_notices(self, put=(), remove=()):
        self.call("PUT", "notices", {"put": list(put), "remove": list(remove)})

    def set_status(self, status):
        self.call("PUT", "status", status)


def connected_worker(tg, token):
    """Telegram knows the Worker's address, so it needs no setting of its own."""
    url = tg.call("getWebhookInfo").get("url", "")
    if not url.endswith("/telegram"):
        raise RuntimeError("The Cloudflare part is not connected yet: run the workflow with setup.")
    return Worker(url[: -len("/telegram")], token)


class State:
    """bot.json: unsent deliveries, held notices, and what /latest currently shows."""

    def __init__(self, folder):
        self.path = Path(folder) / "bot.json"
        self.d = {"outbox": [], "held": [], "attempts": {}, "latest": [], "bad_runs": 0}
        if self.path.exists():
            self.d.update(json.loads(self.path.read_text("utf-8")))

    def save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".part")
        tmp.write_text(json.dumps(self.d, ensure_ascii=False, indent=1), "utf-8")
        tmp.replace(self.path)


def encoded(url):
    return requests.utils.requote_uri(url)


def official_media(url, fetcher):
    """The notices link photos on the EDA's dev host; use the public host if the file is there."""
    p = urlsplit(url)
    if p.netloc == "dev.edaegypt.gov.eg":
        url = p._replace(scheme="https", netloc="edaegypt.gov.eg").geturl()
    try:
        fetcher.get(url)
        return encoded(url)
    except Exception as e:
        log.warning("photo link left out: %s", type(e).__name__)
        return ""


def notice_key(rec):
    return f"{rec['id']}|{rec['file_url']}"


def notice_fields(rec):
    """[key, Arabic label, value] for what can be shown of a notice, in messages and the web app."""
    readable = bool(rec.get("reliable"))
    fields = [("product", "المستحضر", rec["product"] if readable else rec["title"])]
    if rec.get("recall_class"):
        fields.append(("recall_class", "درجة السحب", rec["recall_class"]))
    # On a counterfeit, the named company is usually the one being imitated, not the culprit.
    company = "الشركة" if rec["type"] == "سحب" else "الشركة المذكورة في المنشور"
    if readable:
        fields += [(key, label, rec.get(key)) for label, key in (
            ("التشغيلات", "batch_numbers"), (company, "company"), ("تاريخ الإنتاج", "manufacture_date"),
            ("تاريخ الانتهاء", "expiry_date"), ("رقم التسجيل", "registration_number"),
            ("السبب", "reason"), ("الإجراءات", "actions"), ("بيانات أخرى", "other"),
            ("نصائح للمستهلكين", "consumer_advice"))]
    return [list(f) for f in fields if f[2]]


def web_notice(rec, pending):
    """One notice for the web app. pending: how many more times to try reading its PDF."""
    readable = bool(rec.get("reliable"))
    return {"key": notice_key(rec), "pending": pending, "notice": {
        "id": rec["id"], "year": rec["year"], "number": rec["number"], "type": rec["type"],
        "title": rec["title"], "readable": readable, "fields": notice_fields(rec),
        "file": encoded(rec["file_url"]), "photo": rec.get("photo_link", "") if readable else "",
        "page": encoded(rec["page_url"])}}


def share_links(tg, channel):
    """Lines that lead whoever sees a forwarded or copied alert to the bot and the channel. The
    addresses are written out, so they stay usable where only the text is copied."""
    links = [f"🤖 رابط البوت: https://t.me/{tg.call('getMe')['username']}"]
    if channel.startswith("@"):   # a private channel, set by its id, has no public address
        links.append(f"📢 رابط القناة: https://t.me/{channel[1:]}")
    return links


def compose(rec, links=()):
    """What to send for one notice. Every value is copied from the EDA; nothing is inferred.

    kind "text": the details as a message. kind "document": the EDA's own PDF, for a notice
    whose contents could not be read reliably.
    """
    e = lambda v: html.escape(str(v), quote=False)
    icon = {"سحب": "🔴"}.get(rec["type"], "⚠️")
    head = [f"{icon} <b>{e(rec['type'])}</b>: منشور رقم {rec['number'] or 'غير محدد'} لسنة {rec['year']}"]
    if rec.get("updated"):
        head.insert(0, "🔄 <b>تم تحديث ملف هذا المنشور على موقع الهيئة</b>")
    readable = bool(rec.get("reliable"))
    lines = head + [""] + [f"<b>{k}:</b> {e(v)}" for _, k, v in notice_fields(rec)]
    end = ["", "المصدر: هيئة الدواء المصرية (بوت غير رسمي)"] + ([""] + list(links) if links else [])
    buttons = []
    if rec["file_url"]:
        buttons.append([{"text": "المنشور الأصلي", "url": encoded(rec["file_url"])}])
    if readable and rec.get("photo_link"):
        buttons.append([{"text": "صور المستحضر", "url": rec["photo_link"]}])
    if not buttons:
        buttons.append([{"text": "صفحة المنشورات", "url": encoded(rec["page_url"])}])
    kind = "text"
    text = "\n".join(lines + end)
    if not readable:
        note = "اقرأ التفاصيل في المنشور الأصلي" + (" المرفق." if rec.get("pdf") else ".")
        text = "\n".join(lines + ["", note] + end[1:])
        kind = "document" if rec.get("pdf") else "text"
    elif len(text) > TEXT_LIMIT:
        return compose({**rec, "reliable": False}, links)
    return {"key": notice_key(rec), "kind": kind, "text": text, "buttons": buttons,
            "file_url": rec["file_url"], "file_id": ""}


class Bot:
    def __init__(self, tg, worker, folder, channel="", max_new=15, fetcher=None, links=()):
        self.tg, self.worker, self.state, self.channel, self.max_new = (
            tg, worker, State(folder), channel, max_new)
        self.fetcher = fetcher or crawler.Fetcher(2.0)
        self.tracker = crawler.NoticeTracker(folder)
        self.links = list(links)   # the last lines of every alert
        self.problems = []
        self.listing = None   # the notices on the site now, once read without problems

    # --- notices -------------------------------------------------------------------------

    def with_details(self, rec):
        if rec["file_url"]:
            with tempfile.TemporaryDirectory() as tmp:
                rec = crawler.add_details(self.fetcher, dict(rec), tmp)
            rec["pdf"] = rec["file_url"].lower().endswith(".pdf")
            if rec.get("reliable") and rec.get("photo_url"):
                rec["photo_link"] = official_media(rec["photo_url"], self.fetcher)
        return rec

    def look_for_new(self):
        records, problems = crawler.fetch_listing(self.fetcher, 1)
        self.problems += problems
        if records and not problems:
            self.listing = records
        if self.tracker.seen is None:
            if problems or not records:
                self.problems.append("first check incomplete, nothing recorded")
                return
            self.tracker.unseen(records)
            log.info("First check: %d existing notices recorded, none sent", len(records))
            self.attempt("latest", lambda: self.refresh_latest(records))
            return
        self.attempt("latest", lambda: self.refresh_latest(records))
        new, d = self.tracker.unseen(records), self.state.d
        hold = len(new) > self.max_new
        for rec in new:
            key = f"{rec['id']}|{rec['file_url']}"
            if not hold:
                try:
                    rec = self.with_details(rec)
                except Exception as e:
                    d["attempts"][key] = d["attempts"].get(key, 0) + 1
                    self.problems.append(f"{rec['id']}: PDF not read ({e})")
                    if d["attempts"][key] < DETAIL_ATTEMPTS:
                        self.state.save()
                        continue
            d["attempts"].pop(key, None)
            if hold:
                if key not in [f"{r['id']}|{r['file_url']}" for r in d["held"]]:
                    d["held"].append(rec)
            else:
                self.enqueue(compose(rec, self.links))
            self.state.save()
            self.tracker.mark([rec])
        if hold:
            self.problems.append(f"{len(new)} notices appeared at once, more than {self.max_new}. "
                                 "They are held; run send-held or drop-held.")

    def enqueue(self, msg):
        if msg["key"] in [m["key"] for m in self.state.d["outbox"]]:
            return
        # The channel's current setting is looked up when sending, so it is stored by role.
        msg["to"] = (["channel"] if self.channel else []) + list(self.recipients())
        if msg["to"]:
            self.state.d["outbox"].append(msg)

    def release_held(self):
        while self.state.d["held"]:
            rec = self.state.d["held"][0]
            try:
                rec = self.with_details(rec)
            except Exception as e:
                self.problems.append(f"{rec['id']}: PDF not read, sending the link only ({e})")
            self.enqueue(compose(rec, self.links))
            self.state.d["held"].pop(0)
            self.state.save()

    def refresh_latest(self, records):
        """Give the Worker the messages /latest answers with, when they changed."""
        keys = [f"{r['id']}|{r['file_url']}" for r in records[:LATEST]] + self.links
        if records and keys != self.state.d["latest"]:
            # pdf False: the Worker sends text, so an unreadable notice gets a link, not a file.
            newest = [compose({**self.with_details(r), "pdf": False}, self.links) for r in records[:LATEST]]
            self.worker.set_latest([{"text": m["text"], "buttons": m["buttons"]} for m in newest])
            self.state.d["latest"] = keys
            self.state.save()

    def test_channel(self):
        records, _ = crawler.fetch_listing(self.fetcher, 1)
        self.send(self.channel, compose(self.with_details(records[0]), self.links))

    # --- sending -------------------------------------------------------------------------

    def recipients(self):
        """{code: chat id} for every subscriber. The state is committed to a repository that may be
        public, so it holds these codes, which mean nothing without the bot token, never chat ids."""
        return {derived(self.tg.token, f"subscriber:{chat}"): chat for chat in self.worker.subscribers()}

    def send(self, chat, msg):
        common = {"chat_id": chat, "parse_mode": "HTML", "reply_markup": {"inline_keyboard": msg["buttons"]}}
        if msg["kind"] == "document" and len(msg["text"]) <= CAPTION_LIMIT:
            if msg["file_id"]:
                self.tg.call("sendDocument", document=msg["file_id"], caption=msg["text"], **common)
            else:
                body = self.fetcher.get(msg["file_url"]).content
                name = msg["key"].split("|")[0].replace("/", "-") + ".pdf"
                r = self.tg.call("sendDocument", caption=msg["text"], http_timeout=120,
                                 files={"document": (name, body, "application/pdf")}, **common)
                msg["file_id"] = r.get("document", {}).get("file_id", "")
        else:
            self.tg.call("sendMessage", text=msg["text"], link_preview_options={"is_disabled": True}, **common)
        time.sleep(0.05)   # Telegram allows about 30 messages a second

    def deliver(self):
        """Send everything outstanding. Progress is saved after each message, so a crash or a
        network failure resumes where it stopped instead of repeating or losing messages."""
        d = self.state.d
        for msg in list(d["outbox"]):
            people = self.recipients()
            for to in list(msg["to"]):
                if to != "channel" and to not in people:   # left since it was queued
                    msg["to"].remove(to)
                    continue
                try:
                    self.send(self.channel if to == "channel" else people[to], msg)
                except TelegramError as e:
                    if to != "channel" and (e.code == 403 or "chat not found" in e.text):
                        self.worker.unsubscribe(people[to])      # blocked the bot or deleted the account
                    else:
                        # Kept for the next run. A wrong channel setting lands here too.
                        self.problems.append(f"{msg['key'].split('|')[0]} to "
                                             f"{'the channel' if to == 'channel' else 'a subscriber'}: {e}")
                        continue
                except Exception as e:
                    self.problems.append(f"{msg['key'].split('|')[0]}: {type(e).__name__}")
                    break
                msg["to"].remove(to)
                self.state.save()
            if not msg["to"]:
                d["outbox"].remove(msg)
                self.state.save()

    # --- web app -------------------------------------------------------------------------

    def update_web(self, seconds):
        """Copy the notices to the web app: every title at once, then the PDFs' details for as
        long as the time allows. The rest follows in later runs."""
        if not self.listing or self.state.d["held"]:   # held means the listing looks wrong
            return
        have = {n["key"]: n for n in self.worker.notice_index()}
        current = {notice_key(r): r for r in self.listing}
        years = {r["year"] for r in self.listing}
        gone = [k for k, n in have.items() if n["year"] in years and k not in current]
        if len(gone) > self.max_new:
            log.warning("web app: %d notices left the site at once, kept", len(gone))
            gone = []
        new = [web_notice(r, DETAIL_ATTEMPTS if r["file_url"] else 0) for k, r in current.items() if k not in have]
        if new or gone:
            self.worker.update_notices(new, gone)
        todo = [(r, have[k]["pending"] if k in have else DETAIL_ATTEMPTS)
                for k, r in current.items() if r["file_url"]]
        todo, done, end = [t for t in todo if t[1] > 0], [], time.monotonic() + seconds
        for n, (rec, pending) in enumerate(todo, 1):
            if time.monotonic() > end:
                break
            try:
                done.append(web_notice(self.with_details(rec), 0))
            except Exception as e:
                log.warning("web app: %s: PDF not read (%s)", rec["id"], type(e).__name__)
                done.append(web_notice(rec, pending - 1))
            if len(done) == WEB_BATCH:
                self.worker.update_notices(done)
                done = []
        if done:
            self.worker.update_notices(done)

    def publish(self, seconds):
        """Update the web app and the admin panel. Alerts do not depend on this, so a failure
        here is only logged and never counts as a failed check."""
        d = self.state.d
        for name, step in (
                ("status", lambda: self.worker.set_status({
                    "listing_ok": self.listing is not None, "problems": self.problems[:5],
                    "waiting": len(d["outbox"]), "held": len(d["held"])})),
                ("web app", lambda: self.update_web(seconds))):
            try:
                step()
            except Exception as e:
                log.warning("%s not updated: %s", name, e if isinstance(e, RuntimeError) else type(e).__name__)

    # --- runs ----------------------------------------------------------------------------

    def attempt(self, name, step):
        """One failing step must not stop the others: an EDA outage should not hold up unsent alerts."""
        try:
            step()
        except Exception as e:
            self.problems.append(f"{name}: {e if isinstance(e, (TelegramError, RuntimeError)) else type(e).__name__}")

    def check(self):
        self.attempt("notices", self.look_for_new)
        self.attempt("sending", self.deliver)

    def report(self):
        d = self.state.d
        log.info("%d notices still to send, %d held, %d problems",
                 len(d["outbox"]), len(d["held"]), len(self.problems))
        for p in self.problems:
            log.error(p)
        failed, self.problems = bool(self.problems), []
        return failed

    def should_alert(self, failed):
        """GitHub emails the owner for every failed run. Alert on the third bad check in a row,
        then about once a day, so a short outage of the EDA site stays quiet."""
        before = self.state.d["bad_runs"]
        self.state.d["bad_runs"] = before + 1 if failed else 0
        if self.state.d["bad_runs"] != before:
            self.state.save()
        return self.state.d["bad_runs"] % 48 == 3


def admin_ids(tg, channel):
    """Who may open the admin panel: TELEGRAM_ADMIN_ID, or else the channel's owner."""
    ids = os.environ.get("TELEGRAM_ADMIN_ID", "").replace(" ", "")
    if ids or not channel:
        return ids
    try:
        admins = tg.call("getChatAdministrators", chat_id=channel)
        return ",".join(str(a["user"]["id"]) for a in admins if a["status"] == "creator")
    except TelegramError as e:
        log.warning("The channel's owner could not be read, so nobody can open the admin panel: %s", e)
        return ""


def connect(tg, token, url, admins=""):
    Worker(url, token).subscribers()   # proves the Worker is up and shares our key
    tg.call("setWebhook", url=url.rstrip("/") + "/telegram", secret_token=derived(token, "webhook"),
            allowed_updates=["message", "my_chat_member"])
    commands = [
        {"command": "start", "description": "الاشتراك في التنبيهات"},
        {"command": "stop", "description": "إلغاء الاشتراك"},
        {"command": "latest", "description": "أحدث المنشورات"},
        {"command": "help", "description": "عن البوت"}]
    tg.call("setMyCommands", commands=commands)
    tg.call("setChatMenuButton", menu_button={
        "type": "web_app", "text": "المنشورات", "web_app": {"url": url.rstrip("/") + "/"}})
    for admin in filter(None, admins.split(",")):
        try:
            tg.call("setMyCommands", commands=commands + [{"command": "admin", "description": "Admin panel"}],
                    scope={"type": "chat", "chat_id": int(admin)})
        except TelegramError as e:   # they have not opened the bot yet; /admin works anyway
            log.warning("/admin was not added to the menu: %s", e)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("pdfminer").setLevel(logging.ERROR)
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action not in ("check", "test-channel", "send-held", "drop-held", "worker-secrets", "connect"):
        sys.exit(__doc__)
    scheduled = os.environ.get("SCHEDULED") == "true"
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        print("TELEGRAM_BOT_TOKEN is not set yet.")
        return 0 if scheduled else 1   # no failure emails before setup is finished
    tg, channel = Telegram(token), os.environ.get("TELEGRAM_CHANNEL", "").strip()
    if action == "worker-secrets":
        print(json.dumps({"TELEGRAM_BOT_TOKEN": token, "API_KEY": derived(token, "api"),
                          "WEBHOOK_SECRET": derived(token, "webhook"), "ADMIN_IDS": admin_ids(tg, channel),
                          # Let the Worker start the checks; without the token it leaves them to GitHub.
                          "CHECK_TRIGGER_TOKEN": os.environ.get("CHECK_TRIGGER_TOKEN", "").strip(),
                          "GITHUB_REPO": os.environ.get("GITHUB_REPOSITORY", "")}))
        return 0
    if action == "connect":
        for wait in (5, 10, 20, 30, 0):   # a new workers.dev address takes a moment to work
            try:
                connect(tg, token, sys.argv[2], admin_ids(tg, channel))
                return 0
            except RuntimeError as e:
                log.warning("%s", e)
                time.sleep(wait)
        return 1
    bot = Bot(tg, None, os.environ.get("STATE_DIR", "state"), channel, int(os.environ.get("MAX_NEW") or 15))
    try:
        bot.links = share_links(tg, channel)
        bot.worker = connected_worker(tg, token)
    except (RuntimeError, TelegramError) as e:
        bot.problems.append(str(e))
    if bot.worker is None:
        pass
    elif action == "test-channel":
        if not channel:
            sys.exit("TELEGRAM_CHANNEL is not set.")
        bot.attempt("channel", bot.test_channel)
    elif action == "drop-held":
        bot.state.d["held"] = []
        bot.state.save()
    elif action == "send-held":
        bot.attempt("held", bot.release_held)
        bot.attempt("sending", bot.deliver)
    else:
        bot.check()
        # Scheduled runs stay under a minute, because GitHub bills whole minutes.
        bot.publish(10 if scheduled else 480)
    failed = bot.report()
    if scheduled:
        return 1 if bot.should_alert(failed) else 0
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
