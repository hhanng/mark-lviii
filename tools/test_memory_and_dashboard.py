"""Saved facts reach the prompt, and the phone dashboard refuses strangers.
Run: .venv/bin/python tools/test_memory_and_dashboard.py   (uses a temporary memory file)"""
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from memory import memory_manager as mm

mm.MEMORY_PATH = Path(tempfile.mkdtemp()) / "long_term.json"
mm.save_memory({
    "identity": {f"fact_{i}": {"value": "x" * 80, "updated": "2026-12-29"} for i in range(10)},
    "preferences": {f"old_{i}": {"value": "y" * 60, "updated": "2026-12-29"} for i in range(10)},
})
rule = "Always answer in short sentences"
assert mm.remember("new_rule", rule, "Rules").startswith("Remembered")
assert rule in mm.format_memory_for_prompt(mm.load_memory()), "a new fact must reach the prompt"

mm.save_session_summary("talked about GIFs")
mm.remember("x", "y", "sessions")
assert isinstance(mm.load_memory()["sessions"], list)

savers = [threading.Thread(target=lambda n=n: [mm.remember(f"t{n}_{i}", "v") for i in range(30)]) for n in range(2)]
[t.start() for t in savers]; [t.join() for t in savers]
assert sum(k.startswith("t") for k in mm.load_memory()["notes"]) == 60, "two savers must not lose facts"

mm.MEMORY_PATH.write_text('{"identity": {"na', encoding="utf-8")
mm.remember("after", "crash")
assert list(mm.MEMORY_PATH.parent.glob("*.broken-*")), "a damaged file is kept, not written over"

from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from dashboard.server import DashboardServer

server = DashboardServer()
phone = TestClient(server.app)
upload = {"file": ("a.txt", b"hi")}
assert phone.post("/api/upload", files=upload).status_code == 401
assert phone.post("/login", content=b"x" * 2_000_000).status_code == 413
token = phone.post("/login", json={"pin": server.new_key()}).json()["token"]
auth = {"Authorization": f"Bearer {token}"}
assert phone.post("/api/command", json={"text": "hi"}, headers=auth).json()["ok"]

server._tokens["old"] = time.time()
with phone.websocket_connect("/ws?token=old") as ws:
    server._tokens["old"] = 0      # expired while open
    before = server._command_queue.qsize()
    ws.send_json({"type": "command", "text": "bad"})
    try:
        while True:
            ws.receive_json()
    except WebSocketDisconnect:
        pass
    assert server._command_queue.qsize() == before, "an expired socket must not send commands"

for _ in range(6):
    phone.get("/auto-login?key=WRONG")
assert phone.get("/auto-login?key=WRONG").status_code == 429
print("ok")
