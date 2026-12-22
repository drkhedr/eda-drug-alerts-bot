"""Runs the real Worker in Cloudflare's local runtime. Needs `npm install` in worker/."""
import json, os, signal, subprocess, sys, time
from pathlib import Path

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
                             capture_output=True, env={**os.environ, "TELEGRAM_BOT_TOKEN": TOKEN}).stdout
    args = [f"{k}:{v}" for k, v in json.loads(secrets).items()]
    args.append(f"TELEGRAM_API:http://127.0.0.1:{fake.srv.server_port}")
    env = {k: v for k, v in os.environ.items() if "proxy" not in k.lower()}
    p = subprocess.Popen(["npx", "wrangler", "dev", "--port", "8799", "--persist-to",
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
    return post({"update_id": 1, "message": {"chat": {"id": chat, "type": kind}, "text": text}})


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
