"""Runs the real bot code against local stand-ins for Telegram, the Worker and the EDA site."""
import json, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bot as B


class Fake:
    def __init__(self):
        self.sent, self.fail = [], {}
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a): pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"] or 0))
                method = self.path.rsplit("/", 1)[1]
                if "multipart" in self.headers.get("Content-Type", ""):
                    chat = raw.split(b'name="chat_id"\r\n\r\n')[1].split(b"\r\n")[0].decode()
                    data = {"chat_id": chat, "upload": b"%PDF" in raw}
                elif "json" in self.headers.get("Content-Type", ""):
                    data = json.loads(raw)
                    data["chat_id"] = str(data["chat_id"])
                else:
                    data = {k: v[0] for k, v in parse_qs(raw.decode()).items()}
                status, body = 200, {"ok": True, "result": True}
                if method.startswith("send"):
                    err = fake.fail.get(data["chat_id"])
                    if isinstance(err, list):
                        err = err.pop(0) if err else None
                    if err:
                        status, body = err[0], {"ok": False, "error_code": err[0], "description": err[1],
                                                "parameters": err[2] if len(err) > 2 else {}}
                    else:
                        fake.sent.append((data["chat_id"], method, data))
                        body["result"] = {"document": {"file_id": "FID"}}
                out = json.dumps(body).encode()
                self.send_response(status); self.end_headers(); self.wfile.write(out)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def to(self, chat):
        return [s for s in self.sent if s[0] == str(chat)]


class FakeWorker:
    def __init__(self):
        self.ids, self.latest, self.down = [], None, False

    def subscribers(self):
        if self.down:
            raise RuntimeError("Cloudflare Worker: HTTP 500")
        return list(self.ids)

    def unsubscribe(self, chat):
        self.ids.remove(chat)

    def set_latest(self, messages):
        self.latest = messages


def rec(n, **k):
    return {"id": f"2026-{n}", "year": 2026, "number": n, "type": "سحب", "title": f"Drug {n}",
            "recall_class": "II", "file_url": f"https://edaegypt.gov.eg/media/x/{n}-سحب.pdf",
            "page_url": "https://edaegypt.gov.eg/ar/", **k}


@pytest.fixture
def env(tmp_path, monkeypatch):
    fake = Fake()
    fake.worker = FakeWorker()
    site = {"records": [rec(2), rec(1)], "problems": [], "reliable": True, "pdf_error": False}
    monkeypatch.setattr(B, "API", f"http://127.0.0.1:{fake.srv.server_port}")
    monkeypatch.setattr(B.time, "sleep", lambda s: None)
    monkeypatch.setattr(B.crawler, "fetch_listing",
                        lambda *a: ([dict(r) for r in site["records"]], list(site["problems"])))

    def details(fetcher, r, out):
        if site["pdf_error"]:
            raise RuntimeError("HTTP 503")
        good = site["reliable"]
        r.update({k: "" for k in B.crawler.DETAIL_FIELDS}, recall_class="II", reliable=good)
        if good:
            r.update(product=f"Product <{r['number']}> & co", batch_numbers="A1", reason="سبب")
        return r
    monkeypatch.setattr(B.crawler, "add_details", details)

    class F:
        def get(self, url):
            return type("R", (), {"content": b"%PDF-1.4"})

    def make(channel="@chan", **k):
        return B.Bot(B.Telegram("SECRET"), fake.worker, tmp_path, channel, fetcher=F(), **k)
    yield fake, site, make
    fake.srv.shutdown()


def test_first_run_sends_nothing_then_new_goes_once_to_everyone(env):
    fake, site, make = env
    fake.worker.ids = [7]; make().check()
    assert not fake.sent and len(fake.worker.latest) == 2
    site["records"].insert(0, rec(3)); fake.sent.clear()
    b = make(); b.check()
    assert not b.problems and len(fake.to(7)) == 1 and len(fake.to("@chan")) == 1
    text = fake.to(7)[0][2]["text"]
    assert "Product &lt;3&gt; &amp; co" in text and "A1" in text and "رقم 3" in text
    make().check()
    assert len(fake.sent) == 2                      # nothing repeated


def test_worker_outage_loses_nothing(env):
    fake, site, make = env
    fake.worker.ids = [7]; make().check()
    site["records"].insert(0, rec(3)); fake.worker.down = True
    b = make(); b.check(); assert b.problems and not fake.sent
    fake.worker.down = False; make().check(); make().check()
    assert len(fake.to(7)) == 1 and len(fake.to("@chan")) == 1


