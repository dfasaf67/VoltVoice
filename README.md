# VoltVoice ⚡

**KI-Voice-Agent für Energielieferanten** — telefonischer Fallback beim Lieferantenwechsel
(Strom/Gas), wenn der elektronische Weg (MaLuIdent / GPKE) scheitert: Kunden-Identifikation,
Kündigungsbestätigung, Netzanmeldung. Mit Triangulation, rechtlicher Verstärkung,
selbstlernender Gesprächsstrategie (Strategie-Graph) und Live-Propagations-Visualisierung.

Pitch-fähige Vollversion. Läuft **ohne Keys** im Simulations-/Replay-Modus und wird **mit Keys live**.

## 🎥 Demo

▶ **[End-to-End-Walkthrough](docs/video/voltvoice_e2e.mp4)** · [Pitch](docs/video/voltvoice_pitch.mp4) · [Walkthrough](docs/video/voltvoice_walkthrough.mp4)

Die Videos liegen im Repo unter `docs/video/`. Für einen **Inline-Player** das mp4 nach dem Push
im GitHub-Web-Editor des README per Drag&Drop einfügen — GitHub hostet es dann auf seiner CDN
und rendert einen abspielbaren Player.

## Architektur

Drei Schichten — siehe `ARCHITECTURE.md`:
- **Fakten:** Triangulation (deterministisch) · Rechts-Entscheidungsgraph · Call-Scoring (KI-gestützt)
- **Policy:** Strategie-Graph (Beta-gewichtete Pattern-Propagation, offline gelernt)
- **Voice:** ElevenLabs Conversational AI (Tool-Webhooks ins Backend)

## Start

```bash
# Backend
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # Keys optional — leer = Demo-Modus
python -m pipeline.synth_data # erzeugt synthetischen Datensatz in data/
uvicorn app:app --reload --port 8400

# Frontend
cd frontend
npm install
npm run dev                   # http://localhost:5310
```

## Was später eingesetzt wird

| Was | Wohin | Wirkung |
|---|---|---|
| `ELEVENLABS_API_KEY` + `ELEVENLABS_AGENT_ID` | `backend/.env` | Live-Voice-Call statt Replay |
| `ANTHROPIC_API_KEY` | `backend/.env` | echtes LLM-Scoring & Mock-Gegenseite statt Heuristik |
| Echtes legales Transkript | ersetzt `backend/pipeline/seed_transcript.py` | 30 Varianten an echtem Gespräch verankert |

## Demo-Fluss (Pitch)

1. **Fälle** — Workflow-Liste, Eintrag öffnen, Felder editieren, droppen, Autonomie-Stufe setzen.
2. **Live-Call** — Anruf starten (oder simulierten Replay), Live-Transkript + Live-Scoring, daneben leuchtet der Strategie-Graph mit.
3. **Strategie-Graph** — Replay Schritt für Schritt: aktiver Knoten leuchtet, Pfad propagiert, Kantengewichte = gelernte Erfolgsquote.
4. **Quellen & Recht** — BDEW/MaLuIdent-Daten, Rechtsgraph (R01–R17 mit Normen), Triangulations-Demo.

> Rechtsaussagen sind Demo-Niveau, kein Rechtsrat. KI-Offenlegung gemäß AI Act Art. 50 ist in
> der Agenten-Eröffnung eingebaut. Aufzeichnung nur mit Einwilligung; primärer Nachweis = Nachfass-Mail.
