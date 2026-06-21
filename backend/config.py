"""VoltVoice — zentrale Konfiguration. Alle Secrets via Env (Platzhalter erlaubt)."""
import os

try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

_HERE = os.path.dirname(os.path.abspath(__file__))


class Settings:
    APP_NAME = os.getenv("APP_NAME", "VoltVoice")
    APP_TAGLINE = os.getenv("APP_TAGLINE", "KI-Sachbearbeiter fuer den Lieferantenwechsel")

    # Anthropic (Scoring + Mock-Gegenseite + Varianten). Leer = deterministischer Fallback.
    ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
    SCORING_MODEL = os.getenv("SCORING_MODEL", "claude-sonnet-4-6")
    SIM_MODEL = os.getenv("SIM_MODEL", "claude-sonnet-4-6")

    # ElevenLabs Conversational AI. Leer = Live-Call deaktiviert, Replay-Modus aktiv.
    ELEVENLABS_API_KEY = os.getenv("ELEVENLABS_API_KEY", "")
    ELEVENLABS_AGENT_ID = os.getenv("ELEVENLABS_AGENT_ID", "")
    ELEVENLABS_VOICE_ID = os.getenv("ELEVENLABS_VOICE_ID", "")
    ELEVENLABS_BASE = os.getenv("ELEVENLABS_BASE", "https://api.elevenlabs.io")

    # Auth fuer eingehende ElevenLabs-Tool-Webhooks
    VOICE_AGENT_SECRET = os.getenv("VOICE_AGENT_SECRET", "dev-secret")

    # Wo die oeffentliche Backend-URL erreichbar ist (fuer Tool-Webhook-URLs im Agent-Config)
    PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "http://127.0.0.1:8400")

    DATA_DIR = os.getenv("DATA_DIR", os.path.join(_HERE, "data"))

    # ── Muster-Mining (pipeline.pattern_mining) ──
    # Cosine-Greedy-Clustering-Schwelle. Hoeher = granularer (mehr, feinere Cluster).
    # 0.55 verschmolz auf der ~50-Item-Demo zu grob (4-5 Cluster); 0.60 liefert eine
    # sinnvoll feinere Menge (~13 Cluster, nach Einwand/Situation getrennt) mit
    # gleichmaessiger Groessenverteilung.
    PATTERN_CLUSTER_THRESHOLD = float(os.getenv("PATTERN_CLUSTER_THRESHOLD", "0.60"))
    # Embedding-Dimension fuer das deterministische Char-3gram-Hashing.
    PATTERN_EMBED_DIM = int(os.getenv("PATTERN_EMBED_DIM", "256"))

    # ── LLM-Weg: opencode/Mimo 2.5 Pro (Default) | anthropic | heuristic ──
    LLM_BACKEND = os.getenv("LLM_BACKEND", "opencode")
    OPENCODE_MODEL = os.getenv("OPENCODE_MODEL", "opencode-go/mimo-v2.5-pro")
    OPENCODE_BIN = os.getenv("OPENCODE_BIN", "opencode")
    OPENCODE_TIMEOUT = int(os.getenv("OPENCODE_TIMEOUT", "150"))
    # Isolierte Go-Accounts fuer parallele Mimo-Calls (round-robin). ':'-getrennt ueberschreibbar.
    _acc_env = os.getenv("OPENCODE_ACCOUNTS", "")
    OPENCODE_ACCOUNTS = [a for a in _acc_env.split(":") if a] or [
        f"/home/janni/opencode-accounts/sadiq-go-account{i}/bin/opencode-account{i}"
        for i in range(2, 9)
    ]

    @property
    def anthropic_enabled(self) -> bool:
        return bool(self.ANTHROPIC_API_KEY)

    @property
    def llm_enabled(self) -> bool:
        """True, wenn ein echter LLM-Weg aktiv ist (statt Heuristik)."""
        if self.LLM_BACKEND == "anthropic":
            return self.anthropic_enabled
        if self.LLM_BACKEND in ("opencode", "mimo"):
            return True
        return False

    @property
    def elevenlabs_enabled(self) -> bool:
        return bool(self.ELEVENLABS_API_KEY and self.ELEVENLABS_AGENT_ID)


settings = Settings()
