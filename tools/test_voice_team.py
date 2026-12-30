"""Voice confirmation, ai_team and imessage. Run: .venv/bin/python tools/test_voice_team.py"""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from actions import ai_team, imessage
from core import confirm

# Never the real Hub: an approval here would text a real person.
imessage._HUB = Path("/nonexistent/imessage-hub")
imessage._TOKEN = Path("/nonexistent/token")
approved = []
imessage._approve = lambda i: approved.append(i) or {"sent": True}

ran, said = [], []
confirm.bind(lambda *_: None, lambda: None, say=said.append)


def ask(detail="hi"):
    ran.clear(); said.clear(); confirm.new_utterance()
    return confirm.request("k", "Send to Nam", detail, lambda: ran.append(detail) or "sent")


def read_back():
    confirm.note_spoken()
    confirm.voice_turn("ok nhắn Nam đi", "Gửi Nam nha?")


def settle():
    time.sleep(0.1)
    return list(ran)


for t in ("ok", "Okay.", "Ok, gửi đi", "ừ gửi đi nha", "đồng ý", "Đúng rồi", "yes, send it", "go ahead"):
    assert confirm.spoken_answer(t) is True, t
for t in ("không", "đừng gửi", "ok thôi khoan", "don't send it", "chưa"):
    assert confirm.spoken_answer(t) is False, t
for t in ("", "gửi cho Nam đi", "ok đổi thành 8 giờ", "gửi đi?", "nha", "ok gửi 2"):
    assert confirm.spoken_answer(t) is None, t

ask(); read_back(); confirm.voice_turn("ok", ""); assert settle() == ["hi"] and "sent" in said[0]
confirm.voice_turn("ok", ""); assert settle() == ["hi"], "one yes must run once"
ask(); confirm.voice_turn("ok", ""); assert settle() == [], "a yes before the question was spoken"
ask(); read_back(); confirm.voice_turn("đừng", ""); assert settle() == [] and not confirm.pending_title()
ask(); read_back(); confirm.note_injected(); confirm.voice_turn("", "Claude xong rồi, xem không?"); confirm.voice_turn("ok", "")
assert settle() == [] and "NOT done" in said[0], "a yes to a different question"
ask(); read_back(); confirm.voice_turn("đổi giờ khác", "ok"); confirm.voice_turn("ok", ""); assert settle() == []
ask(); read_back(); confirm.voice_lapse(); confirm.voice_turn("ok", ""); assert settle() == []
ask(); read_back(); ask("hi"); confirm.voice_turn("ok", ""); assert settle() == ["hi"], "same call keeps the yes"
ask(); read_back(); ask("other"); confirm.voice_turn("ok", ""); assert settle() == [], "new content needs a new yes"
ask(); read_back(); confirm._pending.at -= 91; confirm.voice_turn("ok", ""); assert settle() == []
ask(); confirm.resolve(True); assert settle() == ["hi"]
ask(); read_back(); confirm.voice_turn("", "Gửi nha?"); confirm.voice_early("yes"); assert settle() == ["hi"], "the question came in two parts"
ask(); read_back(); confirm.voice_turn("hả", "Gửi nha?"); confirm.voice_early("yes"); assert settle() == ["hi"], "one stray word"

