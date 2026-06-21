"""VoltVoice — Modul M: Pipeline-Router.

Steuert die Transkript-Pipeline ueber HTTP und liefert die Propagations-Events
fuer die Live-Demo (Strategie-Graph-Visualisierung).

Endpoints (Prefix ``/api/pipeline``):
  * ``POST /run``                 — alle Transkripte durch die Pipeline jagen, Summary.
  * ``GET  /results``             — aggregierte Outcomes/Scores aus dem Store.
  * ``POST /replay/{tid}``        — ein Transkript Turn-fuer-Turn nachspielen:
                                     ``{turns, propagation_events, score, outcome}``.
  * ``GET  /stream/{tid}``        — Server-Sent-Events: pro Propagations-Schritt ein
                                     ``data:``-Frame, am Ende ``event: done``.

Bau-Vertrag (ARCHITECTURE):
  * Diese Datei ist die EINZIGE, die Modul M schreibt.
  * ``models.py`` / ``config.py`` / ``app.py`` werden NICHT veraendert.
  * Ohne API-Keys voll funktionsfaehig: die Pipeline (Modul G) degradiert intern
    deterministisch; faellt sie ganz aus, baut dieser Router die Propagations-
    Events heuristisch direkt aus Transkript + Strategie-Graph (Modul C).

Defensive Imports: Module G (``pipeline.transcript_pipeline``) und das Paket
``sse-starlette`` koennen zur Build-Zeit noch fehlen. Beides wird lazy / per
try-except eingebunden, sodass dieser Router stets importierbar bleibt und der
App-Start nie crasht (Teil-Stand-Robustheit).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import threading
from typing import Any, Optional

from fastapi import APIRouter, HTTPException

# ── Store (Modul L) — import-pfad-tolerant wie im uebrigen Backend ──────────────
try:  # pragma: no cover - import-pfad-abhaengig
    from engine import store  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.engine import store  # type: ignore
    except Exception:  # pragma: no cover
        store = None  # type: ignore

# ── Strategie-Graph-Engine (Modul C) — fuer den heuristischen Replay-Fallback ──
try:  # pragma: no cover
    from engine import strategy_graph as sg  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.engine import strategy_graph as sg  # type: ignore
    except Exception:  # pragma: no cover
        sg = None  # type: ignore

# ── Scoring-Engine (Modul D) — fuer den Live-Schritt (Teil-Dialog -> Signal) ──
try:  # pragma: no cover
    from engine import scoring  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.engine import scoring  # type: ignore
    except Exception:  # pragma: no cover
        scoring = None  # type: ignore


router = APIRouter(prefix="/api/pipeline", tags=["pipeline"])


# ──────────────────────────── Lazy-Loader Modul G ────────────────────────────

def _load_pipeline():
    """Importiert ``pipeline.transcript_pipeline`` (Modul G) lazy.

    Wird zur Laufzeit aufgerufen (nicht beim Modul-Import), damit ein noch nicht
    gebautes Modul G den Router nicht am Laden hindert. Gibt das Modul oder
    ``None`` zurueck.
    """
    try:
        from pipeline import transcript_pipeline as tp  # type: ignore
        return tp
    except Exception:
        try:
            from backend.pipeline import transcript_pipeline as tp  # type: ignore
            return tp
        except Exception:
            return None


def _call_first(mod, names: list[str], *args, **kwargs):
    """Ruft die erste vorhandene Funktion aus ``names`` auf ``mod`` auf.

    Toleriert leicht abweichende Funktionsnamen in Modul G und gibt
    ``(found, result)`` zurueck. ``found=False`` wenn keine passt.
    """
    if mod is None:
        return False, None
    for nm in names:
        fn = getattr(mod, nm, None)
        if callable(fn):
            return True, fn(*args, **kwargs)
    return False, None


# ──────────────────────────── Helfer: Daten ────────────────────────────

def _jsonable(obj: Any) -> Any:
    """Macht pydantic-Modelle / dataclasses / verschachtelte Container JSON-fertig."""
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if hasattr(obj, "model_dump"):
        try:
            return obj.model_dump(mode="json")
        except Exception:
            pass
    if hasattr(obj, "dict"):
        try:
            return obj.dict()
        except Exception:
            pass
    if isinstance(obj, dict):
        return {k: _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    # dataclass o.ae.
    if hasattr(obj, "__dict__"):
        return {k: _jsonable(v) for k, v in vars(obj).items()}
    return str(obj)


def _get_transcript(transcript_id: str) -> Optional[dict]:
    if store is None:
        return None
    try:
        return store.get_transcript(transcript_id)
    except Exception:
        return None


# ──────────────────────────── Heuristischer Fallback-Replay ────────────────────

def _events_from_transcript(transcript: dict) -> list[dict]:
    """Baut Propagations-Events direkt aus den Agenten-Turns + Strategie-Graph.

    Fallback, falls Modul G (Pipeline) noch nicht verfuegbar ist. Jeder
    Agenten-Turn traegt bereits ``state_id`` + ``move_type`` (siehe synth-Daten).
    Daraus wird die Kante (``edge_id``) und das Beta-Gewicht (``score``) aus dem
    geladenen Graphen aufgeloest. Vollstaendig deterministisch, keine API-Keys.
    """
    graph = None
    if sg is not None:
        try:
            graph = sg.load_graph_from_json(store.get_strategy_graph())  # type: ignore[union-attr]
        except Exception:
            graph = None

    # Kanten-Index: (from_state, move_type) -> (edge_id, weight, to_state)
    edge_index: dict[tuple, tuple] = {}
    if graph is not None:
        for e in graph.edges.values():
            edge_index[(e.from_state, e.move_type)] = (
                e.edge_id, round(e.weight, 4), e.to_state,
            )

    events: list[dict] = []
    idx = 0
    for turn in transcript.get("turns", []):
        if turn.get("role") != "agent":
            continue
        state_id = turn.get("state_id")
        move_type = turn.get("move_type")
        if not state_id or not move_type:
            continue
        edge_id, score, to_state = edge_index.get(
            (state_id, move_type), (None, 0.5, None)
        )
        events.append({
            "idx": idx,
            "state_id": state_id,
            "move_type": move_type,
            "edge": edge_id,
            "to_state": to_state,
            "score": score,
        })
        idx += 1
    return events


def _normalize_events(raw: Any) -> list[dict]:
    """Vereinheitlicht Propagations-Events aus Modul G auf das SSE-Schema.

    Akzeptiert Liste von dicts oder dataclasses/pydantic und stellt die Felder
    ``idx, state_id, move_type, edge, score`` (plus ``to_state`` wenn vorhanden)
    sicher. Robust gegen abweichende Schluesselnamen aus Modul G.
    """
    out: list[dict] = []
    for i, ev in enumerate(_jsonable(raw) or []):
        if not isinstance(ev, dict):
            continue
        # Spec verlangt fuer 'edge' den Kanten-Identifier (String). Modul G
        # liefert 'edge_id' (z.B. "E01") plus ein 'edge'-dict {source,target}
        # fuer die Viz — wir bevorzugen die ID, behalten das Objekt als 'edge_obj'.
        edge_id = ev.get("edge_id")
        edge_obj = ev.get("edge")
        if edge_id is None and isinstance(edge_obj, str):
            edge_id = edge_obj
        if isinstance(edge_obj, dict):
            edge_obj = edge_obj
        else:
            edge_obj = None

        # Spec-'score' ist numerisch. Modul G kann hier ein Score-dict liefern;
        # dann leiten wir eine 0..1-Kennzahl ab (1 - overall_risk/100), sonst
        # nehmen wir direkt den Zahlenwert (z.B. Kanten-Gewicht).
        raw_score = ev.get("score", ev.get("weight", 0.0))
        score_obj = raw_score if isinstance(raw_score, dict) else None
        score = _coerce_score(raw_score)

        out.append({
            "idx": ev.get("idx", i),
            "state_id": ev.get("state_id", ev.get("from_state")),
            "move_type": ev.get("move_type"),
            "edge": edge_id,
            "edge_obj": edge_obj,
            "to_state": ev.get("to_state"),
            "score": score,
            "score_detail": score_obj,
        })
    return out


def _coerce_score(raw: Any) -> float:
    """Macht aus einem Roh-Score eine numerische 0..1-Kennzahl fuers Viz.

    * Zahl                         → direkt (gerundet).
    * dict mit ``overall_risk``    → 1 - risk/100 (Erfolgsneigung des Schritts).
    * dict mit ``weight``/``score``→ dieser Wert.
    * sonst                        → 0.0.
    """
    if isinstance(raw, (int, float)):
        try:
            return round(float(raw), 4)
        except Exception:
            return 0.0
    if isinstance(raw, dict):
        if "weight" in raw:
            try:
                return round(float(raw["weight"]), 4)
            except Exception:
                pass
        if "overall_risk" in raw:
            try:
                return round(1.0 - float(raw["overall_risk"]) / 100.0, 4)
            except Exception:
                pass
        if isinstance(raw.get("score"), (int, float)):
            return round(float(raw["score"]), 4)
    return 0.0


def _build_replay(transcript_id: str) -> dict:
    """Erzeugt das Replay-Resultat fuer ein Transkript.

    Bevorzugt Modul G (``run_case`` / ``replay_events``); faellt sonst auf den
    heuristischen Transkript-basierten Replay zurueck. Gibt immer
    ``{turns, propagation_events, score, outcome}`` zurueck (Werte ggf. None).
    """
    transcript = _get_transcript(transcript_id)
    if transcript is None:
        raise HTTPException(status_code=404, detail=f"Transkript '{transcript_id}' nicht gefunden")

    turns = transcript.get("turns", [])
    score: Any = None
    outcome: Any = None
    events: list[dict] = []

    tp = _load_pipeline()

    # 1) GESPEICHERTE Propagations-Events ZUERST (data/propagations/<id>.json) —
    #    sofort, KEIN LLM. (Frueher lief hier run_case mit Mimo-Scoring -> ~10s pro Replay,
    #    obwohl Events + Outcome bereits aus run_all persistiert sind.)
    if tp is not None and callable(getattr(tp, "replay_events", None)):
        try:
            ev = tp.replay_events(transcript_id)
        except TypeError:
            try:
                ev = tp.replay_events(transcript)
            except Exception:
                ev = None
        except Exception:
            ev = None
        if ev:
            events = _normalize_events(ev)

    # 2) GESPEICHERTES Outcome (outcomes.json) — sofort, kein Recompute.
    if store is not None:
        try:
            for o in store.get_outcomes():
                if o.get("transcript_id") == transcript_id:
                    outcome = o
                    break
        except Exception:
            outcome = None

    # 3) NUR wenn nichts gespeichert ist: run_case (langsam, mit LLM) als Notfall.
    if not events and tp is not None and callable(getattr(tp, "run_case", None)):
        case = None
        cid = transcript.get("case_id")
        if cid and store is not None:
            try:
                case = store.get_case(cid)
            except Exception:
                case = None
        try:
            rc_res = tp.run_case(transcript, case)
        except TypeError:
            try:
                rc_res = tp.run_case(transcript)
            except Exception:
                rc_res = None
        except Exception:
            rc_res = None
        res = _jsonable(rc_res) or {}
        if isinstance(res, dict):
            score = res.get("score")
            outcome = outcome or res.get("outcome")
            ev2 = res.get("propagation_events") or res.get("events")
            if ev2:
                events = _normalize_events(ev2)

    # 4) Letzter Fallback: Events direkt aus dem Transkript ableiten.
    if not events:
        events = _events_from_transcript(transcript)

    # Overall-Score (fuer Live-Scoring-Panel) aus dem letzten Event ableiten, falls leer.
    if score is None and events:
        sd = events[-1].get("score") or events[-1].get("score_detail")
        if isinstance(sd, dict):
            score = sd

    return {
        "transcript_id": transcript_id,
        "turns": _jsonable(turns),
        "propagation_events": events,
        "score": _jsonable(score),
        "outcome": _jsonable(outcome),
    }


# ──────────────────────────── Endpoints ────────────────────────────

@router.post("/run")
def run_pipeline() -> dict:
    """Jagt alle Transkripte durch die Pipeline (Modul G) und gibt eine Summary.

    Ohne Modul G: 503 (die eigentliche Verarbeitung lebt in Modul G; ein blosser
    Replay-Fallback waere kein vollwertiger Pipeline-Lauf). Der Endpoint crasht nie.
    """
    tp = _load_pipeline()
    if tp is None:
        raise HTTPException(
            status_code=503,
            detail="Pipeline (Modul G) nicht verfuegbar — Lauf nicht moeglich.",
        )
    found, result = _call_first(tp, ["run_all"])
    if not found:
        raise HTTPException(
            status_code=503,
            detail="Pipeline.run_all() nicht verfuegbar.",
        )
    summary = _jsonable(result)
    if not isinstance(summary, dict):
        summary = {"result": summary}
    summary.setdefault("ok", True)
    return summary


@router.get("/results")
def results() -> dict:
    """Aggregierte Outcomes + Scores aus dem Store.

    Liefert Gesamt-/Gewinn-Zaehler, Verteilung der ``outcome_class`` sowie die
    Roh-Outcomes. Score-Aggregat: Mittelwert je Score-Dim ueber alle Outcomes,
    die einen Score tragen. Tolerant: fehlt der Store/Daten -> leere Aggregate.
    """
    if store is None:
        return {"ok": False, "total": 0, "won": 0, "by_outcome_class": {}, "outcomes": []}

    try:
        outcomes = store.get_outcomes() or []
    except Exception:
        outcomes = []

    by_class: dict[str, int] = {}
    won = 0
    for o in outcomes:
        if not isinstance(o, dict):
            continue
        if o.get("won"):
            won += 1
        cls = o.get("outcome_class") or "unbekannt"
        by_class[cls] = by_class.get(cls, 0) + 1

    # Score-Aggregat (Mittelwert je Dim) ueber persistierte Scores.
    dim_sums: dict[str, float] = {}
    dim_counts: dict[str, int] = {}
    risk_sum = 0.0
    risk_n = 0
    try:
        cases = store.get_cases() or []
    except Exception:
        cases = []
    for c in cases:
        if not isinstance(c, dict):
            continue
        sc = c.get("score")
        if not isinstance(sc, dict):
            continue
        for d in sc.get("dims", []) or []:
            if not isinstance(d, dict):
                continue
            name = d.get("dim")
            val = d.get("score")
            if name is None or val is None:
                continue
            try:
                dim_sums[name] = dim_sums.get(name, 0.0) + float(val)
                dim_counts[name] = dim_counts.get(name, 0) + 1
            except Exception:
                continue
        if isinstance(sc.get("overall_risk"), (int, float)):
            risk_sum += float(sc["overall_risk"])
            risk_n += 1

    dim_avg = {k: round(dim_sums[k] / dim_counts[k], 1) for k in dim_sums if dim_counts.get(k)}

    total = len(outcomes)
    return {
        "ok": True,
        "total": total,
        "won": won,
        "win_rate": round(won / total, 3) if total else 0.0,
        "by_outcome_class": by_class,
        "score_dim_avg": dim_avg,
        "avg_overall_risk": round(risk_sum / risk_n, 1) if risk_n else None,
        "outcomes": _jsonable(outcomes),
    }


@router.post("/replay/{transcript_id}")
def replay(transcript_id: str) -> dict:
    """Spielt ein Transkript Turn-fuer-Turn nach (fuer die Live-Demo).

    Gibt ``{turns, propagation_events, score, outcome}`` zurueck. Funktioniert
    ohne API-Keys (heuristischer Fallback aus Transkript + Strategie-Graph).
    """
    return _build_replay(transcript_id)


# ──────────────────────────── Live-Schritt (Brain-Viz-Live) ────────────────────

# Default-Startzustand des Strategie-Graphen, falls der Client (noch) keinen
# state_id mitschickt. Erster Knoten nach dem IVR-Menue.
_DEFAULT_START_STATE = "BEGRUESSUNG"

# Frontend-Rollen ('agent'/'user'/'ai') -> Scoring-Rollen (models.Turn).
_ROLE_MAP = {
    "agent": "agent",
    "ai": "agent",
    "system": "system",
    "user": "counterpart",
    "counterpart": "counterpart",
    "gegenseite": "counterpart",
}


def _norm_turns(raw_turns: Any, last_text: Optional[str]) -> list[dict]:
    """Normalisiert den Teil-Dialog auf ``[{role, text}]`` (Scoring-Rollen).

    Akzeptiert die Live-Turns aus dem Frontend (``role`` 'agent'/'user') oder —
    wenn keine Turns vorliegen — einen einzelnen ``last_text`` (von der
    Gegenseite). Robust: ueberspringt leere/kaputte Eintraege.
    """
    out: list[dict] = []
    if isinstance(raw_turns, list):
        for t in raw_turns:
            if not isinstance(t, dict):
                continue
            text = str(t.get("text") or "").strip()
            if not text:
                continue
            role = _ROLE_MAP.get(str(t.get("role") or "").lower(), "counterpart")
            out.append({"role": role, "text": text})
    if not out and last_text:
        out.append({"role": "counterpart", "text": str(last_text).strip()})
    return out


def _fast_signal(turns: list[dict], last_text: Optional[str]):
    """Leitet schnell ein ``LiveSignal`` aus dem Teil-Dialog ab.

    Zwei Wege:
      * Voller Teil-Dialog (>=1 Gegenseiten-Turn) -> ``scoring.score_transcript``
        + ``scoring.signal_from_score`` (deterministische Heuristik ohne Key,
        crasht nie).
      * Nur ``last_text`` / kein Scoring-Modul -> minimaler Keyword-Reflex direkt
        ins LiveSignal (kein I/O).

    Gibt ``(signal, score_dict_or_None)`` zurueck. ``signal`` ist nie None
    (Fallback = neutrales LiveSignal), solange Modul C verfuegbar ist.
    """
    # ECHTZEIT-HOT-PATH: ausschliesslich schneller Keyword-Reflex, KEIN LLM.
    # Pro Turn muss das < 1 ms sein, damit der Brain-Graph live mitleuchtet.
    # (Das volle LLM-Scoring via Mimo laeuft offline im Replay/run_all, nicht hier.)
    text = (last_text or " ".join(t.get("text", "") for t in (turns or []))).lower()
    einwand = "keiner"
    ident = 100
    esk = 10
    koop = 55
    einwill = 50
    if any(k in text for k in ("vollmacht", "bevollmächtigt", "bevollmaechtigt")):
        einwand = "vollmacht"
    elif any(k in text for k in ("nur schriftlich", "schriftform", "per post")):
        einwand = "nur_schriftlich"
    elif any(k in text for k in ("datenschutz", "dsgvo", "personenbezogen")):
        einwand = "datenschutz"
    elif any(k in text for k in ("finde ich nicht", "kein treffer", "nicht zuordnen",
                                 "ausgebaut", "keine malo", "nimmt nicht teil")):
        einwand = "identitaet_unklar"
        ident = 25
    if any(k in text for k in ("anwalt", "beschwerde", "frechheit", "auflegen", "warteschleife")):
        esk = max(esk, 70)
    if any(k in text for k in ("gerne", "kein problem", "machen wir", "alles klar",
                               "guck mal", "schaue", "moment")):
        koop = 80
    if any(k in text for k in ("bestätige", "bestaetige", "vorgangsnummer", "in bearbeitung",
                               "richtige malo", "richtige marktlokation", "zurücklesen")):
        einwill = 80

    score_snapshot: Optional[dict] = {
        "dims": [
            {"dim": "identifikations_konfidenz", "score": ident, "reasoning": ""},
            {"dim": "sachbearbeiter_kooperation", "score": koop, "reasoning": ""},
            {"dim": "eskalations_risiko", "score": esk, "reasoning": ""},
            {"dim": "einwilligung_erhalten", "score": einwill, "reasoning": ""},
        ],
        "einwand_typ": einwand,
    }
    signal = None
    if sg is not None:
        try:
            signal = sg.LiveSignal(
                intent=einwand if einwand != "keiner" else "",
                einwand_typ=einwand,
                sachbearbeiter_kooperation=koop,
                eskalations_risiko=esk,
                identifikations_konfidenz=ident,
                time_in_call_s=float(max(1, len(turns or [])) * 8.0),
            )
        except Exception:
            signal = None

    return signal, score_snapshot


def _load_live_graph():
    """Laedt den Strategie-Graph fuer den Live-Schritt (oder None)."""
    if sg is None or store is None:
        return None
    try:
        return sg.load_graph_from_json(store.get_strategy_graph())
    except Exception:
        return None


# ──────────────────────────── Live-Propagation persistieren ────────────────────
#
# Modul M PRINZIP (keine Parallelstruktur): Der Live-Anruf MUSS — wie jedes
# gespeicherte Transkript — eine echte, nicht-leere Propagation in
# ``data/propagations/<live_transcript_id>.json`` hinterlassen. Bisher blieb dieses
# File leer ([]), weil ``live_step`` die Events nur zurueckgab. Hier sammeln wir die
# Live-Schritte pro Session (minimaler, robuster In-Memory-Puffer) und schreiben sie
# nach jedem Schritt atomar auf Platte — dieselbe Datei, die der Replay/SSE-Pfad und
# der weight_trainer lesen. Kein globaler Zustand, der andere Calls bricht: jede
# Session haengt an ihrem eigenen, stabil aus dem Gespraech abgeleiteten Key.

_PROP_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "propagations")
_LIVE_LOCK = threading.RLock()
# session_key -> list[event-dict] (akkumulierte Live-Propagation dieser Session).
_LIVE_SESSIONS: dict[str, list[dict]] = {}


def _live_session_key(body: dict, turns: list[dict]) -> str:
    """Stabiler Session-/Datei-Key fuer eine Live-Propagation.

    Bevorzugt eine explizit mitgeschickte id (``live_transcript_id`` /
    ``transcript_id`` / ``session_id``). Fehlt sie, leiten wir einen STABILEN Key
    (ohne Zeitstempel, damit er ueber alle Schritte derselben Session gleich bleibt)
    aus dem ersten Gegenseiten-Turn + Szenario ab — analog zur learn-Transkript-id.
    """
    explicit = (
        body.get("live_transcript_id")
        or body.get("transcript_id")
        or body.get("session_id")
    )
    if explicit:
        return str(explicit).strip()
    scen = "".join(c for c in str(body.get("scenario") or "live") if c.isalnum() or c == "_") or "live"
    base = (turns[0]["text"] if turns else "") or ""
    short = hashlib.sha1(base.encode("utf-8")).hexdigest()[:8] if base else "leer"
    return f"live_{scen}_{short}"


def _persist_live_event(session_key: str, event: dict) -> None:
    """Haengt ein Live-Propagations-Event an den Session-Puffer und schreibt die
    komplette (deduplizierte) Liste atomar nach data/propagations/<key>.json.

    Robust: jeder I/O-Fehler wird verschluckt — der Live-Schritt darf nie crashen.
    Idempotenz pro idx: ein erneuter Schritt mit gleichem ``idx`` ersetzt den
    vorhandenen Eintrag (kein Aufblaehen bei Re-Tries).
    """
    if not session_key or not isinstance(event, dict):
        return
    try:
        with _LIVE_LOCK:
            buf = _LIVE_SESSIONS.setdefault(session_key, [])
            idx = event.get("idx")
            replaced = False
            if idx is not None:
                for i, ex in enumerate(buf):
                    if ex.get("idx") == idx:
                        buf[i] = event
                        replaced = True
                        break
            if not replaced:
                buf.append(event)
            snapshot = list(buf)
        os.makedirs(_PROP_DIR, exist_ok=True)
        path = os.path.join(_PROP_DIR, f"{session_key}.json")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(snapshot, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    except Exception:
        # Persistenz ist best-effort; der Live-Schritt selbst bleibt unangetastet.
        pass


@router.post("/live_step")
def live_step(body: dict) -> dict:
    """Ein Live-Propagations-Schritt waehrend des echten Anrufs (Brain-Viz-Live).

    Body: ``{turns:[{role,text}] ODER last_text:str, state_id:str|null,
    scenario:str|null}``.

    Bewertet den bisherigen Teil-Dialog (schnelle Heuristik via Modul D, kein
    Key noetig), leitet ein ``LiveSignal`` ab und propagiert vom ``state_id``
    (Default: Startzustand) ueber Modul C. Antwort:
    ``{next_state_id, move_type, edge:{source,target}, active_node,
    score_snapshot}``.

    Schnell (O(k), keine API-Keys) und robust: faellt der Graph/Modul aus, wird
    ein neutraler Schritt zurueckgegeben statt zu crashen (HTTP 200).
    """
    if not isinstance(body, dict):
        body = {}

    turns = _norm_turns(body.get("turns"), None)
    last_text = body.get("last_text")
    if not turns:
        turns = _norm_turns(None, last_text)

    state_id = body.get("state_id") or _DEFAULT_START_STATE

    signal, score_snapshot = _fast_signal(turns, last_text)

    graph = _load_live_graph()

    # Standard-Antwort (degradiert sauber, falls Graph/Signal fehlen).
    result: dict = {
        "next_state_id": None,
        "move_type": None,
        "edge": None,
        "active_node": state_id,
        "score_snapshot": score_snapshot,
    }

    if graph is None or signal is None:
        return result

    # Unbekannter state_id -> auf den Startzustand zuruecksetzen, damit die Viz
    # nicht stehenbleibt.
    if graph.get_state(state_id) is None:
        state_id = _DEFAULT_START_STATE
        result["active_node"] = state_id

    try:
        move = sg.propagate(graph, state_id, signal)
    except Exception:
        move = None

    if move is not None:
        result["next_state_id"] = move.to_state
        result["move_type"] = move.move_type
        result["edge"] = {"source": move.from_state, "target": move.to_state}
        result["edge_id"] = move.edge_id
        result["score_snapshot"] = score_snapshot

    # ── Live-Verlauf PERSISTIEREN (echte, nicht-leere Propagation) ──
    # Unveraendert bleibt die Antwort oben; zusaetzlich schreiben wir den Schritt
    # in dasselbe Propagations-File, das Replay/SSE/weight_trainer lesen. Das
    # Event-Schema spiegelt die gespeicherten Propagations (idx, state_id,
    # move_type, edge_id, edge, score), damit kein Parallelformat entsteht.
    try:
        session_key = _live_session_key(body, turns)
        with _LIVE_LOCK:
            next_idx = len(_LIVE_SESSIONS.get(session_key, []))
        event = {
            "idx": next_idx,
            "state_id": result.get("active_node"),
            "actual_move": result.get("move_type"),
            "move_type": result.get("move_type"),
            "edge_id": result.get("edge_id"),
            "edge": result.get("edge")
            or {"source": result.get("active_node"), "target": result.get("next_state_id")},
            "score": score_snapshot,
        }
        _persist_live_event(session_key, event)
    except Exception:
        # Persistenz darf den Live-Schritt nie stoeren.
        pass

    return result


# ──────────────────────────── SSE-Stream ────────────────────────────

def _sse_response_class():
    """Importiert ``EventSourceResponse`` lazy (sse-starlette).

    Gibt die Klasse oder ``None`` zurueck, falls das Paket fehlt — so bleibt der
    Router importierbar, auch wenn ``sse-starlette`` (noch) nicht installiert ist.
    """
    try:
        from sse_starlette.sse import EventSourceResponse  # type: ignore
        return EventSourceResponse
    except Exception:
        return None


@router.get("/stream/{transcript_id}")
async def stream(transcript_id: str):
    """Server-Sent-Events: emittiert die Propagations-Schritte nacheinander.

    Pro Propagations-Event ein ``data:``-Frame
    (``{idx, state_id, move_type, edge, score}``), mit ~0.6 s Pause dazwischen
    (Schritt-fuer-Schritt-Visualisierung im Frontend). Abschluss mit
    ``event: done``.

    Ohne ``sse-starlette`` -> 503 (statt Crash). Der Replay selbst laeuft ohne
    API-Keys (Heuristik-Fallback).
    """
    EventSourceResponse = _sse_response_class()
    if EventSourceResponse is None:
        raise HTTPException(
            status_code=503,
            detail="SSE nicht verfuegbar (sse-starlette nicht installiert).",
        )

    # Replay vor dem Streamen aufbauen (404 sauber, bevor der Stream startet).
    replay_data = _build_replay(transcript_id)
    events = replay_data.get("propagation_events", [])

    async def event_gen():
        for ev in events:
            payload = {
                "idx": ev.get("idx"),
                "state_id": ev.get("state_id"),
                "move_type": ev.get("move_type"),
                "edge": ev.get("edge"),
                "score": ev.get("score"),
            }
            yield {"event": "step", "data": json.dumps(payload, ensure_ascii=False)}
            await asyncio.sleep(0.6)
        yield {
            "event": "done",
            "data": json.dumps(
                {
                    "transcript_id": transcript_id,
                    "steps": len(events),
                    "score": replay_data.get("score"),
                    "outcome": replay_data.get("outcome"),
                },
                ensure_ascii=False,
            ),
        }

    return EventSourceResponse(event_gen())
