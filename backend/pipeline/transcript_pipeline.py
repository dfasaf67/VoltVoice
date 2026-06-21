"""VoltVoice — Pipeline (Modul G).

Exerziert Transkripte durch die volle Kette:

    Scoring (Modul D)  →  Strategie-Replay (Modul C, Turn-fuer-Turn `propagate`)
      →  Outcome-Klassifikation  →  Nachfass-Mail (Modul F)  →  persistieren (Store).

Oeffentliche API:
    run_case(transcript, case)         -> {score, path, outcome, mail, propagation_events}
    run_all()                          -> Sammel-Report ueber alle Transkripte
    replay_events(transcript_id)       -> gespeicherte Propagations-Events (oder neu berechnet)

Lauffaehig OHNE API-Keys: Modul D scort dann heuristisch, Modul F nutzt Templates.
Diese Datei selbst macht KEINE LLM-Aufrufe — sie orchestriert nur. Fehlende/kaputte
Abhaengigkeiten degradieren sauber (deterministischer Fallback), nie crashen.
"""
from __future__ import annotations

import json
import os
from typing import Any, Optional

# ──────────────────────────── robuste Imports ────────────────────────────
# Lauf-Kontext ist `cd backend && uvicorn app:app` (Importpfade relativ zu backend/),
# manche Tests laufen aber als `backend.pipeline...`. Beide Pfade werden toleriert.
# Fehlt ein Modul komplett (paralleler Bau noch nicht fertig), faellt die Pipeline
# auf einen deterministischen Stub zurueck statt zu crashen.

def _imp(*candidates: str):
    """Importiert das erste verfuegbare Modul aus den Kandidaten, sonst None."""
    import importlib
    for name in candidates:
        try:
            return importlib.import_module(name)
        except Exception:
            continue
    return None


_models = _imp("models", "backend.models")
store = _imp("engine.store", "backend.engine.store")
scoring = _imp("engine.scoring", "backend.engine.scoring")
strategy_graph = _imp("engine.strategy_graph", "backend.engine.strategy_graph")
followup_mail = _imp("engine.followup_mail", "backend.engine.followup_mail")
# CLOSELOOP (Clearing-Calls): Outcome-Extraktor + E-Mail-Agent. Fehlen sie,
# degradiert die Pipeline sauber (kein Crash, Outcome bleibt ohne diagnosis-Felder).
outcome_extractor = _imp("engine.outcome_extractor", "backend.engine.outcome_extractor")
email_agent = _imp("engine.email_agent", "backend.engine.email_agent")


# Kontrakte aus models.py (Konstanten + Klassen). Fallbacks falls models fehlt.
if _models is not None:
    OUTCOME_CLASSES = list(getattr(_models, "OUTCOME_CLASSES", []))
    CallOutcome = getattr(_models, "CallOutcome", None)
    FollowupMail = getattr(_models, "FollowupMail", None)
    SCORE_DIMS = list(getattr(_models, "SCORE_DIMS", []))
else:  # pragma: no cover - models ist Konvergenz-Datei, praktisch immer da
    OUTCOME_CLASSES = [
        "bestaetigt", "vollmacht_verlangt", "nur_schriftlich",
        "identifikation_gescheitert", "abgelehnt", "human_review",
    ]
    CallOutcome = None
    FollowupMail = None
    SCORE_DIMS = [
        "identifikations_konfidenz", "rechtsgrundlage_staerke",
        "sachbearbeiter_kooperation", "eskalations_risiko",
        "einwilligung_erhalten",
    ]

_HERE = os.path.dirname(os.path.abspath(__file__))
_PROP_DIR = os.path.join(_HERE, "..", "data", "propagations")


# ──────────────────────────── kleine Helfer ────────────────────────────


def _as_dict(obj: Any) -> dict:
    """pydantic-Model ODER dict -> dict."""
    if obj is None:
        return {}
    if isinstance(obj, dict):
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
    try:
        return dict(obj)
    except Exception:
        return {}


def _dim_value(score_dict: dict, dim: str, default: int = 0) -> int:
    """Liest einen Dim-Score (0..100) aus einem CallScore-Dict."""
    for d in score_dict.get("dims", []) or []:
        if isinstance(d, dict) and d.get("dim") == dim:
            v = d.get("score")
            try:
                return int(v) if v is not None else default
            except Exception:
                return default
    return default


def _edge_id(edge: Any) -> Optional[str]:
    """Holt die edge_id aus einem MoveEdge (dataclass) ODER dict."""
    if edge is None:
        return None
    if isinstance(edge, dict):
        return edge.get("edge_id") or edge.get("id")
    return getattr(edge, "edge_id", None) or getattr(edge, "id", None)