with tempfile.TemporaryDirectory() as tmp:
    root = ai_team.PROJECTS = Path(tmp).resolve()
    ai_team.LOGS = root / "logs"
    (root / "salon-bot").mkdir(); (root / "a" / "dup").mkdir(parents=True); (root / "b" / "dup").mkdir(parents=True)
    T = ai_team.ai_team
    assert ai_team._folders("Salon Bot") == [root / "salon-bot"]
    assert ai_team._folders("../..") == [] and ai_team._folders("/etc") == []
    assert "status=ask" in T({"action": "start", "agent": "claude", "project": "dup", "task": "x"})
    assert "status=ask" in T({"action": "start", "agent": "claude", "project": "nope", "task": "x"})
    assert "status=failed" in T({"action": "start", "agent": "grok", "project": "salon-bot", "task": "x"})
    assert "status=failed" in T({"action": "reply", "task": "x"})
    for a in ("claude", "antigravity"):
        argv, stdin = ai_team._command(a, "--dangerously-skip-permissions", "")
        assert "--dangerously-skip-permissions" not in argv
    calls = []
    class Done: returncode, stdout, stderr = 0, '{"result": "built", "session_id": "s1"}', ""
    ai_team.subprocess.run = lambda argv, **k: calls.append((argv, k)) or Done
    ai_team.shutil.which = lambda n, path=None: n
    T({"action": "start", "agent": "claude", "project": "salon bot", "task": "fix it"})
    assert not calls, "nothing starts before the yes"
    confirm.resolve(True); time.sleep(0.3)
    assert calls[0][1]["cwd"] == str(root / "salon-bot") and "built" in T({"action": "status"})
    T({"action": "reply", "task": "more"}); confirm.resolve(True); time.sleep(0.3)
    assert "--resume=s1" in calls[1][0]

rpc = []
def fake(action, params, timeout=30):
    rpc.append(action)
    return {"imsg_list_chats": {"chats": [{"chat_identifier": "+1555", "display_name": "Nam", "chat_id": 1},
                                          {"chat_identifier": "+1666", "display_name": "Nam Anh", "chat_id": 2}]},
            "draft_create": {"id": 7}}[action]
imessage._rpc = fake
assert "status=ask" in imessage.imessage({"action": "send", "contact": "na", "text": "yo"})
assert "+1555" in imessage.imessage({"action": "send", "contact": "nam", "text": "yo"})
assert "draft_create" not in rpc, "no draft before the yes"
confirm.resolve(True); time.sleep(0.1)
assert rpc[-1] == "draft_create" and approved == [7]
for raw, full in (("214-555-0100", "+12145550100"), ("1 (214) 555-0100", "+12145550100"),
                  ("0912 345 678", "+84912345678"), ("+84912345678", "+84912345678"), ("a@b.co", "a@b.co")):
    assert imessage._dial(raw) == full, raw
real_rpc = imessage._rpc
imessage._rpc = lambda *_a, **_k: {"chats": [
    {"chat_identifier": h, "display_name": "Chú Test", "chat_id": i}
    for i, h in enumerate(("+842145550100", "+12145550100"))]}
assert [p["handle"] for p in imessage._find("chú test")] == ["+12145550100"]
imessage._rpc = real_rpc

# One yes sends, through the Hub's own approval command; no yes, no approval.
approved.clear()
imessage._rpc = lambda action, *_a, **_k: {"id": 7} if action == "draft_create" else {}
imessage.imessage({"action": "send", "contact": "+12145550100", "text": "hi"})
time.sleep(0.1); assert approved == [], "nothing may be approved before the yes"
read_back(); confirm.voice_turn("đừng gửi", ""); time.sleep(0.1); assert approved == []
imessage.imessage({"action": "send", "contact": "+12145550100", "text": "hi"})
read_back(); confirm.voice_turn("ok gửi đi", ""); time.sleep(0.1); assert approved == [7]

# A yes counts at once, and the model sending again neither asks nor sends twice.
approved.clear()
imessage._rpc = lambda action, *_a, **_k: {"id": 7} if action == "draft_create" else {}
again = {"action": "send", "contact": "+12145550100", "text": "again"}
imessage.imessage(again); confirm.voice_early("ok"); time.sleep(0.1)
assert approved == [], "a yes before the question was spoken"
read_back()
assert "Already asked" in imessage.imessage(again)
confirm.voice_early("ok đổi thành"); time.sleep(0.1); assert approved == [], "not a plain yes"
confirm.voice_early("Sent."); time.sleep(0.1); assert approved == [7]
assert "[CONFIRMED]" in imessage.imessage(again)
confirm.new_utterance()
assert "NOT done yet" in imessage.imessage(again), "asking for it again later asks again"
imessage._rpc = real_rpc

print("all passed")
