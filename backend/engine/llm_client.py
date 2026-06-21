"""VoltVoice — einheitlicher LLM-Zugang (Mimo 2.5 Pro via opencode, sonst Anthropic).

Der explizit gewuenschte LLM-Weg laeuft ueber **opencode / Mimo 2.5 Pro**
(`opencode-go/mimo-v2.5-pro`). Aufrufe werden round-robin ueber die isolierten
Go-Accounts (sadiq-go-account2..8) verteilt — pro Account beliebig viele
gleichzeitige Calls, daher gut parallelisierbar.

API:
    complete(system, user, *, expect_json=False, timeout=None) -> str | None
    complete_json(system, user, *, timeout=None) -> dict | None

Faellt NIE hart aus: bei jedem Fehler (Timeout, Nicht-Null-Exit, leeres Ergebnis)
wird None zurueckgegeben — die aufrufenden Module nutzen dann ihre Heuristik.
"""
from __future__ import annotations

import itertools
import json
import os
import re
import subprocess
import threading
from typing import Optional

try:  # pragma: no cover
    from config import settings  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.config import settings  # type: ignore
    except Exception:  # pragma: no cover
        settings = None  # type: ignore

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
_counter = itertools.count()
_lock = threading.Lock()

# ── Anthropic-Client als Modul-Level-Singleton (#6) ──────────────────────────
# Frueher wurde pro Call ein neuer anthropic.Anthropic() instanziiert -> jedes
# Mal ein frischer httpx-Pool/TLS-Handshake (~hunderte ms Overhead pro Render).
# Stattdessen EIN threadsafe wiederverwendeter Client (Connection-Reuse). Der
# anthropic-Client ist selbst threadsafe; wir schuetzen nur die Lazy-Init.
_anthropic_client = None  # type: ignore[var-annotated]
_anthropic_lock = threading.Lock()


def _get_anthropic_client():
    """Liefert den geteilten anthropic.Anthropic-Client (lazy, threadsafe) oder
    None, wenn anthropic nicht importierbar ist / kein Key gesetzt ist. Reused den
    underlying httpx-Pool ueber alle Render-Calls hinweg (Connection-Reuse)."""
    global _anthropic_client
    if settings is None or not getattr(settings, "anthropic_enabled", False):
        return None
    if _anthropic_client is not None:
        return _anthropic_client
    with _anthropic_lock:
        if _anthropic_client is None:
            try:
                import anthropic  # type: ignore
                _anthropic_client = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY)
            except Exception:
                return None
    return _anthropic_client


def prewarm() -> bool:
    """Defensiver Startup-Hook (app.py lifespan): instanziiert den Anthropic-Client
    EINMAL vorab, damit der erste echte Render nicht den Init-/TLS-Overhead traegt.
    Ohne Key/ohne anthropic -> No-op, kein Crash. True, wenn ein Client bereit ist."""
    try:
        return _get_anthropic_client() is not None
    except Exception:
        return False


def _next_account() -> Optional[str]:
    """Round-robin ueber die konfigurierten Go-Account-Wrapper (oder None=main)."""
    accts = list(getattr(settings, "OPENCODE_ACCOUNTS", []) or [])
    accts = [a for a in accts if os.path.exists(a)]
    if not accts:
        return None
    with _lock:
        i = next(_counter)
    return accts[i % len(accts)]


def _clean(out: str) -> str:
    """Entfernt ANSI-Codes + opencode-Header (`> build · model`) -> reiner Antworttext."""
    out = _ANSI.sub("", out or "")
    lines = []
    for ln in out.splitlines():
        s = ln.strip()
        if not s:
            continue
        if s.startswith(">") or s.startswith("@ ") or s.startswith("•"):
            continue
        if s.startswith("[") and s.endswith("m"):  # uebrige Steuerzeilen
            continue
        lines.append(ln)
    return "\n".join(lines).strip()