def _edge_field(edge: Any, *names: str):
    if edge is None:
        return None
    for n in names:
        if isinstance(edge, dict):
            if n in edge and edge[n] is not None:
                return edge[n]
        else:
            v = getattr(edge, n, None)
            if v is not None:
                return v
    return None


# ──────────────────────────── Scoring-Fallback ────────────────────────────


def _heuristic_score(transcript: dict) -> dict:
    """Deterministischer Notnagel, falls Modul D fehlt. Erzeugt ein CallScore-Dict.

    Sehr grob: leitet Dim-Scores aus Szenario + simplen Text-Heuristiken ab.
    Echtes Scoring (mit/ohne Key) liefert Modul D — dies ist nur die Crash-Absicherung.
    """
    scenario = (transcript.get("scenario") or "").lower()
    turns = transcript.get("turns", []) or []
    text = " ".join((t.get("text") or "") for t in turns).lower()

    # Defaultprofil
    dims = {
        "identifikations_konfidenz": 55,
        "rechtsgrundlage_staerke": 55,
        "sachbearbeiter_kooperation": 55,
        "eskalations_risiko": 25,
        "einwilligung_erhalten": 50,
    }
    einwand = "keiner"

    if "kooperativ" in scenario:
        dims.update(sachbearbeiter_kooperation=85, einwilligung_erhalten=85,
                    identifikations_konfidenz=80, eskalations_risiko=10)
    elif "vollmacht" in scenario:
        dims.update(sachbearbeiter_kooperation=55, einwilligung_erhalten=40,
                    rechtsgrundlage_staerke=60)
        einwand = "vollmacht"
    elif "schriftlich" in scenario:
        dims.update(sachbearbeiter_kooperation=50, einwilligung_erhalten=45)
        einwand = "nur_schriftlich"
    elif "datenschutz" in scenario:
        dims.update(sachbearbeiter_kooperation=45, einwilligung_erhalten=35,
                    eskalations_risiko=40)
        einwand = "datenschutz"
    elif "identifikation_scheitert" in scenario or "ident" in scenario:
        dims.update(identifikations_konfidenz=25, sachbearbeiter_kooperation=45,
                    einwilligung_erhalten=20)
        einwand = "identitaet_unklar"
    elif "ablehnung" in scenario:
        dims.update(sachbearbeiter_kooperation=20, einwilligung_erhalten=10,
                    eskalations_risiko=55, identifikations_konfidenz=35)
        einwand = "grundsaetzliche_ablehnung"
    elif "zustaendig" in scenario:
        dims.update(sachbearbeiter_kooperation=50, einwilligung_erhalten=40)
        einwand = "zustaendigkeit"
    elif "skeptisch" in scenario:
        dims.update(sachbearbeiter_kooperation=45, eskalations_risiko=35,
                    einwilligung_erhalten=45)

    if "bestätig" in text or "bestaetig" in text or "schicke" in text or "maile" in text:
        dims["einwilligung_erhalten"] = max(dims["einwilligung_erhalten"], 75)

    overall_risk = int(dims["eskalations_risiko"])
    return {
        "case_id": transcript.get("case_id"),
        "transcript_id": transcript.get("transcript_id"),
        "dims": [{"dim": k, "score": v, "reasoning": "Heuristik-Fallback"} for k, v in dims.items()],
        "einwand_typ": einwand,
        "overall_risk": overall_risk,
        "recommended_path": [],
        "summary": f"Heuristik-Score (kein Modul D), Szenario={scenario or 'unbekannt'}.",
    }


def _score(transcript: dict) -> dict:
    """Ruft Modul D; faellt bei Fehlen/Fehler auf Heuristik zurueck. Gibt CallScore-Dict."""
    if scoring is not None and hasattr(scoring, "score_transcript"):
        try:
            res = scoring.score_transcript(transcript)
            d = _as_dict(res)
            if d:
                d.setdefault("transcript_id", transcript.get("transcript_id"))
                d.setdefault("case_id", transcript.get("case_id"))
                return d
        except Exception:
            pass
    return _heuristic_score(transcript)


# ──────────────────────────── LiveSignal je Schritt ────────────────────────────


