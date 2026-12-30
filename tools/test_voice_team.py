"""Voice confirmation, ai_team and imessage. Run: .venv/bin/python tools/test_voice_team.py"""
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from actions import ai_team, imessage
from core import confirm, imessage_hub

# This file must not see the Mac's real Hub, Contacts, or people.json.
imessage._book = lambda: {"people": [], "groups": []}
imessage_hub.call = lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("hub client must stay stubbed"))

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
    claude_calls = [c for c in calls if c[0] and c[0][0] == "claude"]
    assert claude_calls[0][1]["cwd"] == str(root / "salon-bot") and "built" in T({"action": "status"})
    T({"action": "reply", "task": "more"}); confirm.resolve(True); time.sleep(0.3)
    claude_calls = [c for c in calls if c[0] and c[0][0] == "claude"]
    assert "--resume=s1" in claude_calls[1][0]

rpc = []
def fake(action, params, timeout=30):
    rpc.append(action)
    return {"imsg_list_chats": {"chats": [{"chat_identifier": "+15555550101", "display_name": "Nam", "chat_id": 1},
                                          {"chat_identifier": "+15555550102", "display_name": "Nam Anh", "chat_id": 2}]},
            "draft_create": {"id": 7}}.get(action, {})
imessage._rpc = fake
imessage_hub.call = fake
imessage._hub_tools = lambda: set()
assert "status=ask" in imessage.imessage({"action": "send", "contact": "na", "text": "yo"})
assert "+15555550101" in imessage.imessage({"action": "send", "contact": "nam", "text": "yo"})
assert "draft_create" not in rpc, "no draft before the yes"
confirm.resolve(True); time.sleep(0.1)
assert rpc[-1] == "draft_create" and approved == [7]
for raw, full in (("214-555-0100", "+12145550100"), ("1 (214) 555-0100", "+12145550100"),
                  ("0912 345 678", "+84912345678"), ("+84912345678", "+84912345678"),
                  ("a@example.com", "a@example.com")):
    assert imessage._dial(raw) == full, raw
real_rpc = imessage._rpc
imessage._rpc = lambda *_a, **_k: {"chats": [
    {"chat_identifier": h, "display_name": "Chú Test", "chat_id": i}
    for i, h in enumerate(("+842145550100", "+12145550100"))]}
imessage_hub.call = imessage._rpc
assert [p["handle"] for p in imessage._find("chú test")] == ["+12145550100"]
imessage._rpc = real_rpc
imessage_hub.call = real_rpc

# One yes sends, through the Hub's own approval command; no yes, no approval.
approved.clear()
imessage._rpc = lambda action, *_a, **_k: {"id": 7} if action == "draft_create" else {}
imessage_hub.call = imessage._rpc
imessage.imessage({"action": "send", "contact": "+12145550100", "text": "hi"})
time.sleep(0.1); assert approved == [], "nothing may be approved before the yes"
read_back(); confirm.voice_turn("đừng gửi", ""); time.sleep(0.1); assert approved == []
imessage.imessage({"action": "send", "contact": "+12145550100", "text": "hi"})
read_back(); confirm.voice_turn("ok gửi đi", ""); time.sleep(0.1); assert approved == [7]

# "A GIF that says X" must say X, and only X: these are real Tenor descriptions.
says = lambda alt: imessage._gif_says(alt, "It Worked!")
assert says('a man in a brown hoodie says " it worked " in white letters') == 0
assert says("a cartoon of an old man with glasses says it worked") == 0
assert says("a man in a suit and bow tie says it worked brilliantly on the bottom") == 1
for wrong in ('a man and the words " i don t think it worked " behind him',
              'a sign that says " you don t deserve working headphones "', "a cartoon of people celebrating success"):
    assert says(wrong) is None, wrong
assert imessage._gif_says("two cartoon characters in front of a sign that says chúc mung", "Chúc mừng") == 0, "Tenor drops accents"

