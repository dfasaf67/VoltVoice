"""VoltVoice — Modul: ElevenLabs Custom-LLM-Bruecke (Prefix /api/voice/llm).

ZWECK (Entscheidung "Voll B"): ElevenLabs Conversational AI ruft pro Turn einen
EIGENEN, OpenAI-/v1/chat/completions-kompatiblen Endpunkt auf ("Custom LLM" /
"Bring your own LLM") statt des gehosteten Modells. Dieser Router IST dieser
Endpunkt: er bildet den eingehenden Gespraechsverlauf (OpenAI `messages`) auf den
graph-getriebenen Kern ab und gibt den Agent-Turn als OpenAI-Chat-Completion
zurueck. So bestimmt der BACKEND-GRAPH jeden Live-Turn; ElevenLabs liefert nur
STT/TTS/Turn-Taking/Barge-in und spricht das Ergebnis.

Vertrag (ElevenLabs Custom LLM, recherchiert — Quellen siehe docs/ELEVENLABS_CUSTOM_LLM.md):
  - Request: OpenAI Chat-Completions-Body
      {messages:[{role,content}], model, temperature, max_tokens, stream,
       user_id?, tools?, elevenlabs_extra_body?}
  - Response bei stream=true: SSE, Content-Type text/event-stream, je Chunk
      `data: {OpenAI-ChatCompletionChunk}\n\n`, abgeschlossen mit `data: [DONE]\n\n`.
  - Response bei stream=false: ein OpenAI ChatCompletion-Objekt (JSON).
  - case_id / Falldaten kommen ueber `elevenlabs_extra_body` (von ElevenLabs aus den
    dynamic_variables befuellt) ODER aus der Message-Historie/dem System-Prompt.

Kern-Mapping:
  - letzte `user`-Message  -> counterpart_utterance (die letzte Aeusserung der Gegenseite)
  - alle vorherigen msgs   -> history [{role: 'agent'|'counterpart', text}]
      (assistant -> agent/VoltVoice, user -> counterpart/Gegenseite; system wird
       als Falldaten-/case_id-Quelle gescannt, nicht als Turn gezaehlt)
  - engine.grounding.ground_case(case_id) (gecached) + engine.conversation_engine.next_turn(...)
  - Rueckgabe = result['agent_text'] (Haiku-gerendert, echte Umlaute).

Robust & keyless-tolerant: faellt der Kern aus, kommt ein hoeflicher Stub-Satz
(nie ein 500, nie ein Crash) — ElevenLabs spricht ihn, die Session bricht nicht ab.
KEIN Secret im Body/Log. Beruehrt den signed-url/provision/simulate-Pfad NICHT.
"""
from __future__ import annotations

import json
import re
import time
import uuid
from typing import Any, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

router = APIRouter(prefix="/api/voice/llm", tags=["voice-llm"])


# ── Kern import-pfad-tolerant (wie im uebrigen Backend) ───────────────────────


def _imp(*candidates: str):
    import importlib
    for name in candidates:
        try:
            return importlib.import_module(name)
        except Exception:
            continue
    return None


grounding = _imp("engine.grounding", "backend.engine.grounding")
conversation_engine = _imp("engine.conversation_engine", "backend.engine.conversation_engine")
_elevenlabs = _imp("routers.elevenlabs", "backend.routers.elevenlabs")


def _s(v: Any) -> str:
    if v is None:
        return ""
    return str(v).strip()


def _normalize_umlauts(text: str) -> str:
    """ASCII-Transliterationen -> echte Umlaute ueber den gehaerteten Normalizer
    aus routers.elevenlabs. Faellt der Import aus, bleibt der Text unveraendert."""
    fn = getattr(_elevenlabs, "normalize_umlauts", None) if _elevenlabs else None
    if not callable(fn):
        return text
    try:
        return fn(text)
    except Exception:
        return text


# ── Grounding-Cache (pro case_id stabil, etwas teuer) ─────────────────────────

_GROUNDING_CACHE: dict[str, dict] = {}


def _grounding_for(case_id: Optional[str]) -> dict:
    if grounding is None or not hasattr(grounding, "ground_case"):
        return {}
    key = _s(case_id)
    if key in _GROUNDING_CACHE:
        return _GROUNDING_CACHE[key]
    try:
        g = grounding.ground_case(case_id) or {}
    except Exception:
        g = {}
    if isinstance(g, dict):
        _GROUNDING_CACHE[key] = g
    return g if isinstance(g, dict) else {}


# ── case_id aus dem eingehenden Request ableiten ──────────────────────────────

# In System-Prompts/Falldaten taucht die case_id z.B. als "case_id: C-123" oder als
# dynamic-variable-Platzhalter auf. Wir suchen tolerant nach beidem.
_CASE_ID_RE = re.compile(r"case[_\s-]?id\s*[:=]\s*\"?([A-Za-z0-9_\-]+)", re.IGNORECASE)


