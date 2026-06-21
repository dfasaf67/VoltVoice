"""Provisioniert den ElevenLabs-Agenten aus build_agent_config() und schreibt agent_id in .env.

Lauf:  cd backend && .venv/bin/python provision_agent.py
Iterierbar ohne uvicorn-Neustart (importiert agent_config jedes Mal frisch).
"""
import os
import sys

import httpx

from config import settings
from routers.agent_config import build_agent_config

ENV_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")


def _write_env(key: str, value: str) -> None:
    lines = []
    if os.path.exists(ENV_PATH):
        lines = open(ENV_PATH, encoding="utf-8").read().splitlines()
    out, seen = [], False
    for ln in lines:
        if ln.startswith(key + "="):
            out.append(f"{key}={value}")
            seen = True
        else:
            out.append(ln)
    if not seen:
        out.append(f"{key}={value}")
    open(ENV_PATH, "w", encoding="utf-8").write("\n".join(out) + "\n")


def main() -> int:
    if not settings.ELEVENLABS_API_KEY:
        print("FEHLT: ELEVENLABS_API_KEY")
        return 2
    cfg = build_agent_config()
    base = settings.ELEVENLABS_BASE
    hdr = {"xi-api-key": settings.ELEVENLABS_API_KEY, "Content-Type": "application/json"}
    r = httpx.post(f"{base}/v1/convai/agents/create", headers=hdr, json=cfg, timeout=40)
    print("create HTTP", r.status_code)
    if r.status_code >= 400:
        print(r.text[:800])
        return 1
    aid = r.json().get("agent_id")
    print("AGENT_ID:", aid)
    if aid:
        _write_env("ELEVENLABS_AGENT_ID", aid)
        print("-> in .env geschrieben")
    return 0


if __name__ == "__main__":
    sys.exit(main())
