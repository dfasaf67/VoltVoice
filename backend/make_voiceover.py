"""Erzeugt das Pitch-Video-Voiceover via ElevenLabs (Voice Sarah). -> docs/video/narration.mp3"""
import os
import subprocess
import sys

import httpx

from config import settings

OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "video")
os.makedirs(OUT_DIR, exist_ok=True)
OUT = os.path.join(OUT_DIR, "narration.mp3")

# NARRATION fuehrt die Methoden-Reihenfolge: 1) Basistraining aus 30 Gespraechen ->
# 2) trainierte Strategie -> 3) der Agent ruft an und waehlt live den naechsten Zug ->
# 4) lernt aus jedem Anruf weiter. Danach Substanz + Close. EN, ~150 wpm, ~110-118 s.
NARRATION = (
    "Every energy switch eventually ends on the phone. When the automated channel fails "
    "— a registration bounces, an error on the screen — a human has to call and clear it "
    "by hand. "
    "VoltVoice solves it in four steps. "
    "First, it learns from thirty recorded clearing calls — real conversations with grid "
    "operators. That becomes its base strategy: every move in the graph weighted by how often "
    "it actually closed a case. "
    "Second, that gives a trained strategy graph — the proven moves, the disclosure, the "
    "consent, the digit-by-digit read-back, each one ranked by its real success rate, ready "
    "before a single live call. "
    "Third, the agent calls. And on that trained graph, it picks the best next move live: "
    "it discloses it's an artificial intelligence, as required by the E.U. A.I. Act, it gets "
    "consent, then reads every number back digit by digit, the part most voice agents get "
    "wrong. Watch the graph on the right: it lights up and grows with every turn. "
    "Fourth, it learns from every call — it updates the weights, mines new patterns, and grows "
    "the graph. The more it talks, the better it gets. "
    "Underneath sits real regulatory substance: grid-partner and identity data, a legal "
    "decision graph, and deterministic customer triangulation. And it closes the loop: it "
    "writes a plain back-office note and triggers the next action, correcting the market "
    "location, or handing off to the email agent. "
    "Trained, calling, learning — from a failed switch to a cleared case, autonomously and "
    "transparently. VoltVoice."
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
    # Dauer messen
    dur = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
         "default=noprint_wrappers=1:nokey=1", OUT],
        capture_output=True, text=True,
    ).stdout.strip()
    print(f"OK -> {OUT}  ({os.path.getsize(OUT)} bytes, {dur}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