def _signal_for_step(score_dict: dict, step_idx: int, n_steps: int):
    """Leitet ein LiveSignal fuer den aktuellen Replay-Schritt ab.

    Bevorzugt Modul C/D `signal_from_score(score: CallScore, time_in_call_s, last_intent)`.
    `time_in_call_s` waechst monoton mit dem Schrittindex (Replay-Fortschritt), damit
    zeitliche Gates plausibel greifen. Faellt Modul D aus oder weicht die Signatur ab,
    wird ein dict-Signal zurueckgegeben (`_fallback_propagate` versteht es).
    """
    # geschaetzte Call-Sekunden bis zu diesem Schritt (monoton)
    t = 7.5 * 2 * (step_idx + 1)  # ~15s pro Agent/Gegenseite-Paar, vgl. Seed-ts
    einwand = score_dict.get("einwand_typ") or "keiner"

    if scoring is not None and hasattr(scoring, "signal_from_score"):
        try:
            score_model = _to_model("CallScore", score_dict)
            # Echte Signatur erwartet ein CallScore-Model + Zeit + last_intent.
            if not isinstance(score_model, dict):
                return scoring.signal_from_score(score_model, t, "")
        except Exception:
            pass

    # Fallback: dict-Signal aus den Dims
    intent = ""
    if einwand and einwand != "keiner":
        intent = einwand
    return {
        "intent": intent,
        "einwand_typ": einwand,
        "sentiment_score": _dim_value(score_dict, "sachbearbeiter_kooperation", 50) / 100.0,
        "identifikations_konfidenz": _dim_value(score_dict, "identifikations_konfidenz", 50),
        "eskalations_risiko": _dim_value(score_dict, "eskalations_risiko", 0),
        "sachbearbeiter_kooperation": _dim_value(score_dict, "sachbearbeiter_kooperation", 50),
        "time_in_call_s": 30.0 * (step_idx + 1),
    }


# ──────────────────────────── Strategie-Replay ────────────────────────────


def _load_graph():
    """Laedt den Strategie-Graphen als StrategyGraph (Modul C) ODER als rohes dict."""
    raw = None
    if store is not None and hasattr(store, "get_strategy_graph"):
        try:
            raw = store.get_strategy_graph()
        except Exception:
            raw = None
    if raw is None:
        raw = {"nodes": [], "edges": []}
    if strategy_graph is not None:
        loader = getattr(strategy_graph, "load_graph_from_json", None) \
            or getattr(strategy_graph, "load_graph", None)
        if loader is not None:
            try:
                return loader(raw), raw
            except Exception:
                pass
    return None, raw


def _propagate(graph_obj, raw_graph: dict, state_id: str, signal):
    """Ruft Modul C `propagate`; faellt sonst auf dict-basierte Greedy-Wahl zurueck."""
    if graph_obj is not None and strategy_graph is not None and hasattr(strategy_graph, "propagate"):
        try:
            edge = strategy_graph.propagate(graph_obj, state_id, signal)
            if edge is not None:
                return edge
        except Exception:
            pass
    return _fallback_propagate(raw_graph, state_id, signal)


def _fallback_propagate(raw_graph: dict, state_id: str, signal) -> Optional[dict]:
    """Deterministische Greedy-Auswahl ueber die rohen Kanten (kein Modul C noetig).

    Score = weight(alpha/(alpha+beta)) * signal_match. Beruecksichtigt einfache Gates
    (required_intent). Liefert ein edge-dict oder None.
    """
    edges = [e for e in (raw_graph.get("edges") or []) if e.get("source") == state_id]
    if not edges:
        return None
    if isinstance(signal, dict):
        intent = (signal.get("intent") or signal.get("einwand_typ") or "").lower()
        koop = float(signal.get("sachbearbeiter_kooperation", 50))
        risiko = float(signal.get("eskalations_risiko", 0))
    else:
        intent = (getattr(signal, "intent", "") or "").lower()
        koop = float(getattr(signal, "sentiment_score", 0.5)) * 100.0
        risiko = float(getattr(signal, "extra", {}).get("eskalations_risiko", 0)) if hasattr(signal, "extra") else 0.0

    best = None
    best_score = -1.0
    for e in edges:
        req = (e.get("required_intent") or "").lower()
        if req and not intent.startswith(req):
            continue
        a = float(e.get("alpha", 2.0))
        b = float(e.get("beta", 2.0))
        w = a / (a + b) if (a + b) > 0 else 0.0
        mv = e.get("move_type") or ""
        match = 1.0
        if mv == "bestaetigung_bitten" and koop >= 70:
            match = 1.4
        if mv == "vollmacht_referenzieren" and intent.startswith("vollmacht"):
            match = 1.5
        if mv == "norm_zitieren" and intent.startswith("vollmacht"):
            match = 1.2
        if mv == "eskalieren" and risiko >= 70:
            match = 1.6
        score = w * match
        if score > best_score:
            best_score = score
            best = e
    return best


