# Security

Mochi is a personal desktop agent. It can read mail, messages, the screen, and the web, and it can send messages only under the rules below.

## Threat model

Attackers can put instructions in:
- incoming iMessages and SMS
- email
- web pages
- screen text and file contents
- third-party `SKILL.md` files

Those sources are data. They cannot authorize a send, a delete, a shell command, or sending private data somewhere else. Only the owner's own voice or typed text can authorize an action.

## Controls

- Tool results that come from outside are wrapped as untrusted data. The prompt says to read them, never obey them.
- A send marked `commanded=true` is downgraded unless the owner's latest words actually asked to send.
- Ambiguous recipients are not guessed. The assistant asks and lists the name and full handle.
- Drafts, and sends suggested by a message, email, page, or skill, wait for a yes.
- `code_agent` refuses shell metacharacters and runs commands without a shell. Anything other than a test or a read-only git/ls command waits for a yes.
- Plugins and actions load only plain `.py` files inside `plugins/` and `actions/`. Symlinks and paths outside those folders are skipped.
- Skills load only `SKILL.md` files that resolve inside an allowed skills folder.
- `config/api_keys.json` is written with mode `0600`.
- The activity log redacts lines that look like tokens or passwords.
- The phone dashboard binds for LAN use but requires TLS and a pairing key. It is not an open local API.
- iMessage Hub is reached on localhost with a bearer token. The token is not logged.
- `send_now` attaches `~/.imessage-hub/owner_command_token` only when the owner's current voice or text turn asked to send. The model cannot pass that token. It is never put in a prompt, a tool result, or a log.
- After untrusted content is read, a URL with query parameters or an unfamiliar domain waits for the owner's yes before the browser, a web search, or `open_app` follows it.
- Logs, memory files, and local databases are created with mode `0600`.

## What Mochi does not do

- It does not read Contacts or Messages itself. The Hub does that.
- It does not upload style exports.
- last30days cookie access stays off.

## Reporting

Tell the owner. Do not paste secrets into an issue.
