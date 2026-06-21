"""VoltVoice — FastAPI-Einstieg. Konvergenz-Datei: NICHT von Bau-Agenten aendern.

Lauf:  cd backend && uvicorn app:app --reload --port 8400
Jeder Router exportiert das Symbol `router` (APIRouter).
"""
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from config import settings

app = FastAPI(title=settings.APP_NAME, version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health():
    return {
        "ok": True,
        "app": settings.APP_NAME,
        "tagline": settings.APP_TAGLINE,
        "anthropic": settings.anthropic_enabled,
        "elevenlabs": settings.elevenlabs_enabled,
    }


# Router werden hier registriert. Existieren die Module noch nicht (Bau laeuft),
# werden sie defensiv uebersprungen, damit Teil-Stände lauffaehig bleiben.
def _include_all():
    import importlib
    specs = [
        ("routers.cases", "router"),
        ("routers.voice_tools", "router"),
        ("routers.elevenlabs", "router"),
        ("routers.voice_llm", "router"),
        ("routers.pipeline", "router"),
        ("routers.graph", "router"),
        ("routers.patterns", "router"),
        ("routers.dialogue", "router"),
    ]
    for mod_name, sym in specs:
        try:
            mod = importlib.import_module(mod_name)
            app.include_router(getattr(mod, sym))
        except Exception as exc:  # noqa: BLE001
            print(f"[app] Router {mod_name} nicht geladen: {exc}")


_include_all()


@app.on_event("startup")
async def _prewarm_llm() -> None:
    """Defensiver Startup-Hook (#6): waermt den geteilten Anthropic-Client EINMAL
    vor (Modul-Level-Singleton in engine.llm_client), damit der erste echte
    Render-Turn nicht den Init-/TLS-Overhead traegt. Ohne Key / ohne anthropic
    -> No-op. Crasht NIE — jeder Fehler wird geschluckt, der Server startet immer."""
    try:
        import importlib
        llm = importlib.import_module("engine.llm_client")
        warmed = False
        fn = getattr(llm, "prewarm", None)
        if callable(fn):
            warmed = bool(fn())
        # EIN Dummy-Render (winzig), nur wenn ein Client bereit ist — fuellt den
        # httpx-Connection-Pool. Ohne Key bleibt es beim reinen Client-Prewarm.
        if warmed:
            try:
                llm.complete(
                    "Du bist ein Pruef-Echo.", "Antworte mit OK.",
                    backend="anthropic",
                    model=getattr(settings, "RENDER_MODEL", "claude-haiku-4-5"),
                    timeout=int(getattr(settings, "RENDER_TIMEOUT", 25)),
                )
            except Exception:
                pass
        print(f"[app] LLM-Prewarm: anthropic_client_ready={warmed}")
    except Exception as exc:  # noqa: BLE001
        print(f"[app] LLM-Prewarm uebersprungen: {exc}")