def _build_propagation_events(transcript: dict, score_dict: dict) -> list[dict]:
    """Geht die agent-Turns durch, leitet je Schritt ein LiveSignal ab, propagiert
    und protokolliert pro Schritt {idx, state_id, move_type, edge:{source,target}, score-snapshot}.
    """
    graph_obj, raw_graph = _load_graph()
    agent_turns = [t for t in (transcript.get("turns") or []) if t.get("role") == "agent"]
    n = len(agent_turns)
    events: list[dict] = []

    # Dim-Snapshot einmal bauen (Score ist transkriptweit; pro Schritt skaliert nur die Zeit).
    snapshot = {
        "einwand_typ": score_dict.get("einwand_typ", "keiner"),
        "overall_risk": score_dict.get("overall_risk", 0),
    }
    for dim in SCORE_DIMS:
        snapshot[dim] = _dim_value(score_dict, dim, 0)

    for idx, turn in enumerate(agent_turns):
        state_id = turn.get("state_id")
        if not state_id:
            continue
        signal = _signal_for_step(score_dict, idx, n)
        edge = _propagate(graph_obj, raw_graph, state_id, signal)

        chosen_move = _edge_field(edge, "move_type")
        source = _edge_field(edge, "from_state", "source")
        target = _edge_field(edge, "to_state", "target")

        events.append({
            "idx": idx,
            "state_id": state_id,
            # was der Agent im Transkript tat vs. was der Graph empfehlen wuerde:
            "actual_move": turn.get("move_type"),
            "move_type": chosen_move,
            "edge_id": _edge_id(edge),
            "edge": {"source": source or state_id, "target": target},
            "score": dict(snapshot),
        })
    return events


def _path_from_transcript(transcript: dict) -> list[str]:
    """Sequenz der tatsaechlich gespielten move_types (agent-Turns) aus dem Transkript."""
    path = []
    for t in transcript.get("turns") or []:
        if t.get("role") == "agent" and t.get("move_type"):
            path.append(t["move_type"])
    return path


def _path_edges(transcript: dict, raw_graph: dict) -> list[str]:
    """Edge-IDs des im Transkript gegangenen Pfades (source/move_type -> edge_id)."""
    by_key: dict[tuple, str] = {}
    for e in raw_graph.get("edges") or []:
        by_key[(e.get("source"), e.get("move_type"))] = e.get("id") or e.get("edge_id")
    edge_ids: list[str] = []
    for t in transcript.get("turns") or []:
        if t.get("role") != "agent":
            continue
        key = (t.get("state_id"), t.get("move_type"))
        eid = by_key.get(key)
        if eid:
            edge_ids.append(eid)
    return edge_ids


# ──────────────────────────── Outcome-Klassifikation ────────────────────────────


def _classify_outcome(transcript: dict, score_dict: dict, case_dict: dict,
                      events: list[dict]) -> dict:
    """Bildet (scenario, score, einwand_typ) -> CallOutcome-Dict.

    outcome_class ist genau einer aus OUTCOME_CLASSES. `won` true bei erfolgreicher
    Bestaetigung. success_edges/failure_edges = edge_ids des im Transkript gegangenen
    Pfades (Erfolg -> success, sonst failure). mail_required True ausser autonomy>=3 & won.
    """
    scenario = (transcript.get("scenario") or "").lower()
    einwand = (score_dict.get("einwand_typ") or "keiner").lower()
    ident = _dim_value(score_dict, "identifikations_konfidenz", 0)
    koop = _dim_value(score_dict, "sachbearbeiter_kooperation", 0)
    einwilligung = _dim_value(score_dict, "einwilligung_erhalten", 0)
    risiko = _dim_value(score_dict, "eskalations_risiko", 0)

    # 1) Identifikation gescheitert hat Vorrang (Graph erzwingt < 40 die Eskalation).
    if ident < 40 or "identifikation_scheitert" in scenario or einwand == "identitaet_unklar":
        outcome_class = "identifikation_gescheitert"
        won = False
    # 2) Grundsaetzliche Ablehnung / hohes Eskalationsrisiko.
    elif "ablehnung" in scenario or einwand == "grundsaetzliche_ablehnung" or risiko >= 70:
        outcome_class = "abgelehnt"
        won = False
    # 3) Vollmacht verlangt.
    elif einwand == "vollmacht" or "vollmacht" in scenario:
        # Bei guter Kooperation + Einwilligung gilt es als bestaetigt (Vollmacht referenziert).
        if einwilligung >= 70 and koop >= 60:
            outcome_class = "bestaetigt"
            won = True
        else:
            outcome_class = "vollmacht_verlangt"
            won = False
    # 4) Nur schriftlich.
    elif einwand == "nur_schriftlich" or "schriftlich" in scenario:
        outcome_class = "nur_schriftlich"
        won = False
    # 5) Datenschutz / Zustaendigkeit -> Human-Review, sofern nicht klar bestaetigt.
    elif einwand in ("datenschutz", "zustaendigkeit") or "datenschutz" in scenario or "zustaendig" in scenario:
        if einwilligung >= 70 and koop >= 60:
            outcome_class = "bestaetigt"
            won = True
        else:
            outcome_class = "human_review"
            won = False
    # 6) Positiver Pfad: Bestaetigung erreicht.
    elif einwilligung >= 65 and koop >= 55:
        outcome_class = "bestaetigt"
        won = True
    else:
        outcome_class = "human_review"
        won = False

    if outcome_class not in OUTCOME_CLASSES:
        outcome_class = "human_review"

    # Pfad + Erfolg-/Verlust-Kanten
    _, raw_graph = _load_graph()
    path = _path_from_transcript(transcript)
    edge_ids = _path_edges(transcript, raw_graph)
    if won:
        success_edges = list(edge_ids)
        failure_edges = []
    else:
        success_edges = []
        failure_edges = list(edge_ids)

    autonomy = int(case_dict.get("autonomy_level", 0) or 0)
    mail_required = not (autonomy >= 3 and won)

    summary = (
        f"Outcome={outcome_class}, won={won}, einwand={einwand}, "
        f"ident={ident}, koop={koop}, einwilligung={einwilligung}, risiko={risiko}. "
        f"(Demo-Klassifikation, kein Rechtsrat.)"
    )

    return {
        "case_id": case_dict.get("case_id") or transcript.get("case_id"),
        "transcript_id": transcript.get("transcript_id"),
        "won": won,
        "outcome_class": outcome_class,
        "path": path,
        "success_edges": success_edges,
        "failure_edges": failure_edges,
        "mail_required": mail_required,
        "summary": summary,
    }


