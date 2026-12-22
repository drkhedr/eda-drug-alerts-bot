"""Runs the real Worker in Cloudflare's local runtime. Needs `npm install` in worker/."""
import hashlib, hmac, json, os, signal, subprocess, sys, time
from pathlib import Path
from urllib.parse import urlencode

import pytest, requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_bot import B, Fake

DIR = Path(__file__).resolve().parents[1] / "worker"
pytestmark = pytest.mark.skipif(not (DIR / "node_modules").exists(), reason="run npm install in worker/")
TOKEN, URL = "1:TEST", "http://127.0.0.1:8799"


@pytest.fixture(scope="module")
def tg(tmp_path_factory):
    fake = Fake()
    secrets = subprocess.run([sys.executable, DIR.parent / "bot.py", "worker-secrets"], check=True, text=True,
                             capture_output=True, env={**os.environ, "TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_ADMIN_ID": "42",
                                                        "CHECK_TRIGGER_TOKEN": "PAT", "GITHUB_REPOSITORY": "me/repo"}).stdout
    args = [f"{k}:{v}" for k, v in json.loads(secrets).items()]
    args.append(f"TELEGRAM_API:http://127.0.0.1:{fake.srv.server_port}")
    args.append(f"GITHUB_API:http://127.0.0.1:{fake.srv.server_port}")
    env = {k: v for k, v in os.environ.items() if "proxy" not in k.lower()}
    p = subprocess.Popen(["npx", "wrangler", "dev", "--test-scheduled", "--port", "8799", "--persist-to",
                          str(tmp_path_factory.mktemp("w"))] + [x for a in args for x in ("--var", a)],
                         cwd=DIR, env=env, start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(60):
        try:
            requests.get(URL, timeout=2); break
        except requests.RequestException:
            time.sleep(0.5)
    yield fake
    os.killpg(p.pid, signal.SIGTERM)


def post(update, secret=None):
    return requests.post(URL + "/telegram", json=update, headers={
        "X-Telegram-Bot-Api-Secret-Token": secret or B.derived(TOKEN, "webhook")}, timeout=10).status_code


def say(text, chat=7, kind="private"):
    return post({"update_id": 1, "message": {"chat": {"id": chat, "type": kind}, "from": {"id": chat}, "text": text}})


def init_data(user=42, age=0, token=TOKEN):
    """What Telegram gives a page it opens, signed as Telegram signs it."""
    d = {"auth_date": str(int(time.time()) - age), "query_id": "q", "signature": "s",
         "user": json.dumps({"id": user, "first_name": "عبد & co"}, ensure_ascii=False)}
    key = hmac.new(b"WebAppData", token.encode(), hashlib.sha256).digest()
    check = "\n".join(f"{k}={d[k]}" for k in sorted(d))
    return urlencode({**d, "hash": hmac.new(key, check.encode(), hashlib.sha256).hexdigest()})


def admin(path, body=None, data=None):
    return requests.request("POST" if body else "GET", f"{URL}/admin/api/{path}", json=body, timeout=10,
                            headers={"Authorization": "tma " + (init_data() if data is None else data)})


def finished(id):
    for _ in range(100):
        b = next(b for b in admin("overview").json()["broadcasts"] if b["id"] == id)
        if b["status"] != "sending":
            return b
        time.sleep(0.2)
    raise AssertionError("broadcast did not finish")


@pytest.fixture
def people(tg):
    w = B.Worker(URL, TOKEN)
    for p in w.subscribers():
        w.unsubscribe(p)
    def add(ids):
        for i in ids:
            say("/start", i)
        tg.sent.clear()
    yield add
    tg.fail = {}
    for p in w.subscribers():
        w.unsubscribe(p)


def test_outsiders_are_refused(tg):
    assert post({"message": {"chat": {"id": 666, "type": "private"}, "text": "/start"}}, "wrong") == 403
    for h in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": "Bearer undefined"}):
        assert requests.get(URL + "/api/subscribers", headers=h, timeout=10).status_code == 403
    assert B.Worker(URL, TOKEN).subscribers() == []


def test_commands_and_list(tg):
    w = B.Worker(URL, TOKEN)
    replies = lambda: [d["text"] for _, _, d in tg.sent]
    for t in ("/start", "/start@bot", "hi", "/latest"):
        assert say(t) == 200
    say("/start", 5000000000); say("/start", -5, "group")
    assert w.subscribers() == [7, 5000000000]
    r = replies()
    assert "تم اشتراكك" in r[0] and "مشترك بالفعل" in r[1] and "/latest" in r[2] and "غير متاحة" in r[3]
    tg.sent.clear()
    w.set_latest([{"text": "<b>A</b>", "buttons": []}, {"text": "B", "buttons": []}]); say("/latest")
    assert replies() == ["<b>A</b>", "B"]
    tg.sent.clear(); say("/stop"); say("/stop")
    assert "تم إلغاء" in replies()[0] and "غير مشترك" in replies()[1]
    assert w.subscribers() == [5000000000]
    post({"my_chat_member": {"chat": {"id": 5000000000, "type": "private"}, "from": {"id": 5000000000},
                             "new_chat_member": {"status": "kicked"}}})
    assert w.subscribers() == []


def test_private_channel_id_is_told_to_whoever_added_the_bot(tg):
    tg.sent.clear()
    post({"my_chat_member": {"chat": {"id": -1001, "type": "channel"}, "from": {"id": 9},
                             "new_chat_member": {"status": "administrator"}}})
    d = tg.sent[0][2]
    assert d["chat_id"] == "9" and "-1001" in d["text"]


def test_worker_starts_checks_only_when_due(tg):
    """Must run before a test that stores a status, which makes the next check not due."""
    def tick():
        tg.github.clear(); tg.sent.clear()
        assert requests.get(URL + "/__scheduled", params={"cron": "*/10 * * * *"}, timeout=20).status_code == 200
        return list(tg.github)
    tg.github_status = 401
    assert len(tick()) == 1 and [s[0] for s in tg.sent] == ["42"]     # the admin hears the token failed
    assert len(tick()) == 1 and not tg.sent                           # once a day only
    tg.github_status = 204
    path, auth, body = tick()[0]
    assert path == "/repos/me/repo/actions/workflows/bot.yml/dispatches" and auth == "Bearer PAT"
    assert body == {"ref": "main", "inputs": {"action": "scheduled-check"}}
    assert tick() == []                                               # one was started just now


def test_admin_panel_refuses_everyone_else(tg, people):
    people([100])
    other = init_data(user=7)
    forged = other.replace("%22id%22%3A+7", "%22id%22%3A+42")
    assert forged != other
    for data in ("", "x=1", other, forged, init_data(age=7 * 3600), init_data(token="2:OTHER"), init_data() + "&a=b"):
        assert admin("overview", data=data).status_code == 403
        assert admin("broadcast", {"id": "a" * 20, "text": "hi"}, data).status_code == 403
    assert not tg.sent and admin("overview").json()["broadcasts"] == []


def test_admin_command_only_answers_the_admin(tg):
    tg.sent.clear(); say("/admin", 7); say("/admin", 42)
    stranger, owner = [json.dumps(d) for _, _, d in tg.sent]
    assert "/admin\"" not in stranger and f"{URL}/admin" in owner


def test_broadcast_reaches_everyone_once(tg, people):
    people(range(1000, 1095))                       # more than two batches
    tg.fail = {"1003": (403, "Forbidden: bot was blocked by the user"), "1004": (400, "Bad Request: odd"),
               "1050": [(429, "Too Many Requests", {"retry_after": 1})]}
    body = {"id": "first-broadcast-0001", "text": "مرحبا <b>"}
    assert admin("broadcast", body).json() == "ok" and admin("broadcast", body).json() == "ok"
    assert admin("broadcast", {"id": "second-broadcast-002", "text": "x"}).json() == "busy"
    b = finished(body["id"])
    assert (b["status"], b["total"], b["sent"], b["blocked"], b["failed"]) == ("done", 95, 93, 1, 1)
    got = [chat for chat, _, _ in tg.sent]
    assert len(got) == len(set(got)) == 93 and tg.sent[0][2]["text"] == "مرحبا <b>"
    assert 1003 not in B.Worker(URL, TOKEN).subscribers()
    assert admin("broadcast", body).json() == "ok" and len(tg.sent) == 93


def test_broadcast_can_be_stopped_and_tested(tg, people):
    assert admin("test", {"text": "try"}).json() == "ok" and [s[0] for s in tg.sent][-1] == "42"
    assert admin("test", {"text": "x" * 4097}).status_code == 400
    assert admin("broadcast", {"id": "nobody-there-000001", "text": "x"}).json() == "empty"
    people(range(2000, 2060))
    assert admin("broadcast", {"id": "stopped-broadcast-01", "text": "x"}).json() == "ok"
    admin("stop", {"id": "stopped-broadcast-01"})
    assert finished("stopped-broadcast-01")["status"] == "stopped"
    time.sleep(0.5); n = len(tg.sent); time.sleep(1.5)
    assert len(tg.sent) == n < 60


def test_notices_pages_and_stats(tg):
    w = B.Worker(URL, TOKEN)
    assert requests.put(URL + "/api/notices", json={}, timeout=10).status_code == 403
    make = lambda n, **k: {"id": f"2026-{n}", "year": 2026, "number": n, "type": "سحب", "title": f"D{n}",
                           "file_url": f"https://x/{n}.pdf", "page_url": "https://x/", **k}
    w.update_notices([B.web_notice(make(n), 3) for n in (1, 2, 3)])
    w.update_notices([B.web_notice(make(1, title="new"), 0)], ["2026-3|https://x/3.pdf"])
    w.set_status({"listing_ok": True, "problems": [], "waiting": 0, "held": 0})
    assert {n["key"]: n["pending"] for n in w.notice_index()} == {"2026-1|https://x/1.pdf": 0, "2026-2|https://x/2.pdf": 3}
    r = requests.get(URL + "/notices.json", timeout=10)
    assert [n["title"] for n in r.json()["notices"]] == ["D2", "new"] and r.json()["checked"]
    again = requests.get(URL + "/notices.json", headers={"If-None-Match": r.headers["ETag"]}, timeout=10)
    assert again.status_code == 304 and not again.content
    o = admin("overview").json()
    assert o["notices"] == {"total": 2, "waiting": 1} and len(o["days"]) == 30 and o["days"][-1]["opens"] >= 2
    for path in ("/", "/admin"):
        page = requests.get(URL + path, timeout=10)
        assert page.status_code == 200 and "telegram.org" in page.headers["Content-Security-Policy"]
