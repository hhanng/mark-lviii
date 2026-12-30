# Vendored skills

Each skill is pinned to a source commit. Licenses are kept beside the skill.

| Skill | Source | Commit | License | Permissions |
|---|---|---|---|---|
| gemini-live-api-dev | google-gemini/gemini-skills | f4f25e3c8b55af599231b0a00f97dfd56d031cb2 | Apache-2.0 | read only |
| last30days | mvanhorn/last30days-skill | 9e8da8e096b8c15d1e93406d649b7ca80a78f94c | MIT | public web search; cookies disabled |
| productivity | anthropics/knowledge-work-plugins | cda82fc853026cda5cfac488ea6d931cf5c89859 | Apache-2.0 | notes, reminders, calendar |
| study-flashcards | written for Mochi | — | same as Mochi | quiz and notes |
| coding-review | written for Mochi | — | same as Mochi | repo edit; push needs yes |

Scan: `skillspector scan skills/<name>/SKILL.md --no-llm` when the scanner is installed. Otherwise `tools/test_security.py` runs a static review for shell, cookie, and exfiltration instructions.