def _extract_json(text: str) -> Optional[dict]:
    if not text:
        return None
    s = text.strip()
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\n?", "", s)
        s = re.sub(r"\n?```$", "", s).strip()
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, dict) else None
    except Exception:
        pass
    start = s.find("{")
    if start < 0:
        return None
    depth = 0
    for i in range(start, len(s)):
        if s[i] == "{":
            depth += 1
        elif s[i] == "}":
            depth -= 1
            if depth == 0:
                try:
                    obj = json.loads(s[start:i + 1])
                    return obj if isinstance(obj, dict) else None
                except Exception:
                    return None
    return None


def _opencode_complete(system: str, user: str, timeout: int) -> Optional[str]:
    binpath = _next_account() or getattr(settings, "OPENCODE_BIN", "opencode")
    model = getattr(settings, "OPENCODE_MODEL", "opencode-go/mimo-v2.5-pro")
    prompt = (system.strip() + "\n\n" + user.strip()) if system else user.strip()
    try:
        r = subprocess.run(
            [binpath, "run", "-m", model, prompt],
            capture_output=True, text=True, timeout=timeout,
            env={**os.environ},
        )
    except Exception:
        return None
    if r.returncode != 0:
        return None
    return _clean(r.stdout) or None


def _anthropic_complete(system: str, user: str, timeout: int,
                        model: Optional[str] = None) -> Optional[str]:
    if settings is None or not getattr(settings, "anthropic_enabled", False):
        return None
    client = _get_anthropic_client()
    if client is None:
        return None
    try:
        resp = client.messages.create(
            model=model or getattr(settings, "SCORING_MODEL", "claude-sonnet-4-6"),
            max_tokens=1200, system=system,
            messages=[{"role": "user", "content": user}],
        )
        return "".join(getattr(b, "text", "") for b in resp.content).strip() or None
    except Exception:
        return None


def available() -> bool:
    return bool(settings is not None and getattr(settings, "llm_enabled", False))


def complete(system: str, user: str, *, expect_json: bool = False,
             timeout: Optional[int] = None,
             backend: Optional[str] = None, model: Optional[str] = None) -> Optional[str]:
    """Eine LLM-Vervollstaendigung. None bei deaktiviertem LLM-Weg oder Fehler.

    backend/model erlauben einen Per-Call-Override: der Echtzeit-Render fordert
    z.B. backend='anthropic', model='claude-haiku-4-5' an (schnell, ~1-2s), waehrend
    der globale Mimo-2.5-Weg (LLM_BACKEND) fuer Offline unveraendert bleibt.
    """
    if settings is None or not getattr(settings, "llm_enabled", False):
        # Anthropic-Override darf auch laufen, wenn der globale (Mimo-)Weg aus ist,
        # solange ein Anthropic-Key vorhanden ist.
        if backend == "anthropic" and getattr(settings, "anthropic_enabled", False):
            pass
        else:
            return None
    backend = backend or getattr(settings, "LLM_BACKEND", "opencode")
    to = int(timeout or getattr(settings, "OPENCODE_TIMEOUT", 150))
    text = None
    if backend in ("opencode", "mimo"):
        text = _opencode_complete(system, user, to)
        if text is None:  # weicher Fallback auf Anthropic, falls vorhanden
            text = _anthropic_complete(system, user, to, model)
    elif backend == "anthropic":
        text = _anthropic_complete(system, user, to, model)
    if text and expect_json:
        obj = _extract_json(text)
        return json.dumps(obj) if obj is not None else text
    return text


def complete_json(system: str, user: str, *, timeout: Optional[int] = None) -> Optional[dict]:
    """Wie complete(), aber parst die Antwort robust zu einem dict (oder None)."""
    raw = complete(system, user, expect_json=True, timeout=timeout)
    if not raw:
        return None
    if isinstance(raw, dict):
        return raw
    return _extract_json(raw)