def _resolve_case_id(body: dict, messages: list[dict]) -> str:
    """Ermittelt die case_id robust aus mehreren Quellen (in dieser Reihenfolge):

      1. elevenlabs_extra_body.case_id  (von ElevenLabs aus dynamic_variables befuellt)
      2. elevenlabs_extra_body.dynamic_variables.case_id
      3. body.metadata.case_id / body.user / body.user_id  (falls dort hinterlegt)
      4. Regex-Scan der system-Messages (case_id: ... im Prompt)

    Leerer String, wenn nichts gefunden — der Kern hat dann einen Default-/Stub-Pfad.
    """
    extra = body.get("elevenlabs_extra_body")
    if isinstance(extra, dict):
        cid = _s(extra.get("case_id"))
        if cid:
            return cid
        dv = extra.get("dynamic_variables")
        if isinstance(dv, dict) and _s(dv.get("case_id")):
            return _s(dv.get("case_id"))

    meta = body.get("metadata")
    if isinstance(meta, dict) and _s(meta.get("case_id")):
        return _s(meta.get("case_id"))

    # Manche Setups stellen die case_id in `user`/`user_id` durch.
    for k in ("case_id", "user", "user_id"):
        v = body.get(k)
        if isinstance(v, str) and v.strip():
            # `user` koennte ein opaker Wert sein; nur uebernehmen, wenn es nach einer
            # case_id aussieht (kein Freitext mit Leerzeichen).
            if k == "case_id" or (" " not in v.strip()):
                if k == "case_id":
                    return v.strip()

    for m in messages:
        if (m.get("role") or "").lower() != "system":
            continue
        hit = _CASE_ID_RE.search(_msg_text(m))
        if hit:
            return hit.group(1)
    return ""


# ── messages -> (history, counterpart_utterance) ──────────────────────────────


def _msg_text(m: dict) -> str:
    """OpenAI-Message-Content kann String ODER eine Liste von Parts sein
    ([{type:'text', text:'...'}]). Beides auf reinen Text reduzieren."""
    c = m.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        parts: list[str] = []
        for p in c:
            if isinstance(p, dict):
                t = p.get("text") or p.get("content")
                if t:
                    parts.append(str(t))
            elif isinstance(p, str):
                parts.append(p)
        return " ".join(parts)
    return ""


def _map_messages(messages: list[dict]) -> tuple[list[dict], str]:
    """Bildet die OpenAI-`messages` auf den Kern-Vertrag ab.

    - role 'assistant' -> history-Turn role 'agent'   (VoltVoice hat gesprochen)
    - role 'user'      -> history-Turn role 'counterpart' (die Gegenseite)
    - role 'system'/'tool'/'developer' -> KEIN Gespraechs-Turn (Prompt/Tool-Ebene)

    Die LETZTE user-Message ist die aktuelle Aeusserung der Gegenseite
    (counterpart_utterance), auf die der Agent jetzt reagieren soll; sie ist NICHT
    Teil der uebergebenen history (der Kern nimmt sie separat entgegen).
    """
    history: list[dict] = []
    counterpart_utterance = ""

    # Index der letzten user-Message finden (sie ist die aktuelle Eingabe).
    last_user_idx = -1
    for i, m in enumerate(messages):
        if (m.get("role") or "").lower() == "user":
            last_user_idx = i

    for i, m in enumerate(messages):
        role = (m.get("role") or "").lower()
        text = _normalize_umlauts(_s(_msg_text(m)))
        if not text:
            continue
        if role == "assistant":
            history.append({"role": "agent", "text": text})
        elif role == "user":
            if i == last_user_idx:
                counterpart_utterance = text  # aktuelle Eingabe, separat
            else:
                history.append({"role": "counterpart", "text": text})
        # system/tool/developer: bewusst ignoriert (kein Turn)
    return history, counterpart_utterance


# ── Kern aufrufen ─────────────────────────────────────────────────────────────

_STUB_REPLY = (
    "Einen Moment bitte — ich fasse kurz zusammen, worum es geht, und nenne Ihnen "
    "dann die Eckdaten zum Vorgang."
)


def _agent_turn(case_id: str, messages: list[dict]) -> str:
    """Ruft den graph-getriebenen Kern fuer EINEN Agent-Turn auf und liefert den
    fertigen Sprechtext (Haiku-gerendert, echte Umlaute). Nie ein Crash: bei jedem
    Fehler ein hoeflicher Stub-Satz, damit ElevenLabs immer etwas zu sprechen hat."""
    if conversation_engine is None or not hasattr(conversation_engine, "next_turn"):
        return _STUB_REPLY
    history, counterpart_utterance = _map_messages(messages)
    g = _grounding_for(case_id)
    try:
        result = conversation_engine.next_turn(history, counterpart_utterance, g) or {}
    except Exception:
        return _STUB_REPLY
    text = _normalize_umlauts(_s(result.get("agent_text")))
    return text or _STUB_REPLY


