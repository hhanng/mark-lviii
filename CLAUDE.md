# Mochi

## Keep this file current

Whenever Han Han says something about Mochi, update the "Context" section below in the same turn, without being asked.

- Capture decisions, requirements, preferences, changes of direction, and open questions.
- Record only what Han Han said or confirmed. Mark anything inferred as "(assumption)".
- Replace outdated entries instead of adding contradicting ones. Use absolute dates.
- Skip small talk, one-off task details, and anything the code already shows.
- Never store secrets or API keys here.
- Mention what was saved in one line of the reply.

## Context

- Mochi's code and notes are unified in `~/projects/ai-agents/mochi`, and the GitHub repo was renamed to `hhanng/mochi` (2026-12-29).
- Han Han is female (she/her), not male; never address her as "anh" (2026-12-29).
- Mic & camera must be Mac-only (`MacBook Air Microphone` + `FaceTime HD Camera`): no iPhone Continuity Mic/Camera and no phone dashboard `/ws/phone-audio` relay (2026-12-29).
- Mochi must speak English ONLY by default, even when Han Han speaks Vietnamese, unless Han Han explicitly asks Mochi to speak Vietnamese (2026-12-29). Switch back to English when asked, and every new session starts in English. Config key: `reply_language` (default `en`).
- Outgoing texts Mochi drafts or sends default to English (2026-12-30). Per-recipient overrides live only in the local vault, not in the repo: `text_language: en` always English and translates Vietnamese dictation faithfully while keeping names; `text_language: match` sends in the language spoken. A group chat is English if any member is `en`. When Mochi translates, the confirmation/cancel window must show the translated text.

### Sending GIFs and files over iMessage (2026-12-29)

- Attachments need the `imsg` CLI at `/opt/homebrew/bin/imsg`. Without it, iMessage Hub can send only text, and attachments fail with `imsg CLI not found`.
- Han Han's fix for that error: `brew install steipete/tap/imsg`.
- If brew stops with `Your Command Line Tools (CLT) does not support macOS 26`, the CLT must be updated first. For this reason v0.22.3 was installed by hand from the same release zip, with its sha256 checked against the formula. The files are in `~/.local/share/imsg/0.22.3`, and `/opt/homebrew/bin/imsg` is a small wrapper script.
- To move to the brew version later: update the CLT, run `brew install steipete/tap/imsg`, then `brew link --overwrite imsg`.
- Confirmed working on 2026-12-29: Han Han received a test GIF sent through the Hub (`draft_create`, then `draft_request_send`). This path runs `imsg` inside the Hub daemon, which has Full Disk Access.
- How Mochi sends (decided by Han Han, 2026-12-29): after Han Han's yes, Mochi runs `imessage-hub approve`, and that command has the Hub daemon do the send. Mochi.app does not get Full Disk Access. Before this change, every Mochi send failed with `authorization denied (code: 23)`, because `imsg` ran under Mochi.app. The fix is live in the Hub. On 2026-12-29 Mochi sent a text and an attachment this way (drafts 57 and 58), and Han Han said it is done.
- Voice only (decided by Han Han, 2026-12-29): a spoken yes confirms, with no CONFIRM button, and it must act right away. This applies to every Mochi confirmation, not only iMessage. The banner only shows what is asked, and closes after 90 seconds. Mochi's microphone is closed while Mochi speaks, so a yes counts only after the question ends.
- The Hub's Bearer token must not be able to approve a send. Approval stays behind the Web Inbox's CSRF check.

- When Han Han asks for a GIF with certain words, the GIF must show those words. On 2026-12-29 Mochi sent his uncle three wrong GIFs in place of "It Worked", because it searched for paraphrases and took the first Tenor result without checking it. `gif_text` was added that day to fix this. It checks Tenor's description of each GIF, not the picture itself. Mochi must be restarted to load it, and it has not been tried by voice yet.
- The confirmation now says what the found GIF shows, not what was searched for. If that is wrong, Han Han says no.

How to send:

1. Check `imsg_status` on the Hub: `imsg_available` and `chat_db_readable` must both be true. They describe the daemon only, not Mochi's own permissions.
2. In Mochi, use the `imessage` tool:
   - `send_gif` with `gif_query`: find an existing GIF. This is the default for a GIF request.
   - `send_gif` with `gif_text`: find a GIF that has these exact words in it, for example `gif_text="It Worked"`. Copy the words as Han Han said them. Do not paraphrase them, and do not add style words such as "animated text". If no GIF matches, nothing is sent, and Mochi offers `make_gif` with those words as `caption`.
   - `make_gif` with `gif_query` and an optional `caption`: create a new GIF.
   - `send` with `attachment_path`: send a local photo, video, or file. Never use `send` for a GIF request, or after `send_gif` or `make_gif`.
3. From another agent, use the Hub tools: `imsg_list_chats` with `include_previews=False`, then `draft_create` with an absolute `attachment_path`, then `draft_request_send`.
4. Never call `imsg send` directly. It skips the Hub's approval gate.
5. The Hub rejects empty files, files over 100 MiB, and files from sensitive locations.
6. "Sent" means handed to Messages, not delivered. Check Messages before retrying, to avoid sending twice.