def test_person_who_left_is_skipped_in_retries(env):
    fake, site, make = env
    fake.worker.ids = [7]; make().check()
    site["records"].insert(0, rec(3)); fake.fail = {"7": (500, "Internal")}
    make().check(); fake.fail = {}; fake.worker.ids = []
    b = make(); b.check()
    assert not fake.to(7) and not b.state.d["outbox"]


def test_blocked_user_removed_and_rate_limit_retried(env):
    fake, site, make = env
    fake.worker.ids = [7, 8]; make().check()
    site["records"].insert(0, rec(3)); fake.sent.clear()
    fake.fail = {"7": (403, "Forbidden: bot was blocked by the user"),
                 "8": [(429, "Too Many Requests", {"retry_after": 1})]}
    b = make(); b.check()
    assert fake.worker.ids == [8] and len(fake.to(8)) == 1 and not b.problems


def test_failed_channel_is_retried_without_repeating_others(env):
    fake, site, make = env
    fake.worker.ids = [7]; make().check()
    site["records"].insert(0, rec(3)); fake.sent.clear()
    fake.fail = {"@chan": (400, "Bad Request: chat not found")}
    b = make(); b.check()
    assert b.problems and len(fake.to(7)) == 1
    fake.fail = {}; make().check()
    assert len(fake.to("@chan")) == 1 and len(fake.to(7)) == 1


def test_unreadable_notice_sends_original_pdf(env):
    fake, site, make = env
    fake.worker.ids = [7]; make().check()
    site["records"].insert(0, rec(3)); site["reliable"] = False; fake.sent.clear()
    make().check()
    assert [s[1] for s in fake.sent] == ["sendDocument"] * 2
    assert fake.sent[0][2]["upload"] and fake.sent[1][2]["document"] == "FID"
    assert "A1" not in fake.sent[1][2]["caption"]


def test_pdf_failure_waits_then_sends_link(env):
    fake, site, make = env
    make().check()
    site["records"].insert(0, rec(3)); site["pdf_error"] = True
    make().check(); make().check(); assert not fake.sent
    make().check()
    assert len(fake.sent) == 1 and "Drug 3" in fake.sent[0][2]["text"]


def test_flood_is_held_until_released(env):
    fake, site, make = env
    make().check()
    site["records"] = [rec(n) for n in range(30, 0, -1)]
    b = make(); b.check()
    assert not fake.sent and b.problems and len(b.state.d["held"]) == 28
    make().check(); assert not fake.sent
    b = make(); b.release_held(); b.deliver()
    assert len(fake.to("@chan")) == 28 and not b.state.d["held"]


def test_changed_file_is_marked_updated(env):
    fake, site, make = env
    make().check()
    site["records"][0]["file_url"] = "https://edaegypt.gov.eg/media/y/2.pdf"
    make().check(); make().check()
    assert len(fake.sent) == 1 and "تم تحديث" in fake.sent[0][2]["text"]


def test_incomplete_first_check_records_nothing(env):
    fake, site, make = env
    site["problems"] = ["2025 listing: timeout"]
    b = make(); b.check()
    assert b.problems and b.tracker.seen is None


def test_long_notice_falls_back_to_pdf():
    m = B.compose({**rec(3), "reliable": True, "pdf": True, "product": "x", "reason": "س" * 5000})
    assert m["kind"] == "document" and len(m["text"]) < 1024


def test_token_never_in_errors(monkeypatch):
    monkeypatch.setattr(B, "API", "http://127.0.0.1:9")
    with pytest.raises(B.TelegramError) as e:
        B.Telegram("SECRET").call("getMe")
    assert "SECRET" not in str(e.value)


def test_scheduled_failures_alert_third_time_then_daily(env):
    b = env[2]()
    assert [i for i in range(1, 100) if b.should_alert(True)] == [3, 51, 99]
    assert not b.should_alert(False) and b.state.d["bad_runs"] == 0


def test_fraud_notice_does_not_present_company_as_culprit():
    m = B.compose({**rec(3), "type": "غش تجاري", "reliable": True, "product": "x", "company": "Eva"})
    assert "<b>الشركة المذكورة في المنشور:</b> Eva" in m["text"]