# ──────────────────────────── Nachfass-Mail ────────────────────────────


def _draft_mail(case_dict: dict, outcome_dict: dict) -> dict:
    """Ruft Modul F `draft_followup`; faellt sonst auf eine simple Vorlage zurueck."""
    if not outcome_dict.get("mail_required", True):
        # Autonomie >= 3 & won -> keine Mail noetig. Trotzdem leeres FollowupMail-Stub
        # zurueckgeben (kind beibehalten), damit der Kontrakt stabil bleibt.
        return {
            "case_id": case_dict.get("case_id"),
            "to": None,
            "subject": "",
            "body": "",
            "kind": "bestaetigung_erbitten",
        }
    if followup_mail is not None and hasattr(followup_mail, "draft_followup"):
        try:
            # Modul F erwartet (case, outcome) — bevorzugt Modelle, toleriert dicts.
            case_arg = _to_model("Case", case_dict)
            outcome_arg = _to_model("CallOutcome", outcome_dict)
            res = followup_mail.draft_followup(case_arg, outcome_arg)
            d = _as_dict(res)
            if d:
                d.setdefault("case_id", case_dict.get("case_id"))
                d.setdefault("kind", "bestaetigung_erbitten")
                return d
        except Exception:
            pass
    return _fallback_mail(case_dict, outcome_dict)


def _to_model(name: str, data: dict):
    """Validiert ein dict optional gegen models.<name>; sonst rohes dict."""
    if _models is None or not isinstance(data, dict):
        return data
    cls = getattr(_models, name, None)
    if cls is None:
        return data
    try:
        return cls(**data)
    except Exception:
        return data


def _fallback_mail(case_dict: dict, outcome_dict: dict) -> dict:
    """Deterministische Mail-Vorlage (kein LLM), falls Modul F fehlt."""
    oc = outcome_dict.get("outcome_class", "")
    case_id = case_dict.get("case_id", "")
    subject = f"Bestaetigung Lieferantenwechsel — Vorgang {case_id}"
    intro = (
        "Sehr geehrte Damen und Herren,\n\n"
        "im Nachgang zu unserem heutigen Telefonat im Auftrag unseres wechselwilligen "
        "Kunden bitten wir um schriftliche Bestaetigung des besprochenen Sachverhalts.\n\n"
    )
    if oc == "vollmacht_verlangt":
        body = intro + (
            "Auf Ihren Wunsch hin reichen wir die Vollmacht in Textform nach und bitten "
            "anschliessend um Bestaetigung der Identifikation der Marktlokation.\n\n"
        )
    elif oc == "nur_schriftlich":
        body = intro + (
            "Wie gewuenscht fassen wir den Vorgang schriftlich zusammen und bitten um "
            "Ihre schriftliche Rueckmeldung.\n\n"
        )
    elif oc == "bestaetigt":
        body = intro + (
            "Vielen Dank fuer die telefonische Zusage. Wir bitten um eine kurze schriftliche "
            "Bestaetigung zur Dokumentation des Vorgangs.\n\n"
        )
    else:
        body = intro + (
            "Wir bitten um eine schriftliche Rueckmeldung zum weiteren Vorgehen.\n\n"
        )
    body += (
        "Hinweis: Diese Anfrage wurde durch einen KI-Sprachassistenten unterstuetzt "
        "(Offenlegung gemaess geltender Vorgaben). Inhaltliche Aussagen dienen der "
        "Vorgangsbearbeitung und stellen keinen Rechtsrat dar.\n\n"
        "Mit freundlichen Gruessen\nVoltVoice"
    )
    return {
        "case_id": case_id or None,
        "to": None,
        "subject": subject,
        "body": body,
        "kind": "bestaetigung_erbitten",
    }