### Calling people (2026-12-29)

- Han Han wants Mochi to call other people using the numbers in their contacts.
- Mochi's `call` tool starts a FaceTime video, FaceTime audio, or phone call. macOS then shows its own prompt, and Han Han must press Call.
- Mochi looks for a person in this order: nicknames in `config/people.json`, iMessage chats, then Apple Contacts.
- Mochi.app has no Contacts permission. It asks the Hub (`contacts_search`), whose daemon can read Apple Contacts.
- The Contacts step was added on 2026-12-29. It is live since the Hub and Mochi restart that day, and searching the real contacts works. No real call has been tested yet. Merged into `main` and pushed to GitHub in both imessage-hub and mark-lviii on 2026-12-29.

### Plugins (2026-12-29)

- Han Han asked for a trial plugin. `plugins/random_pick.py` picks one of the listed options at random, or flips a coin. It passed a test through Mochi's plugin loader, but has not been tried by voice. Committed and pushed to `main` on 2026-12-29.
- Added `plugins/agent_skills.py`: discovers and loads Han Han's installed Claude Code & Antigravity `SKILL.md` skills (`~/.claude/skills`, `~/.agents/skills`, `~/.gemini/config/skills`, `mochi/skills`) on demand without bloating Mochi's voice prompt (2026-12-29).
- Mochi finds new plugins only at startup, so restart it after adding one.

### Security, Memory, Intent & iMessage Upgrade (2026-12-29)

- Completed security hardening across Mochi (`mark-lviii`) and iMessage Hub (`imessage-hub`):
  - Shared `core/secguard.py`: blocks reading secrets (`api_keys.json`, `~/.imessage-hub/token`, `.env`, SSH/private keys), blocks writes into Mochi's own repo / home dotfiles / `~/Library`, voice-gates keyboard/mouse input when a terminal, IDE, agent app, or Hub Web Inbox is frontmost, and tracks per-turn untrusted taint so injected web/message/file content cannot call `save_memory`.
  - Voice-gated code execution (`code_helper` run/build/auto, `dev_agent` build/improve, `file_processor` run) and `prompt`/`task` routines; prevented `confirm.request` from silently overwriting an existing pending confirmation; blocked non-http(s) URL schemes in `browser_control`; redacted tool argument values in `Mochi.log`; `chmod 600` on private config/memory files; set `send_approval_mode = "mac_dialog"` in `~/.imessage-hub/config.toml` and added `api_keys.json` to Hub's attachment blocklist.
  - Confirmation banner for iMessage attachments always reveals `+ file: <path>` alongside any text.
- Memory fixes: identity no longer eats the 900-char prompt budget, ISO timestamps rank newest saves first, atomic `0o600` saves with `RLock` and corrupt-file backup, explicit "remember this" always calls `save_memory` and confirms briefly, and `recall_memory` supports Vietnamese accent folding + common synonyms + lists available keys on miss.
- iMessage upgraded beyond raw `khanimation/imessage-hub`: added `smart_reply` (chat + voice style + contact profile in one call), `search`, `chats`, `profile`, `staged`, `sync_staged` (confirmed), `drafts`, `learn_voice`, enhanced `inbox`, and accent-folded nickname matching.
- Updated `config/personal_prompt.txt` with Han Han's Vietnamese/English intent rules for GIFs, iMessage, memory, and confirmations.
- Verified with `tools/test_memory_and_dashboard.py`, `tools/test_voice_team.py`, and `tools/test_mochi_hanhan_sim.py`.
- Pass-2 Red-Team Pentest & Agentic Upgrade (2026-12-29):
  - Red-team hackability score dropped from **82/100 -> ~15/100** after fixing all Pass-2 bypasses (`dev_agent` mode/traversal/pip/`shell=True`, `computer_settings` sensitive-app bypass, `desktop.set_wallpaper` & `window_control` AppleScript injection, `file_processor` Zip/Tar Slip, `browser_control` localhost/Hub/metadata SSRF block, `secguard` `/etc->/private/etc` + `/Applications`, `file_controller` symlink copy & protected delete, `tasks/engine.py` `_copy_inputs` secret check, `daily_check`/`news_watch`/`screen_process`/plugin taint tracking, `paste_to_ai`/`game_updater`/`routines` gating, `dashboard` `socketfilterfw` quoting + HTTPS enabled).
  - Upgraded Mochi into a real agent: enabled bounded Live thinking (`thinking_enabled=true`, `thinking_budget=1024`) + full background worker thinking (`core/tasks/brain.py`), in-band self-correction (`outcome.failed(..., recoverable=True)` without out-of-band `speak_error`), context-aware read-only codebase `ask_claude` (`--model sonnet --allowedTools Read,Glob,Grep`), parallel execution of independent read-only tools in `main.py`, live situational awareness (`core/situation.py`), and Anthropic-style Plan-Act-Verify + 3-tier delegation in `core/prompt.txt`.
