# Mochi

A personal AI assistant for Mac. Talk to it in Vietnamese or English and it opens apps, answers questions and handles small tasks.

**[Live demo](https://vuhanhan.com/mochi/#preview)** · **[Download for Mac](https://vuhanhan.com/mochi/#install)**

## What it does

- **Voice chat** in real time
- **Mac control**: apps, windows, volume
- **Everyday help**: web search, weather, reminders
- **Asks first** before deleting files, shutting down or sending a message

## Install

1. Install [Python 3.11](https://www.python.org/downloads/release/python-3119/).
2. Paste this into Terminal:

   ```bash
   git clone https://github.com/hhanng/agent-trio.git mochi && cd mochi && ./mochi/install.sh
   ```

3. Paste your own free [Gemini API key](https://aistudio.google.com/apikey) when Mochi opens.

Your key is stored on your computer in `config/api_keys.json`. Voice audio is sent to Google while a session is open.

## For developers

Python, PyQt6 and the Gemini Live API.

| Folder | Contents |
|---|---|
| `main.py`, `core/` | Voice session and core logic |
| `actions/`, `plugins/` | Tools the assistant can use |
| `gui/` | On-screen interface |
| `memory/`, `config/` | Local memory and settings |

To run from source: `python setup.py`, then `python main.py`.

## Credits and license

Customized from [Mark LVIII](https://github.com/FatihMakes/Mark-LVIII) by [FatihMakes](https://www.youtube.com/@FatihMakes), with changes including the Mochi interface and name, task routing, Spotify, chords and Claude answers.

Licensed under [CC BY-NC 4.0](https://creativecommons.org/licenses/by-nc/4.0/): personal and non-commercial use only. See [LICENSE](LICENSE), which also applies to this version. Bundled model licenses are listed in `models/`.

`core/face_model.obj` is from [MediaPipe](https://github.com/google-ai-edge/mediapipe) (Apache 2.0).