# ── OpenAI-kompatible Antwort-Formate ─────────────────────────────────────────


def _completion_id() -> str:
    return f"chatcmpl-{uuid.uuid4().hex[:24]}"


def _full_completion(model: str, content: str) -> dict:
    """Ein vollstaendiges (nicht-gestreamtes) OpenAI ChatCompletion-Objekt."""
    return {
        "id": _completion_id(),
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model or "voltvoice-core",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
    }


def _sse_stream(model: str, content: str):
    """Generator fuer SSE im OpenAI-ChatCompletionChunk-Format.

    ElevenLabs erwartet bei stream=true `data: {chunk}\\n\\n`, abgeschlossen mit
    `data: [DONE]\\n\\n`. Wir senden den Text als wenige Wort-Chunks (geringe
    Latenz, kein Token-Streaming noetig, da der Kern den ganzen Turn auf einmal
    liefert)."""
    cid = _completion_id()
    created = int(time.time())
    mdl = model or "voltvoice-core"

    def _chunk(delta: dict, finish: Optional[str] = None) -> str:
        payload = {
            "id": cid,
            "object": "chat.completion.chunk",
            "created": created,
            "model": mdl,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
        return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"

    # 1) Rollen-Chunk (OpenAI-Konvention: erst die role).
    yield _chunk({"role": "assistant"})
    # 2) Inhalt in handlichen Stuecken (an Wortgrenzen), damit TTS frueh anfangen kann.
    for piece in _split_for_stream(content):
        yield _chunk({"content": piece})
    # 3) Abschluss-Chunk + DONE-Sentinel.
    yield _chunk({}, finish="stop")
    yield "data: [DONE]\n\n"


def _split_for_stream(text: str, max_len: int = 48) -> list[str]:
    """Teilt den Text an Wortgrenzen in <=max_len-Stuecke (inkl. trailing space),
    damit der SSE-Strom mehrere Delta-Chunks hat. Behaelt Leerzeichen bei, sodass
    die Konkatenation exakt den Originaltext ergibt."""
    text = text or ""
    if not text:
        return [""]
    words = text.split(" ")
    chunks: list[str] = []
    cur = ""
    for i, w in enumerate(words):
        piece = w if i == len(words) - 1 else w + " "
        if cur and len(cur) + len(piece) > max_len:
            chunks.append(cur)
            cur = piece
        else:
            cur += piece
    if cur:
        chunks.append(cur)
    return chunks or [text]


# ── Endpunkt: OpenAI-kompatible Chat-Completions ──────────────────────────────


async def _handle(request: Request) -> Any:
    """Gemeinsamer Handler fuer /api/voice/llm und /api/voice/llm/chat/completions.

    Liest den OpenAI-Body, ermittelt die case_id, treibt EINEN Agent-Turn ueber den
    Kern und antwortet als SSE (stream=true, Default) oder als JSON-Completion."""
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        body = {}

    messages = body.get("messages")
    if not isinstance(messages, list):
        messages = []
    messages = [m for m in messages if isinstance(m, dict)]

    model = _s(body.get("model")) or "voltvoice-core"
    # ElevenLabs streamt per Default; nur explizites stream=false schaltet JSON.
    stream = body.get("stream")
    stream = True if stream is None else bool(stream)

    case_id = _resolve_case_id(body, messages)
    content = _agent_turn(case_id, messages)

    if stream:
        return StreamingResponse(
            _sse_stream(model, content),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",  # nginx: kein Buffering, sofort flushen
            },
        )
    return JSONResponse(_full_completion(model, content))


# ElevenLabs haengt je nach Konfiguration `/chat/completions` an die Server-URL an
# ODER ruft die Server-URL direkt auf. Beide Pfade bedienen denselben Handler, damit
# die Custom-LLM-URL sowohl als `.../api/voice/llm` als auch als
# `.../api/voice/llm/chat/completions` (bzw. `/v1/chat/completions`) konfiguriert
# werden kann.
@router.post("")
@router.post("/")
@router.post("/chat/completions")
@router.post("/v1/chat/completions")
async def chat_completions(request: Request) -> Any:
    return await _handle(request)


# ── Selbst-Diagnose (kein Secret, rein lokal) ─────────────────────────────────


@router.get("/health")
def voice_llm_health() -> dict[str, Any]:
    """Zeigt, ob der Kern (grounding + conversation_engine) erreichbar ist —
    fuer einen schnellen Smoke-Test der Custom-LLM-Bruecke ohne ElevenLabs."""
    return {
        "ok": True,
        "endpoint": "/api/voice/llm (+ /chat/completions, /v1/chat/completions)",
        "contract": "openai_chat_completions",
        "stream_default": True,
        "grounding_available": bool(grounding and hasattr(grounding, "ground_case")),
        "engine_available": bool(conversation_engine and hasattr(conversation_engine, "next_turn")),
    }