# A yes counts at once, and the model calling the tool again neither asks nor sends twice.
approved.clear()
made = []
real_search = imessage.search_and_download_gif
imessage.search_and_download_gif = lambda q, says="": made.append(q) or (Path(f"/tmp/{q}-{len(made)}.gif"), "a cat waves")
gif = {"action": "send_gif", "contact": "+12145550100", "gif_query": "cat"}
imessage.imessage(gif); confirm.voice_early("ok"); time.sleep(0.1)
assert approved == [], "a yes before the question was spoken"
read_back()
assert "Already asked" in imessage.imessage(gif) and made == ["cat"], "no second GIF while waiting"
confirm.voice_early("ok đổi thành"); time.sleep(0.1); assert approved == [], "not a plain yes"
confirm.voice_early("Sent."); time.sleep(0.1); assert approved == [7]
assert "[CONFIRMED]" in imessage.imessage(gif) and made == ["cat"]
confirm.voice_turn("Sent.", "Đang gửi."); time.sleep(0.1); assert approved == [7], "one yes sends once"
confirm.new_utterance()
assert "NOT done yet" in imessage.imessage(gif), "asking for it again later asks again"
read_back(); confirm.voice_early("đừng"); time.sleep(0.1)
assert approved == [7] and not confirm.pending_title()

# The question describes the GIF that was found, and no match means nothing to send.
assert "a cat waves" in imessage.imessage({**gif, "gif_text": "it worked"})
read_back(); confirm.voice_early("đừng"); time.sleep(0.1)
def no_match(*_a):
    raise LookupError("no GIF found that says 'it worked'")
imessage.search_and_download_gif = no_match
res = imessage.imessage({"action": "send_gif", "contact": "+12145550100", "gif_text": "it worked"})
assert "status=failed" in res and "make_gif" in res and not confirm.pending_title()
imessage.search_and_download_gif = real_search
imessage._rpc = real_rpc
imessage_hub.call = real_rpc

# Someone with no chat is found in Apple Contacts. Nothing here may really dial.
from actions import call
opened = []
call.subprocess = type("S", (), {"run": staticmethod(lambda argv, **k: opened.append(argv[1]) or type("R", (), {"returncode": 0}))})
call.platform = type("P", (), {"system": staticmethod(lambda: "Darwin")})
imessage._book = lambda: {"people": [], "groups": []}
book = {"Dr Test": ["(214) 555-0100", "dr@example.com"], "Two Test": ["2145550101", "+84 912 345 678"],
        "Mail Test": ["m@example.com"], "Odd Test": ["5550100"]}

def _stub_hub(action, params=None, timeout=30):
    params = params or {}
    if action == "imsg_list_chats":
        return {"chats": []}
    if action == "contacts_search":
        query = params.get("query")
        return {"readable": True, "contacts": [
            {"name": n, "handles": h} for n, h in book.items() if n == query]}
    raise RuntimeError(f"unexpected hub call {action}")

# Hermetic: neither the action nor the hub client may reach a real daemon.
imessage._rpc = _stub_hub
imessage_hub.call = _stub_hub
call.call({"contact": "Dr Test", "kind": "phone"}); assert opened == ["tel://+12145550100"]
call.call({"contact": "Mail Test"}); assert opened[1:] == ["facetime://m@example.com"]
assert "status=ask" in call.call({"contact": "Two Test", "kind": "phone"})
assert "country code" in call.call({"contact": "Odd Test", "kind": "phone"})
assert "status=ask" in call.call({"contact": "Nobody", "kind": "phone"})
assert "status=failed" in call.call({"contact": "Mail Test", "kind": "phone"})

def _no_contacts(action, params=None, timeout=30):
    if action == "imsg_list_chats":
        return {"chats": []}
    if action == "contacts_search":
        return {"readable": False, "contacts": []}
    raise RuntimeError(f"unexpected hub call {action}")

imessage._rpc = _no_contacts
imessage_hub.call = _no_contacts
fda = call.call({"contact": "Dr Test"})
assert "Full Disk Access" in fda and len(opened) == 2, fda
imessage._rpc = real_rpc
imessage_hub.call = real_rpc

print("all passed")
