"""Erzeugt das E2E-Walkthrough-Voiceover via ElevenLabs (Voice Sarah).
-> docs/video/e2e_narration.mp3

Narration aus docs/E2E_NARRATION.md (5 Abschnitte: Startseite -> BASISDATENSATZ ->
ERKANNTE MUSTER -> GESAMTGRAPH -> BEST PRACTICE & ENTWICKLUNG). EN, ~150 wpm, ~105 s.
Voice/Model/Settings exakt nach System-Konvention (make_voiceover.py).
"""
import os
import subprocess
import sys

import httpx

from config import settings

OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "video")
os.makedirs(OUT_DIR, exist_ok=True)
OUT = os.path.join(OUT_DIR, "e2e_narration.mp3")

# Finale EN-Narration aus docs/E2E_NARRATION.md, 5 Abschnitte aneinander.
NARRATION = (
    # 1 — Startseite "So laeuft es"
    "Every supplier switch eventually ends on the phone — and VoltVoice learns to make "
    "that call. Here's how it works, end to end. It studies real clearing calls, turns "
    "them into a trained strategy, calls live on that strategy, and gets better with "
    "every conversation. From the recorded ground truth to a strategy that keeps growing "
    "— let's walk it. "
    # 2 — BASISDATENSATZ
    "It starts here, with the base dataset. Thirty curated clearing calls — real "
    "conversations with grid operators, the ground truth. We press 'begin training,' "
    "and the system reads every one: the disclosure, the consent, the digit-by-digit "
    "read-back, how each call actually closed. This is the raw material — thirty proven "
    "cases the strategy is trained from. "
    # 3 — ERKANNTE MUSTER
    "Out of those calls, the patterns surface. The system clusters what keeps recurring "
    "— the objections, the situations, the moves that answer them. Each row is a pattern "
    "it found on its own: how often it appears, and how often it leads to a cleared case. "
    "This is no longer thirty transcripts — it's the structure underneath them, made "
    "readable. "
    # 4 — GESAMTGRAPH
    "Those patterns become one trained strategy graph. Every proven move is a node — "
    "the disclosure, the consent, the read-back, the escalation — and every edge is "
    "weighted by its real success rate. This is the full map the agent reasons over: "
    "for any situation, it already knows the best next move. The whole strategy, in one "
    "picture, ready before a single live call. "
    # 5 — BEST PRACTICE & ENTWICKLUNG
    "And here's what's working. The moves that close cases, ranked by success rate — "
    "and the sticking points, the turns where conversations break. Then it grows: every "
    "new call updates the weights, mines fresh patterns, and extends the graph. Trained "
    "from real conversations, proven on what works, getting sharper with each one. That's "
    "VoltVoice."
)


def main() -> int:
    if not settings.ELEVENLABS_API_KEY:
        print("FEHLT: ELEVENLABS_API_KEY")
        return 2
    voice = settings.ELEVENLABS_VOICE_ID or "EXAVITQu4vr4xnSDxMaL"
    url = f"{settings.ELEVENLABS_BASE}/v1/text-to-speech/{voice}"
    body = {
        "text": NARRATION,
        "model_id": "eleven_multilingual_v2",
        "voice_settings": {"stability": 0.45, "similarity_boost": 0.8, "style": 0.0, "speed": 1.0},
    }
    hdr = {"xi-api-key": settings.ELEVENLABS_API_KEY, "Content-Type": "application/json",
           "Accept": "audio/mpeg"}
    with httpx.stream("POST", url, headers=hdr, json=body, timeout=120) as r:
        if r.status_code >= 400:
            print("TTS HTTP", r.status_code, r.read()[:300])
            return 1
        with open(OUT, "wb") as f:
            for chunk in r.iter_bytes():
                f.write(chunk)
    dur = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
         "default=noprint_wrappers=1:nokey=1", OUT],
        capture_output=True, text=True,
    ).stdout.strip()
    print(f"OK -> {OUT}  ({os.path.getsize(OUT)} bytes, {dur}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
