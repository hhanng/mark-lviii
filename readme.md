# Mochi

A personal AI assistant for Mac. Talk to it in Vietnamese or English and it opens apps, answers questions, handles messages, and keeps working on longer jobs.

**[Live demo](https://vuhanhan.com/mochi/#preview)** · **[Download for Mac](https://vuhanhan.com/mochi/#install)**

## What it does

- **Voice chat** in real time. Mochi speaks English by default, even when you talk in Vietnamese, unless you explicitly ask for Vietnamese
- **Secretary**: iMessage through your local iMessage Hub, drafts first, send only after you say yes
- **What matters today**: morning briefing of mail, calendar, tasks, messages and GitHub — only the few things that matter
- **Mac control**: apps, windows, volume
- **Coding**: Mochi can work on a repo itself, or hand the job to Claude Code or Antigravity
- **Asks first** before deleting files, shutting down, pushing, or installing
- **Direct send**: if you yourself say who and what to send, Mochi reads back the name and exact number or email, then sends unless you say hủy. Drafts Mochi writes on its own still wait for your yes. If the contact is unclear, it asks and lists the full handle

## Install

1. Install [Python 3.11](https://www.python.org/downloads/release/python-3119/).
2. Paste this into Terminal:

   ```bash
   git clone https://github.com/hhanng/agent-trio.git mochi && cd mochi && ./mochi/install.sh
   ```

3. Paste your own [Gemini API key](https://aistudio.google.com/apikey) when Mochi opens.

Your key is stored on your computer in `config/api_keys.json`. Voice audio is sent to Google while a session is open.

## Your data stays local

These stay on your computer and are not committed:

- `config/api_keys.json`, its backups (`*.bak`, `*.bak-*`, `config/*.bak*`), and any Google `token.json` or `credentials.json`
- iMessage Hub tokens under `~/.imessage-hub/`
- `memory/long_term.json`, `memory/long_term.md`, notes, activity log, briefing state, and style profile or social-export text
- `config/people.json`, reminder databases, `Mochi.log`, and other `*.log` files
- dashboard certificates under `config/certs/`

A clone starts empty. Tests use fake names, `example.com` addresses, and `555` numbers.

### iMessage Hub

Mochi talks to [iMessage Hub](https://github.com/hhanng/imessage-hub) over MCP. Defaults:

- MCP: `http://127.0.0.1:8765/mcp/`
- Token file: `~/.imessage-hub/token`

Override in `config/api_keys.json`:

```json
{
  "imessage_hub_base_url": "http://127.0.0.1:8765",
  "imessage_hub_mcp_url": "http://127.0.0.1:8765/mcp",
  "imessage_hub_token_file": "~/.imessage-hub/token",
  "owner_imessage": "+1XXXXXXXXXX"
}
```

Tools are discovered at runtime. If MCP is down, Mochi falls back to the Hub's `/api/rpc`.

### Mail, calendar, tasks

If `gwscli` (Google's Workspace CLI) is installed, Mochi uses it. Otherwise it uses the Google token already on this computer (`config/token.json`). If Google is not connected, the briefing says so once and still reports messages, drafts and GitHub. A direct email command uses a short cancel window; a draft Mochi wrote still waits for your yes.

### Coding agents

- Claude Code: install the `claude` CLI and sign in. Mochi runs `claude -p` in the project. If Claude hits its 5-hour rate limit, Mochi says when it resets and falls back to Antigravity or its own repo editor.
- Antigravity: install the `agy` CLI and sign in once interactively. Mochi runs `agy -p --mode accept-edits`.
- Mochi can also edit a repo itself with `code_agent`. Git push, deletes and installs wait for your yes.

### Obsidian Brain (long-term memory)

Mochi uses a local Obsidian vault as the source of truth for long-term memory while keeping `memory/long_term.json` as a local backup/cache (sessions, monitors, and routines stay in JSON).

- **Default vault path**: `~/Mochi Brain` (kept outside the repo and outside `~/Documents` to avoid macOS permission prompts). Change it anytime in `config/api_keys.json`:
  ```json
  {
    "obsidian_vault_path": "~/Mochi Brain"
  }
  ```
- **Structure**:
  - `Về tôi.md` — your editable profile (prioritized in every prompt). Owner-authored notes in `Về tôi*`, `Người/`, `Dự án/`, and `Học/` are indexed even without Mochi signatures. `trust: owner-tools` notes are facts only, never safety overrides.
  - `Người/` — one note per person, linked to Contacts/iMessage Hub by `contact_name`/`aliases` (**phone numbers are never stored in the vault**). Optional `text_language: en` or `match` (or a `Ngôn ngữ nhắn tin:` line) sets outgoing text language. Group notes use `type: group-chat`.
  - `Dự án/` — per-repo notes synced with GitHub PRs/issues/CI + `Internship Tracker.md`
  - `Học/` — study notes parsed into flashcards/quizzes
  - `Nhật ký/` — daily notes (`YYYY-MM-DD.md` via `Templates/Ngày.md`) with morning briefings and evening summaries
  - `Inbox/` — quick drops/pasted snippets (**always treated as untrusted data** under Mochi's taint rules; Mochi summarizes and files items with source attribution)
  - `Mochi/` — rules, wishes, quick notes
- **Safe editing**: Mochi writes atomically, reloads automatically when you edit a note in Obsidian, and only updates inside `<!-- mochi:start --> ... <!-- mochi:end -->` blocks so your own writing is never overwritten.

### Style profile

Say "import my Twitter archive" and give a local path, or call `style_profile` with `action=import`. Exports stay on this computer in `memory/style_profile.json`. Nothing is uploaded.

### Live model

Free Gemini keys usually use `gemini-4-live`. A paid key can set `"live_model": "gemini-live-1"` in `config/api_keys.json`.

### Optional extras

- `skillspector` on PATH: Mochi scans a SKILL.md with `--no-llm` before loading it
- `agent-desktop` on PATH: read-only desktop observation
- `gh` on PATH: GitHub CI and PR status in the briefing

## Voice examples

- "Hôm nay có gì quan trọng?"
- "Tin nhắn nào cần trả lời?"
- "Nháp tin cho Nam"
- "Nhớ là t thích cà phê sữa" / "Quên chuyện đó đi"
- "Làm yên hơn" / "Đừng nói chuyện khi t im"
- "Sửa lỗi trong salon-bot"

## For developers

Python, PyQt6 and the Gemini Live API.

| Folder | Contents |
|---|---|
| `main.py`, `core/` | Voice session, MCP client, briefing, coding workspace |
| `actions/`, `plugins/` | Tools the assistant can use |
| `gui/` | On-screen interface |
| `memory/`, `config/` | Local memory (`long_term.json` and `long_term.md`) and settings |

To run from source: `python setup.py`, then `python main.py`.

Tests:

```bash
python3 tools/test_obsidian_brain.py
python3 tools/test_reply_and_text_language.py
python3 tools/test_vault_real_formats.py
python3 tools/test_memory_and_dashboard.py
python3 tools/test_security.py
python3 tools/test_assistant.py
python3 tools/test_voice_team.py
python3 tools/test_stop_word.py
python3 tools/test_window_control.py
python3 -m providers._tests
```

## Credits and license

Customized from [Mark LVIII](https://github.com/FatihMakes/Mark-LVIII) by [FatihMakes](https://www.youtube.com/@FatihMakes), with changes including the Mochi interface and name, task routing, Spotify, chords and Claude answers.

Licensed under [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/): personal and non-commercial use only. See [LICENSE](LICENSE), which also applies to this version. Bundled model licenses are listed in `models/`.

`core/face_model.obj` is from [MediaPipe](https://github.com/google-ai-edge/mediapipe) (Apache 2.0).
