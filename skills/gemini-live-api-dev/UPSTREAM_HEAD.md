---
name: gemini-live-api-dev
description: Use this skill when building real-time, bidirectional audio/video streaming applications with Gemini Live 1 (gemini-live-1), Gemini Live Duplex 1 (gemini-live-duplex-1), and the Live Interactions API (WebRTC and WebSocket on v1beta), or BidiGenerateContent WebSocket apps with gemini-live-1, gemini-4-live (Free tier / history seeding), gemini-4-live-translate, and gemini-transcribe-live-1, or migrating legacy Live models (2.0/2.5/3.1/3.5/3.8). Covers interaction-scoped ephemeral auth tokens, WebRTC media tracks and DataChannel events, 2,000+ preset voices (default Fola), Tier 3 voice replication, thinking_level casing, VAD, async tools, reconnection, Duplex behavior tuning, pricing, rate limits, live translation, and live transcription. SDKs covered - google-genai (Python >= 3.7.0), @google/genai (TypeScript/JavaScript >= 3.7.0).
---

# Gemini Live API Development Skill

## Overview

Build real-time, low-latency voice and video applications over two `v1beta` streaming surfaces:

- **Live Interactions API (`v1beta` — WebRTC and WebSocket; recommended default)**: Unified session API supporting **`gemini-live-1`** (turn-based conversational AV) and **`gemini-live-duplex-1`** (full-duplex overlapping AV). Provides native browser WebRTC with interaction-scoped ephemeral tokens (`auth_tokens/...`) plus server-to-server WebSockets—avoid embedding `GEMINI_API_KEY` or building custom browser WebSocket audio proxies when WebRTC fits.
- **`BidiGenerateContent` (`v1beta` — WebSocket)**: Supported by **`gemini-live-1`**, **`gemini-4-live`** (Free tier / history seeding), **`gemini-4-live-translate`**, **`gemini-transcribe-live-1`**, and third-party voice partner integrations. **Not** supported by `gemini-live-duplex-1`.

> [!NOTE]
> **Interactive world simulation (`models/genie-4`)**: Genie 4 also uses Live Interactions (`interactions.connect()`). Use **`google-gemini/genie-4-live-world`** instead.
>
> **Music generation (`lyria-realtime-exp` shut down Dec 15, 2026)**: Use non-real-time `lyria-4` (or `lyria-3.5` / `lyria-3-clip-preview`) via **`google-gemini/gemini-api-dev`**.

## Models & Routing

| Model | Status | API Surfaces | Paradigm & When to Use |
| :--- | :--- | :--- | :--- |
| **`gemini-live-1`** | **Stable (default)** | Live Interactions (`v1beta` WebRTC & WS) + `BidiGenerateContent` (WS) | **Production default.** Turn-based conversational AV with barge-in, auto/manual VAD (WS only), 70+ languages, 2,000+ preset voices (default `Fola`), Tier 3 custom voice replication, multi-step tools, telephony, and voice partner integrations. Paid tier only. |
| **`gemini-live-duplex-1`** | **Stable** | Live Interactions (`v1beta` only — WebRTC preferred, WS supported; **no** `BidiGenerateContent`) | **Full-duplex overlapping AV peers** on one continuous timeline (natural backchannels, smooth barge-in, continuous 1 FPS camera/screen vision, async tools & Google Search). Optimized for English with preset voices (default `Fola`; no custom voice replication); SynthID audio watermark. Paid tier only (Day-1 caps: 10 / 25 / 50 concurrent sessions). **Do not use in always-on apps** (continuous AV capture can capture bystanders—notify end users and obtain any consent required by law). |
| **`gemini-4-live`** | Stable (retained, no shutdown date) | `BidiGenerateContent` (WS) | Use **only** when specifically required: **Free tier** access, conversation history seeding (`setup.history_config` / `role: "model"` turns), or existing `BidiGenerateContent` integrations staying on `gemini-4-live`. Supports Tier 3 custom voice replication. |
| **`gemini-4-live-translate`** | Stable | `BidiGenerateContent` (WS) | Real-time speech-to-speech translation across 70+ languages (4,900+ pairs), `<2s` start, instant speaker voice replication or preset voice. |
| **`gemini-transcribe-live-1`** | Stable | `BidiGenerateContent` (WS) | Real-time speech-to-text (`8 kHz`/`16 kHz` PCM, 88 languages, 1,000 `custom_vocabulary` terms, `VERBATIM` & `SMART` multi-turn voice editing, Hybrid VAD). |

> [!WARNING]
> **Legacy models** (`gemini-3.8-live`, `gemini-3.8-live-extended-thinking`, `gemini-3.5-live-translate-preview`, `gemini-3.5-transcribe-live`, `gemini-3.1-flash-live-preview`, `gemini-2.5-flash-native-audio-preview-12-2025`, `gemini-live-2.5-flash-preview`, `gemini-2.0-flash-live-001`): Replace conversational models with **`gemini-live-1`** (or **`gemini-4-live`** only for Free tier or history seeding). See [`references/migration.md`](references/migration.md).

## SDKs & `v1beta` Pinning

- **Python**: `google-genai >= 3.7.0` — `pip install -U google-genai`
- **TypeScript / JavaScript**: `@google/genai >= 3.7.0` — `npm install @google/genai`
- `google-genai >= 3.7.0` and `@google/genai >= 3.7.0` work at runtime with Python dicts / untyped JS objects; **full TypeScript and typed Python Live Interactions schemas require the latest SDK release**.

> [!IMPORTANT]
> **Pin `v1beta` everywhere.** SDKs `>= 3.0.0` default to `v1`, while Live Interactions (`interactions.connect`, `auth_tokens`), `BidiGenerateContent`, Ephemeral Tokens, and Voices API require `api_version="v1beta"` / `apiVersion: "v1beta"` (omitting it returns `404`). Legacy `google-generativeai` and `@google/generative-ai` are deprecated—never use them.
