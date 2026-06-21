"""Erzeugt pro Sektion eine MP3 via ElevenLabs (Voice Sarah) -> docs/video/full_narration/<id>.mp3"""
import os
import subprocess
import sys
import json

import httpx

from config import settings

OUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "video", "full_narration")
os.makedirs(OUT_DIR, exist_ok=True)

SECTIONS = [
    {
        "id": "S1",
        "text": "Every supplier switch eventually ends on the phone — and VoltVoice makes that call. It studies real clearing conversations, trains a strategy from them, calls live on that strategy, and gets sharper with every one. Three places — the live call, the trained strategy, the legal substance underneath. Let's walk it.",
    },
    {
        "id": "S2",
        "text": "This is a live case. On behalf of the supplier, Nomos, the agent calls the grid operator to clear a bounced switch. First, it's transparent — it discloses it's an A.I., and asks consent to log the call, so the record protects both sides. Then it works the case: it states the market location digit by digit and reads every number back, so nothing is misheard. Watch the three move together — the transcript, the strategy graph, and the voice, in lockstep. Every turn, the graph lights the move it chose — and why.",
    },
    {
        "id": "S3",
        "text": "Where does that strategy come from? It starts with the base dataset — thirty real clearing calls, the ground truth, with grid operators. The system reads every one and the patterns surface — the objections, the situations, the moves that answer them — each one clustered by how often it appears, and how often it clears the case. Those patterns become one trained strategy graph. Every proven move is a node — the disclosure, the consent, the digit read-back, the escalation — and every edge is weighted by its real success rate. This is the full map the agent reasons over: for any situation, it already knows the best next move — before a single live call.",
    },
    {
        "id": "S4",
        "text": "And every move stands on real ground. Underneath sits the regulatory substance — the market partners by their BDEW codes, a legal graph of the rules that apply, from the Energy Act to the Civil Code, and deterministic customer triangulation. So when the agent claims a power of attorney or names a market location, it isn't improvising — it's citing the source behind the step.",
    },
    {
        "id": "S5",
        "text": "Trained from real conversations, proven on what actually works, live on the call — and every new call updates the weights and grows the graph. From a failed switch to a cleared case — autonomously, and transparently. That's VoltVoice.",
    },
]

VOICE_ID = "EXAVITQu4vr4xnSDxMaL"
MODEL_ID = "eleven_multilingual_v2"
VOICE_SETTINGS = {"stability": 0.45, "similarity_boost": 0.8, "style": 0.0, "speed": 1.0}


def get_duration(path: str) -> float:
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
         "default=noprint_wrappers=1:nokey=1", path],
        capture_output=True, text=True,
    )
    return float(result.stdout.strip())


def main() -> int:
    if not settings.ELEVENLABS_API_KEY:
        print("FEHLT: ELEVENLABS_API_KEY")
        return 2

    results = []
    for section in SECTIONS:
        sid = section["id"]
        out_path = os.path.join(OUT_DIR, f"{sid}.mp3")
        url = f"{settings.ELEVENLABS_BASE}/v1/text-to-speech/{VOICE_ID}"
        body = {
            "text": section["text"],
            "model_id": MODEL_ID,
            "voice_settings": VOICE_SETTINGS,
        }
        hdr = {
            "xi-api-key": settings.ELEVENLABS_API_KEY,
            "Content-Type": "application/json",
            "Accept": "audio/mpeg",
        }
        print(f"Generating {sid}...", end=" ", flush=True)
        with httpx.stream("POST", url, headers=hdr, json=body, timeout=120) as r:
            if r.status_code >= 400:
                print(f"TTS HTTP {r.status_code}", r.read()[:300])
                return 1
            with open(out_path, "wb") as f:
                for chunk in r.iter_bytes():
                    f.write(chunk)
        duration = get_duration(out_path)
        size = os.path.getsize(out_path)
        print(f"OK -> {out_path} ({size} bytes, {duration:.2f}s)")
        results.append({"id": sid, "mp3_pfad": os.path.abspath(out_path), "dauer_sek": round(duration, 2)})

    print("\nResults JSON:")
    print(json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