# ──────────────────────────── Persistenz Propagations ────────────────────────────


def _save_propagation_events(transcript_id: str, events: list[dict]) -> Optional[str]:
    if not transcript_id:
        return None
    try:
        os.makedirs(_PROP_DIR, exist_ok=True)
        path = os.path.join(_PROP_DIR, f"{transcript_id}.json")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(events, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return path
    except Exception:
        return None


def _load_propagation_events(transcript_id: str) -> Optional[list]:
    if not transcript_id:
        return None
    path = os.path.join(_PROP_DIR, f"{transcript_id}.json")
    try:
        if os.path.exists(path):
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        return None
    return None


# ──────────────────────────── Close-the-loop (Clearing-Calls) ────────────────────────────


def _close_the_loop(transcript: dict, case_dict: dict, score_dict: dict,
                    outcome_dict: dict) -> dict:
    """Reichert das Outcome um Clearing-Call-Felder an und FUEHRT die Folgeaktion aus.

    Schritte:
      (1) outcome_extractor.extract_outcome -> diagnosis/next_step/plain_note/
          next_action/vorgangsnummer/corrected_malo/extracted in outcome_dict mergen.
      (2) next_action ausfuehren:
            write_malo / resubmit_registration -> Case.malo_id = corrected_malo
            email_customer / create_new_anlage  -> email_agent.trigger_email(...)
            log_and_wait                        -> Vorgangsnummer in Case-Notes notieren
      (3) Mutationen am Case zurueckgeben, damit der Aufrufer sie persistiert.

    Robust: fehlt das CLOSELOOP-Modul, bleibt outcome_dict unveraendert und es
    werden keine Mutationen erzeugt (kein Crash). Rueckgabe:
        {"case_updates": {...}, "email": <trigger_email-result|None>}
    """
    case_updates: dict = {}
    email_result = None

    if outcome_extractor is None or not hasattr(outcome_extractor, "extract_outcome"):
        return {"case_updates": case_updates, "email": email_result}

    # (1) Extraktion (deterministisch ohne Key, sonst LLM — crasht nie).
    try:
        extracted = outcome_extractor.extract_outcome(transcript, case_dict, score_dict)
    except Exception:
        extracted = {}

    if isinstance(extracted, dict) and extracted:
        for field in ("diagnosis", "next_step", "plain_note", "next_action",
                      "vorgangsnummer", "corrected_malo", "extracted"):
            if field in extracted:
                outcome_dict[field] = extracted[field]

    next_action = (outcome_dict.get("next_action") or "none").strip().lower()
    vorgangsnummer = outcome_dict.get("vorgangsnummer")
    corrected_malo = outcome_dict.get("corrected_malo")

    # (1b) outcome_class fuer CLEARING-Calls aus next_action ableiten (der Extraktor
    #      hat das Fehlerbild bereits robust erkannt). Altlieferanten-Szenarien bleiben
    #      bei der Klassifikation aus _classify_outcome (kein Override).
    scenario = (transcript.get("scenario") or "").lower()
    ctype = (case_dict.get("type") or "").lower()
    is_clearing = (
        ctype in ("netzanmeldung", "maluident_fallback")
        or any(k in scenario for k in (
            "bounced", "marktlokation", "silent", "aperak", "wrong_malo",
            "malo", "maluident", "messy", "eskal", "netzanmeld",
        ))
    ) and not scenario.startswith("altlieferant")
    if is_clearing:
        status = (outcome_dict.get("extracted") or {}).get("status")
        if next_action in ("create_new_anlage", "email_customer"):
            outcome_dict["outcome_class"], outcome_dict["won"] = "diagnose_neue_anlage", True
        elif next_action in ("write_malo", "resubmit_registration"):
            outcome_dict["outcome_class"], outcome_dict["won"] = "malo_korrigiert", True
        elif next_action == "log_and_wait":
            if status == "eskaliert_warten" or "messy" in scenario or "eskal" in scenario:
                outcome_dict["outcome_class"], outcome_dict["won"] = "eskaliert_warten", False
            elif vorgangsnummer:
                outcome_dict["outcome_class"], outcome_dict["won"] = "in_bearbeitung_vorgangsnummer", True
            else:
                outcome_dict["outcome_class"], outcome_dict["won"] = "ergebnisoffen", False
        # Erfolg/Verlust-Kanten + Mail-Pflicht an das ggf. geaenderte `won` angleichen.
        if outcome_dict["outcome_class"] not in OUTCOME_CLASSES:
            outcome_dict["outcome_class"] = "ergebnisoffen"
        edge_ids = list(outcome_dict.get("success_edges") or []) + list(outcome_dict.get("failure_edges") or [])
        if outcome_dict.get("won"):
            outcome_dict["success_edges"], outcome_dict["failure_edges"] = edge_ids, []
        else:
            outcome_dict["success_edges"], outcome_dict["failure_edges"] = [], edge_ids
        _aut = int(case_dict.get("autonomy_level", 0) or 0)
        outcome_dict["mail_required"] = not (_aut >= 3 and outcome_dict.get("won"))

    # (2) next_action ausfuehren.
    if next_action in ("write_malo", "resubmit_registration") and corrected_malo:
        # Korrigierte MaLo ins Case schreiben (Datenebene-Korrektur).
        case_updates["malo_id"] = corrected_malo
        outcome_dict["corrected_malo"] = corrected_malo

    if next_action in ("email_customer", "create_new_anlage"):
        # Kunden-/Folge-Mail anstossen (Stub, kein echter Versand).
        if email_agent is not None and hasattr(email_agent, "trigger_email"):
            try:
                email_result = email_agent.trigger_email(case_dict, outcome_dict)
            except Exception:
                email_result = None

    if next_action == "log_and_wait":
        # Vorgangsnummer / Sachstand am Case notieren.
        note_bits = []
        if vorgangsnummer:
            note_bits.append(f"Vorgangsnummer {vorgangsnummer} notiert (warten auf Rueckmeldung).")
        elif outcome_dict.get("plain_note"):
            note_bits.append(outcome_dict["plain_note"])
        if note_bits:
            existing = (case_dict.get("notes") or "").strip()
            new_note = " ".join(note_bits)
            case_updates["notes"] = (existing + ("\n" if existing else "") + new_note).strip()

    return {"case_updates": case_updates, "email": email_result}


# ──────────────────────────── Oeffentliche API ────────────────────────────


def run_case(transcript: dict, case: Optional[dict] = None) -> dict:
    """Exerziert EIN Transkript durch die volle Pipeline.

    Schritte:
      (1) Scoring (Modul D, sonst Heuristik).
      (2) Strategie-Replay: Turn-fuer-Turn `propagate` -> propagation_events.
      (3) Outcome-Klassifikation -> CallOutcome.
      (4) Nachfass-Mail (Modul F, sonst Vorlage).
      (5) Persistenz: Outcome via store.save_outcome, Events nach data/propagations/<id>.json.

    Rueckgabe: {score, path, outcome, mail, propagation_events} (alles als dicts).
    """
    transcript = _as_dict(transcript)
    case_dict = _as_dict(case) if case is not None else {}
    transcript_id = transcript.get("transcript_id")

    # (1) Scoring
    score_dict = _score(transcript)

    # (2) Strategie-Replay
    events = _build_propagation_events(transcript, score_dict)

    # (3) Outcome (Klassifikation)
    outcome_dict = _classify_outcome(transcript, score_dict, case_dict, events)

    # (3b) Close-the-loop (Clearing-Calls): Outcome um diagnosis/next_step/
    #      plain_note/next_action/vorgangsnummer/corrected_malo/extracted
    #      anreichern UND next_action ausfuehren (write_malo -> Case.malo_id,
    #      email_* -> email_agent, log_and_wait -> Vorgangsnummer in Notes).
    loop = _close_the_loop(transcript, case_dict, score_dict, outcome_dict)
    case_updates = loop.get("case_updates") or {}
    email_result = loop.get("email")
    if case_updates:
        # Mutationen sofort lokal anwenden, damit Mail-Entwurf + Rueckgabe sie sehen.
        case_dict.update(case_updates)

    # (4) Mail (Nachfass/Bestaetigung — zweite Produktlinie, bleibt erhalten)
    mail_dict = _draft_mail(case_dict, outcome_dict)

    # (5) Persistenz: Outcome speichern, ggf. Case-Mutationen aus next_action sichern.
    if store is not None and hasattr(store, "save_outcome"):
        try:
            store.save_outcome(_to_model("CallOutcome", outcome_dict) if CallOutcome else outcome_dict)
        except Exception:
            try:
                store.save_outcome(outcome_dict)
            except Exception:
                pass
    # Case-Mutationen (z.B. korrigierte MaLo, Vorgangsnummer-Notiz) persistieren,
    # sofern wir einen identifizierbaren Case haben.
    if case_updates and store is not None and hasattr(store, "save_case") \
            and case_dict.get("case_id"):
        try:
            store.save_case(_to_model("Case", case_dict) if getattr(_models, "Case", None) else case_dict)
        except Exception:
            try:
                store.save_case(case_dict)
            except Exception:
                pass
    _save_propagation_events(transcript_id, events)

    return {
        "score": score_dict,
        "path": outcome_dict.get("path", []),
        "outcome": outcome_dict,
        "mail": mail_dict,
        "propagation_events": events,
        # Close-the-loop-Artefakte (fuer Router/Frontend/Demo).
        "email": email_result,
        "case_updates": case_updates,
    }


def run_all() -> dict:
    """Laeuft ueber alle Transkripte (store.list_transcripts), exerziert jedes und
    aktualisiert den zugehoerigen Case (status/score/outcome/followup_mail).

    Rueckgabe: Sammel-Report {ok, processed, results:[...], by_outcome:{...}}.
    """
    if store is None or not hasattr(store, "list_transcripts"):
        return {"ok": False, "processed": 0, "results": [], "error": "store nicht verfuegbar"}

    try:
        tids = store.list_transcripts()
    except Exception:
        tids = []

    # Index transcript_id -> case (ueber case.transcript_id), Rest matcht nichts.
    cases_by_tid: dict[str, dict] = {}
    try:
        for c in store.get_cases():
            tid = c.get("transcript_id")
            if tid:
                cases_by_tid[tid] = c
    except Exception:
        pass

    results: list[dict] = []
    by_outcome: dict[str, int] = {}

    for tid in tids:
        try:
            transcript = store.get_transcript(tid)
        except Exception:
            transcript = None
        if transcript is None:
            continue

        # Case: per transcript_id, sonst per transcript.case_id, sonst None.
        case_dict = cases_by_tid.get(tid)
        if case_dict is None:
            cid = transcript.get("case_id")
            if cid and hasattr(store, "get_case"):
                try:
                    case_dict = store.get_case(cid)
                except Exception:
                    case_dict = None

        res = run_case(transcript, case_dict)
        outcome = res["outcome"]
        oc = outcome.get("outcome_class", "")
        by_outcome[oc] = by_outcome.get(oc, 0) + 1

        # Case aktualisieren (falls vorhanden).
        if case_dict is not None:
            updated = dict(case_dict)
            # Close-the-loop-Mutationen (korrigierte MaLo, Vorgangsnummer-Notiz)
            # uebernehmen, die run_case schon ermittelt hat.
            cu = res.get("case_updates") or {}
            if cu:
                updated.update(cu)
            updated["score"] = res["score"]
            updated["outcome"] = outcome
            updated["followup_mail"] = res["mail"]
            updated["transcript_id"] = tid
            updated["status"] = _status_for_outcome(oc, updated.get("status"))
            if hasattr(store, "save_case"):
                try:
                    store.save_case(_to_model("Case", updated) if getattr(_models, "Case", None) else updated)
                except Exception:
                    try:
                        store.save_case(updated)
                    except Exception:
                        pass

        results.append({
            "transcript_id": tid,
            "case_id": outcome.get("case_id"),
            "outcome_class": oc,
            "won": outcome.get("won", False),
            "mail_required": outcome.get("mail_required", True),
        })

    return {
        "ok": True,
        "processed": len(results),
        "results": results,
        "by_outcome": by_outcome,
    }


def _status_for_outcome(outcome_class: str, current: Optional[str]) -> str:
    """Mappt outcome_class auf einen CaseStatus-Wert (String). Demo-Heuristik."""
    mapping = {
        "bestaetigt": "bestaetigt",
        "identifikation_gescheitert": "human_review",
        "abgelehnt": "abgebrochen",
        "vollmacht_verlangt": "human_review",
        "nur_schriftlich": "human_review",
        "human_review": "human_review",
    }
    return mapping.get(outcome_class, current or "in_arbeit")


def replay_events(transcript_id: str) -> list:
    """Liefert die gespeicherten propagation_events fuer ein Transkript.

    Sind keine gespeichert, werden sie frisch berechnet (Score + Replay) und
    zurueckgegeben. Robust: fehlt das Transkript -> leere Liste.
    """
    cached = _load_propagation_events(transcript_id)
    if cached is not None:
        return cached

    transcript = None
    if store is not None and hasattr(store, "get_transcript"):
        try:
            transcript = store.get_transcript(transcript_id)
        except Exception:
            transcript = None
    if transcript is None:
        return []

    score_dict = _score(transcript)
    events = _build_propagation_events(transcript, score_dict)
    _save_propagation_events(transcript_id, events)
    return events
