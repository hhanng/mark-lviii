---
name: productivity
description: Track tasks, notes, reminders, and today's commitments with Mochi's own tools.
license: Apache-2.0
source: anthropics/knowledge-work-plugins productivity/skills/task-management
commit: cda82fc853026cda5cfac488ea6d931cf5c89859
permissions: notes, reminder, calendar, briefing. No shell.
---

# Productivity

Adapted from anthropics/knowledge-work-plugins at commit cda82fc853026cda5cfac488ea6d931cf5c89859 (Apache-2.0). The upstream skill writes `TASKS.md` and a dashboard. Mochi uses its own tools instead.

- Add a task with `notes` action add.
- List or search tasks with `notes`.
- A timed reminder uses `reminder`.
- Today's calendar uses `calendar` or `briefing`.
- What matters today uses `briefing`.

Do not create a dashboard HTML file. Do not send a message or email unless the owner just asked, and only through the normal send rules.

Permissions: local notes, reminders, calendar reads. Writes that invite other people still need a yes.
