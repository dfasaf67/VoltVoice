"""VoltVoice — Modul CORPUS: Muster-/Lern-Router (B39-B43).

Endpoints unter Prefix ``/api``:

* ``GET  /api/patterns``          — geclusterte Muster + Knackpunkte + Counts (aus data/).
* ``POST /api/patterns/mine``     — fuehrt pattern_mining.run() aus, gibt Summary zurueck.
* ``GET  /api/patterns/staging``  — Graph-Wachstums-Vorschlaege (neue States/Moves +
                                    geflaggte Knackpunkt-Kanten; Staging, kein Auto-Write).

Defensiver Import: fehlt pattern_mining oder der Store, antworten die Endpoints mit
HTTP 503 statt zu crashen. Lese-Endpoints lesen die vom letzten Lauf erzeugten
data/*.json-Dateien (patterns.json, clusters.json, pattern_staging.json).
"""
from __future__ import annotations

import hashlib
import re
import time
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

# ──────────────────────────── Store (Datenzugriff) ────────────────────────────
try:  # pragma: no cover - umgebungsabhaengig
    from engine import store as _store  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.engine import store as _store  # type: ignore
    except Exception:
        _store = None  # type: ignore

# ──────────────────────────── Mining-Modul (defensiv) ────────────────────────────
try:  # pragma: no cover
    from pipeline import pattern_mining as _mining  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.pipeline import pattern_mining as _mining  # type: ignore
    except Exception:
        _mining = None  # type: ignore

# ──────────────────────────── Weight-Trainer (Modul I, defensiv) ────────────────────
# Schliesst den Lern-Kreis: nach dem Mining aktualisiert train() die alpha/beta-Gewichte
# der Strategie-Graph-Kanten aus den Outcomes (echte Engine, kein LLM). Fehlt das Modul,
# bleibt der Lern-Endpoint funktionsfaehig (trained=false).
try:  # pragma: no cover
    from pipeline import weight_trainer as _trainer  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.pipeline import weight_trainer as _trainer  # type: ignore
    except Exception:
        _trainer = None  # type: ignore

# ──────────────────────────── Strategie-Graph-Engine (Modul C, defensiv) ────────────
# Fuer das leichtgewichtige Live-Outcome: Turns ueber die ECHTE Propagation
# (engine.strategy_graph.propagate) nachspielen -> success_edges/path/won ableiten.
try:  # pragma: no cover
    from engine import strategy_graph as _sg  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.engine import strategy_graph as _sg  # type: ignore
    except Exception:
        _sg = None  # type: ignore

# Scoring-Engine (Modul D) — deterministische Heuristik (kein Key) fuer das
# LiveSignal pro Gegenseiten-Turn.
try:  # pragma: no cover
    from engine import scoring as _scoring  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.engine import scoring as _scoring  # type: ignore
    except Exception:
        _scoring = None  # type: ignore


router = APIRouter(prefix="/api", tags=["patterns", "lernen"])


def _load(name: str, default):
    if _store is None:
        return default
    try:
        return _store.load_json(name, default=default)
    except Exception:
        return default


@router.get("/patterns")
def get_patterns():
    """Liefert die geclusterten Muster, Knackpunkte und Counts des letzten Laufs.

    Liest data/clusters.json + data/patterns.json. Vor dem ersten Lauf sind die
    Listen leer (Empty-State im Frontend), aber nie ein Fehler."""
    clusters_doc = _load("clusters", default={})
    patterns_doc = _load("patterns", default={})
    if not isinstance(clusters_doc, dict):
        clusters_doc = {}
    if not isinstance(patterns_doc, dict):
        patterns_doc = {}

    clusters = clusters_doc.get("clusters", []) or []
    knackpunkte = clusters_doc.get("knackpunkte", []) or []

    return {
        "clusters": clusters,
        "knackpunkte": knackpunkte,
        "counts": {
            "clusters": len(clusters),
            "knackpunkte": len(knackpunkte),
            "items": patterns_doc.get("count", clusters_doc.get("item_count", 0)),
            "transcripts": patterns_doc.get("transcripts", 0),
        },
        "used_llm": patterns_doc.get("used_llm", False),
        "llm_items": patterns_doc.get("llm_items", 0),
        "mined": bool(clusters) or patterns_doc.get("count", 0) > 0,
    }


@router.post("/patterns/mine")
def mine_patterns():
    """Stoesst einen vollen Mining-Lauf an (Extraktion -> Embedding -> Clustering
    -> Staging) und gibt die Summary zurueck. 503, wenn das Modul fehlt."""
    if _mining is None:
        raise HTTPException(status_code=503, detail="pattern_mining-Modul nicht verfuegbar")
    try:
        summary = _mining.run()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Mining fehlgeschlagen: {exc}")
    return summary


@router.post("/patterns/reset")
def reset_patterns():
    """Leert die geschuerften Muster fuer die Demo (Empty-State herstellen).

    Leert die geminte Lern-/Muster-/Induktions-Ebene: data/clusters.json,
    data/patterns.json, data/pattern_staging.json UND den induzierten Gesamtgraphen
    data/induced_graph.json. UNBERUEHRT bleiben (1) die ROHEN Transkripte
    (data/transcripts/) und (2) der funktionale Basis-Call-Flow-Graph
    data/strategy_graph.json, den engine.conversation_engine.next_turn nutzt — der
    Kern laeuft also weiter graph-getrieben. Danach zeigt /api/patterns den
    Empty-State und /api/patterns/graph den leeren induzierten Graphen, bis der
    naechste „Generieren"-Lauf (POST /api/patterns/mine) wieder befuellt.

    Delegiert an pipeline.pattern_mining.reset() (eine Wahrheit fuer die leeren
    Grunddokumente). Robust: jeder Fehler -> HTTP 200 mit ``ok: false`` (nie 500)."""
    # Bevorzugt die zentrale reset()-Logik im Mining-Modul (kennt auch induced_graph).
    if _mining is not None and callable(getattr(_mining, "reset", None)):
        try:
            return _mining.reset()
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": str(exc)}
    # Fallback ohne Mining-Modul: direkt ueber den Store leeren.
    if _store is None:
        return {"ok": False, "error": "Store nicht verfuegbar — kann nicht zuruecksetzen."}
    try:
        _store.save_json("clusters", {
            "clusters": [], "cluster_count": 0, "knackpunkte": [], "item_count": 0,
        })
        _store.save_json("patterns", {
            "items": [], "count": 0, "transcripts": 0, "used_llm": False, "llm_items": 0,
        })
        _store.save_json("pattern_staging", {
            "proposed_states": [], "knackpunkt_edges": [],
            "note": "Staging — kein Auto-Write in strategy_graph.json. Annehmen/Verwerfen manuell.",
        })
        _store.save_json("induced_graph", {
            "nodes": [], "edges": [],
            "meta": {"kind": "induced", "cluster_count": 0, "item_count": 0,
                     "note": "Induzierter Lern-Gesamtgraph — leer (Demo-Reset)."},
        })
        return {"ok": True, "cleared": ["clusters", "patterns", "pattern_staging", "induced_graph"]}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


@router.post("/demo/reset")
def demo_reset():
    """Alias zu POST /api/patterns/reset (Demo-Leer-Start der Lern-Ebene)."""
    return reset_patterns()


@router.get("/patterns/graph")
def get_induced_graph():
    """Liefert den INDUZIERTEN Strategie-Gesamtgraphen (Lern-Ebene), der beim Mining
    aus den echten Mustern waechst — getrennt vom funktionalen Basis-Call-Flow-Graphen
    (strategy_graph.json, engine.conversation_engine).

    Liest data/induced_graph.json. Vor dem ersten Mining (bzw. nach dem Demo-Reset)
    leer: ``{nodes:[], edges:[]}`` — Empty-State im Frontend, nie ein Fehler."""
    doc = _load("induced_graph", default={})
    if not isinstance(doc, dict):
        doc = {}
    nodes = doc.get("nodes", []) or []
    edges = doc.get("edges", []) or []
    return {
        "nodes": nodes,
        "edges": edges,
        "meta": doc.get("meta", {}),
        "counts": {"nodes": len(nodes), "edges": len(edges)},
        "induced": bool(nodes),
    }


@router.get("/transcripts/raw")
def get_raw_transcripts():
    """Liefert die ROHEN Demo-Gespraechstranskripte als Basisdatensatz.

    Quelle: data/transcripts/*.json (engine.store). Jeder Eintrag enthaelt die
    transcript_id, das Szenario und die vollstaendigen Turns (Rolle + Text), damit
    das Frontend kleine Kacheln + ein Volltext-Overlay rendern kann. Das ist der
    ECHTE Input, aus dem POST /api/patterns/mine die Muster schuerft.

    Robust: fehlt der Store -> leere Liste statt Fehler (Empty-State)."""
    if _store is None:
        return {"transcripts": [], "count": 0}
    try:
        raw = _store.get_all_transcripts() or []
    except Exception:
        raw = []
    out = []
    for t in raw:
        if not isinstance(t, dict):
            continue
        turns = []
        for turn in (t.get("turns") or []):
            if not isinstance(turn, dict):
                continue
            text = (turn.get("text") or "").strip()
            if not text:
                continue
            turns.append({
                "role": turn.get("role") or "",
                "text": text,
                "state_id": turn.get("state_id"),
                "move_type": turn.get("move_type"),
            })
        out.append({
            "transcript_id": t.get("transcript_id") or "",
            "scenario": t.get("scenario") or "",
            "turns": turns,
            "turn_count": len(turns),
        })
    out.sort(key=lambda x: str(x.get("transcript_id") or ""))
    return {"transcripts": out, "count": len(out)}


@router.get("/patterns/staging")
def get_staging():
    """Graph-Wachstums-Vorschlaege (Staging): neue States/Moves + Knackpunkt-Kanten.

    Liest data/pattern_staging.json. Kein Auto-Write in strategy_graph.json —
    Annehmen/Verwerfen passiert im Frontend (Anzeige)."""
    staging = _load("pattern_staging", default={})
    if not isinstance(staging, dict):
        staging = {}
    proposed = staging.get("proposed_states", []) or []
    edges = staging.get("knackpunkt_edges", []) or []
    return {
        "proposed_states": proposed,
        "knackpunkt_edges": edges,
        "note": staging.get(
            "note",
            "Staging — kein Auto-Write in strategy_graph.json. Annehmen/Verwerfen manuell.",
        ),
        "counts": {
            "proposed_states": len(proposed),
            "knackpunkt_edges": len(edges),
        },
    }


# ──────────────────────────── Staging-Entscheidung (ECHT) ────────────────────────────


class AcceptRequest(BaseModel):
    """Body fuer POST /api/patterns/accept.

    Ein Staging-Vorschlag wird ECHT in den Strategie-Graphen uebernommen.
    Zwei Formen (beide tolerant, Felder optional):

    * proposed_state: ``suggested_state_id`` (+ optional ``suggested_move``) ->
      neuer Knoten (falls id neu) und optional eine Kante zu diesem Knoten.
    * knackpunkt_edge: ``source_state`` + ``target_state`` (oder ``einwand_typ`` +
      ``suggested_move``) -> neue Kante mit moderaten alpha/beta.

    ``cluster_id``/``id`` identifizieren den zu entfernenden Staging-Eintrag.
    """

    # Identifikation des Staging-Eintrags (zum Entfernen)
    id: Optional[str] = None
    cluster_id: Optional[str] = None
    kind: Optional[str] = None  # 'state' | 'edge' (optional, hilft beim Entfernen)

    # proposed_state
    suggested_state_id: Optional[str] = None
    suggested_move: Optional[str] = None
    label: Optional[str] = None

    # knackpunkt_edge
    source_state: Optional[str] = None
    target_state: Optional[str] = None
    einwand_typ: Optional[str] = None

    class Config:
        extra = "allow"


class RejectRequest(BaseModel):
    """Body fuer POST /api/patterns/reject — entfernt einen Staging-Vorschlag."""

    id: Optional[str] = None
    suggested_state_id: Optional[str] = None
    cluster_id: Optional[str] = None
    kind: Optional[str] = None

    class Config:
        extra = "allow"


def _slugify_id(text: str, fallback: str) -> str:
    """Macht aus freiem Text eine graphtaugliche Knoten-/Kanten-id."""
    s = (text or "").strip().upper()
    s = re.sub(r"[^A-Z0-9]+", "_", s)
    s = re.sub(r"_+", "_", s).strip("_")
    return s or fallback


def _matches_proposal(entry: dict, req) -> bool:
    """True, wenn ein Staging-Eintrag dem Request entspricht (zum Entfernen)."""
    if not isinstance(entry, dict):
        return False
    rid = (getattr(req, "id", None) or "").strip() if getattr(req, "id", None) else None
    if rid:
        if entry.get("suggested_state_id") == rid or entry.get("cluster_id") == rid:
            return True
    cid = getattr(req, "cluster_id", None)
    sid = getattr(req, "suggested_state_id", None)
    move = getattr(req, "suggested_move", None)
    # cluster_id allein ist nicht eindeutig (state+edge teilen ihn) — kind beruecksichtigen.
    if cid and entry.get("cluster_id") == cid:
        # Wenn ein suggested_state_id/move gegeben ist, muss es passen.
        if sid and entry.get("suggested_state_id") != sid:
            return False
        if move and entry.get("suggested_move") != move:
            return False
        return True
    if sid and entry.get("suggested_state_id") == sid:
        return True
    return False


def _remove_from_staging(req) -> bool:
    """Entfernt den passenden Vorschlag aus pattern_staging.json. True, wenn entfernt."""
    if _store is None:
        return False
    staging = _load("pattern_staging", default={})
    if not isinstance(staging, dict):
        return False
    # kind grenzt ein, in welcher Liste gesucht wird (state vs. edge teilen cluster_id).
    kind = (getattr(req, "kind", None) or "").strip().lower() or None
    target_keys = ("proposed_states", "knackpunkt_edges")
    if kind == "state":
        target_keys = ("proposed_states",)
    elif kind == "edge":
        target_keys = ("knackpunkt_edges",)
    removed = False
    for key in target_keys:
        lst = staging.get(key)
        if not isinstance(lst, list):
            continue
        kept = []
        for entry in lst:
            if not removed and _matches_proposal(entry, req):
                removed = True
                continue
            kept.append(entry)
        staging[key] = kept
    if removed:
        counts = staging.get("counts")
        if isinstance(counts, dict):
            counts["proposed_states"] = len(staging.get("proposed_states", []))
            counts["knackpunkt_edges"] = len(staging.get("knackpunkt_edges", []))
        try:
            _store.save_json("pattern_staging", staging)
        except Exception:
            return False
    return removed


@router.post("/patterns/accept")
def accept_proposal(req: AcceptRequest) -> dict[str, Any]:
    """Uebernimmt einen Staging-Vorschlag ECHT in den Strategie-Graphen.

    Schreibt neuen Knoten und/oder neue Kante in strategy_graph.json (ueber den
    Store) und entfernt den Vorschlag aus pattern_staging.json.

    Robust: jeder Fehler -> HTTP 200 mit ``ok: false`` (nie 500).
    """
    try:
        if _store is None:
            return {"ok": False, "error": "Store nicht verfuegbar."}

        graph = _store.get_strategy_graph() or {"nodes": [], "edges": []}
        if not isinstance(graph, dict):
            graph = {"nodes": [], "edges": []}
        nodes = graph.get("nodes")
        edges = graph.get("edges")
        if not isinstance(nodes, list):
            nodes = []
        if not isinstance(edges, list):
            edges = []

        existing_node_ids = {n.get("id") for n in nodes if isinstance(n, dict)}
        existing_edge_ids = {e.get("id") for e in edges if isinstance(e, dict)}

        added_node = None
        added_edge = None

        # ── 1) Knoten (proposed_state) ──
        new_node_id = None
        if req.suggested_state_id:
            new_node_id = req.suggested_state_id.strip()
            if new_node_id and new_node_id not in existing_node_ids:
                label = (req.label or req.suggested_move or new_node_id).strip()
                node = {
                    "id": new_node_id,
                    "label": label or new_node_id,
                    "type": "state",
                    "lifecycle": "alive",
                }
                nodes.append(node)
                existing_node_ids.add(new_node_id)
                added_node = node

        # ── 2) Kante ──
        # Quelle/Ziel bestimmen: explizit > abgeleitet vom proposed_state.
        source = (req.source_state or "").strip() or None
        target = (req.target_state or "").strip() or None
        if target is None and new_node_id:
            target = new_node_id

        # Knackpunkt-Edge ohne expliziten/proposed Zielknoten: Ziel aus dem Move
        # synthetisieren (Knoten anlegen, falls neu), damit die Kante endet.
        if target is None and (req.suggested_move or req.einwand_typ):
            move_label = (req.suggested_move or req.label or "").strip()
            synth_id = _slugify_id(
                move_label or req.einwand_typ or "", "LERN_MUSTER"
            )[:48]
            synth_id = "MUSTER_" + synth_id if not synth_id.startswith("MUSTER_") else synth_id
            target = synth_id
            if synth_id not in existing_node_ids:
                node = {
                    "id": synth_id,
                    "label": move_label or req.einwand_typ or synth_id,
                    "type": "state",
                    "lifecycle": "alive",
                }
                nodes.append(node)
                existing_node_ids.add(synth_id)
                added_node = node

        # Falls keine explizite Quelle: an einen vorhandenen Einstiegsknoten haengen.
        if source is None and target is not None:
            # Erste vorhandene Node als pragmatische Quelle (Graph bleibt verbunden).
            for n in nodes:
                if isinstance(n, dict) and n.get("id") and n.get("id") != target:
                    source = n.get("id")
                    break

        want_edge = bool(target and source)
        # Knackpunkt-Edge ohne proposed_state-Knoten: nur source+target gegeben.
        if want_edge:
            # eindeutige Kanten-id finden
            base_eid = "E" + _slugify_id(f"{source}_{target}", "NEW")[:40]
            eid = base_eid
            i = 1
            while eid in existing_edge_ids:
                eid = f"{base_eid}_{i}"
                i += 1
            move_label = (req.suggested_move or req.label or "").strip()
            move_type = _slugify_id(move_label or req.einwand_typ or "lern_move", "lern_move").lower()
            edge = {
                "id": eid,
                "source": source,
                "target": target,
                "type": "move",
                "move_type": move_type,
                "label": move_label,
                "alpha": 2.0,
                "beta": 2.0,
                "min_time_s": 0,
                "required_intent": req.einwand_typ or "",
                "max_uses_per_call": 99,
                "lifecycle": "alive",
                "origin": "lernen",
            }
            edges.append(edge)
            existing_edge_ids.add(eid)
            added_edge = edge

        graph["nodes"] = nodes
        graph["edges"] = edges

        if added_node is None and added_edge is None:
            return {
                "ok": False,
                "error": "Kein uebernehmbarer Knoten/keine Kante im Vorschlag.",
                "nodes_total": len(nodes),
                "edges_total": len(edges),
            }

        _store.save_strategy_graph(graph)

        # Vorschlag aus dem Staging entfernen (best effort, kein Fehler wenn nicht gefunden).
        try:
            _remove_from_staging(req)
        except Exception:
            pass

        return {
            "ok": True,
            "added_node": added_node,
            "added_edge": added_edge,
            "nodes_total": len(nodes),
            "edges_total": len(edges),
        }
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


@router.post("/patterns/reject")
def reject_proposal(req: RejectRequest) -> dict[str, Any]:
    """Verwirft einen Staging-Vorschlag: entfernt ihn aus pattern_staging.json.

    Robust: jeder Fehler -> HTTP 200 mit ``ok: false`` (nie 500)."""
    try:
        if _store is None:
            return {"ok": False, "removed": False, "error": "Store nicht verfuegbar."}
        removed = _remove_from_staging(req)
        return {"ok": True, "removed": bool(removed)}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "removed": False, "error": str(exc)}


# ──────────────────────────── Live-Lernen (B43) ────────────────────────────


class _Turn(BaseModel):
    role: str
    text: str = ""


class LearnRequest(BaseModel):
    """Body fuer POST /api/patterns/learn.

    * ``turns`` gegeben (echter Live-Anruf): Transkript wird neu gespeichert.
    * sonst ``transcript_id`` (Sim/Showcase, schon im Store): nur neu mahlen.
    * ohne beides: einfach den ganzen Korpus neu mahlen.
    """

    transcript_id: Optional[str] = None
    turns: Optional[list[_Turn]] = None
    scenario: Optional[str] = None


def _corpus_size() -> int:
    """Anzahl gespeicherter Transkripte im Korpus (tolerant)."""
    if _store is None:
        return 0
    try:
        return len(_store.list_transcripts())
    except Exception:
        return 0


def _gen_transcript_id(turns: list[dict], scenario: str) -> str:
    """Stabile, eindeutige id fuer ein Live-Transkript: 'live_<scenario>_<hash><zaehler>'."""
    base = "".join((t.get("text") or "") for t in turns)
    short = hashlib.sha1(base.encode("utf-8")).hexdigest()[:8] if base else "leer"
    stamp = int(time.time() * 1000)
    scen = "".join(c for c in (scenario or "live") if c.isalnum() or c == "_") or "live"
    return f"live_{scen}_{short}{stamp}"


# ──────────────────────────── Live-Outcome ableiten (ECHTE Engine) ────────────────────

# Terminal-Knoten des Strategie-Graphen: Erfolg vs. Misserfolg (siehe strategy_graph.json,
# type="terminal"). Bestimmt won/outcome_class fuer das Live-Outcome.
_SUCCESS_TERMINALS = {"ABSCHLUSS_ERFOLG"}
_FAILURE_TERMINALS = {"ESKALATION_MENSCH", "ABBRUCH"}
# Startzustand des Live-Replays (Graph-Wurzel, vgl. Propagations-Files).
_REPLAY_START_STATE = "IVR_MENU"


def _live_signal_for(text: str, time_s: float):
    """Leitet ein ``LiveSignal`` aus einem Gegenseiten-Text ab — ueber die ECHTE
    Engine (scoring._heuristic_score + signal_from_score), deterministisch und ohne
    LLM/Key. Faellt das Scoring aus, wird None zurueckgegeben (Schritt uebersprungen)."""
    if _scoring is None:
        return None
    try:
        mini = {"transcript_id": "live_probe", "turns": [{"role": "counterpart", "text": text}]}
        score = _scoring._heuristic_score(_scoring._coerce_transcript(mini))  # type: ignore[attr-defined]
        return _scoring.signal_from_score(score, time_in_call_s=time_s, last_intent="")
    except Exception:
        return None


def _derive_live_outcome(transcript: dict) -> Optional[dict]:
    """Erzeugt ein leichtgewichtiges CallOutcome aus einem Live-Transkript ueber die
    ECHTE Propagation (engine.strategy_graph.propagate). Keine neue Heuristik:

    * Pro Gegenseiten-Turn ein LiveSignal (Modul D, heuristisch) -> propagate()
      liefert die naechste Kante (edge_id/move_type/to_state).
    * Gesammelt: ``path`` (move_types), ``success_edges`` (edge_ids), Endzustand.
    * ``won`` = Endzustand ist ein Erfolgs-Terminal (ABSCHLUSS_ERFOLG).

    Gibt das Outcome-dict zurueck (oder None, wenn Engine/Graph fehlt). So bekommt der
    weight_trainer ein echtes Signal aus dem Live-Verlauf, ohne Parallellogik.
    """
    if _sg is None or _store is None:
        return None
    try:
        graph = _sg.load_graph_from_json(_store.get_strategy_graph())
    except Exception:
        return None
    if graph is None:
        return None

    start = _REPLAY_START_STATE
    if graph.get_state(start) is None:
        # Fallback: erster Knoten des Graphen.
        try:
            start = next(iter(graph.states.keys()))
        except Exception:
            return None

    turns = transcript.get("turns", []) or []
    state_id = start
    path: list[str] = []
    success_edges: list[str] = []
    uses: dict[str, int] = {}
    t = 0.0

    for turn in turns:
        role = str(turn.get("role") or "").lower()
        # Nur Gegenseiten-Aeusserungen treiben die Propagation (Agent reagiert darauf).
        if role in ("agent", "ai", "system"):
            continue
        t += 8.0
        signal = _live_signal_for(str(turn.get("text") or ""), t)
        if signal is None:
            continue
        try:
            move = _sg.propagate(graph, state_id, signal, uses)
        except Exception:
            move = None
        if move is None:
            continue
        if move.move_type:
            path.append(move.move_type)
            uses[move.move_type] = uses.get(move.move_type, 0) + 1
        if move.edge_id:
            success_edges.append(move.edge_id)
        if move.to_state:
            state_id = move.to_state
        # Terminal erreicht -> Replay endet.
        if state_id in _SUCCESS_TERMINALS or state_id in _FAILURE_TERMINALS:
            break

    if not path and not success_edges:
        return None

    won = state_id in _SUCCESS_TERMINALS
    if state_id in _SUCCESS_TERMINALS:
        outcome_class = "bestaetigt"
    elif state_id in _FAILURE_TERMINALS:
        outcome_class = "eskaliert" if state_id == "ESKALATION_MENSCH" else "abgebrochen"
    else:
        outcome_class = "offen"

    return {
        "transcript_id": transcript.get("transcript_id"),
        "case_id": transcript.get("case_id"),
        "won": won,
        "outcome_class": outcome_class,
        "path": path,
        # Erfolgs-/Verlust-Zuordnung: bei Erfolg zaehlen die durchlaufenen Kanten als
        # success_edges (alpha+), sonst als failure_edges (beta+).
        "success_edges": success_edges if won else [],
        "failure_edges": [] if won else success_edges,
        "mail_required": won,
        "summary": (
            f"Live-Outcome (abgeleitet): Endzustand={state_id}, won={won}, "
            f"{len(path)} Zuege. (Heuristik aus echtem Strategie-Graph, kein Rechtsrat.)"
        ),
        "diagnosis": "",
        "next_step": "",
        "plain_note": "",
        "next_action": "none",
        "meta": {"source": "live_call", "derived": True},
    }


class TrainRequest(BaseModel):
    """Body fuer POST /api/train (optional).

    * ``base=True`` -> Basistraining: Profil-Reset auf neutrale Prior 2/2, danach
      NUR die Demo-Beispiele anwenden (= POST /api/train-base). Damit ist die
      Demo-Reihenfolge sauber: erst Basistraining, dann Strategie-Agenten auf dem
      trainierten Graphen.
    * sonst -> normaler Re-Train ueber ALLE gespeicherten Outcomes.
    """

    base: bool = False

    class Config:
        extra = "allow"


def _run_train(base: bool) -> dict[str, Any]:
    """Gemeinsame Trainer-Logik fuer /train und /train-base. Robust: nie 500."""
    try:
        if _trainer is None:
            return {"ok": False, "error": "weight_trainer-Modul nicht verfuegbar.",
                    "edges_updated": 0, "nodes_total": 0, "edges_total": 0,
                    "base_profile": base}
        if base:
            train_base = getattr(_trainer, "train_base", None)
            if not callable(train_base):
                return {"ok": False, "error": "train_base() im weight_trainer nicht verfuegbar.",
                        "edges_updated": 0, "nodes_total": 0, "edges_total": 0,
                        "base_profile": True}
            summary = train_base() or {}
        else:
            summary = _trainer.train() or {}

        nodes_total = 0
        try:
            graph = _store.get_strategy_graph() if _store is not None else {}
            nodes_total = len(graph.get("nodes", []) or []) if isinstance(graph, dict) else 0
        except Exception:
            nodes_total = 0

        result = {
            "ok": bool(summary.get("ok", False)),
            "edges_updated": int(summary.get("edges_updated", 0)),
            "nodes_total": nodes_total,
            "edges_total": int(summary.get("edges_total", 0)),
            "calls_processed": int(summary.get("calls_processed", 0)),
            "engine": summary.get("engine", ""),
            "base_profile": bool(summary.get("base_profile", base)),
        }
        if base:
            # Basistraining-spezifische Felder durchreichen (reproduzierbares Profil).
            result["edges_reset"] = int(summary.get("edges_reset", 0))
            result["demo_outcomes"] = int(summary.get("demo_outcomes", 0))
        return result
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc),
                "edges_updated": 0, "nodes_total": 0, "edges_total": 0,
                "base_profile": base}


@router.post("/train")
def retrain(req: Optional[TrainRequest] = None) -> dict[str, Any]:
    """Manueller Re-Train: aktualisiert die alpha/beta-Gewichte des Strategie-Graphen
    DIREKT aus den gespeicherten Outcomes (engine/weight_trainer.train()).

    Mit ``{"base": true}`` im Body laeuft stattdessen das Basistraining (Profil-Reset
    + nur Demo-Beispiele) — identisch zu POST /api/train-base. Ohne Body bleibt das
    bisherige Verhalten unveraendert.

    Antwort: ``{ok, edges_updated, nodes_total, edges_total}`` (+ ``base_profile``).
    Robust: jeder Fehler -> HTTP 200 mit ``ok: false`` (nie 500)."""
    base = bool(getattr(req, "base", False)) if req is not None else False
    return _run_train(base)


@router.post("/train-base")
def train_base_endpoint() -> dict[str, Any]:
    """Basistraining: erzeugt das reproduzierbare Grundpropagationsprofil.

    Setzt ALLE Kanten auf die neutrale Prior 2/2 zurueck und jagt danach NUR die
    ~30 kuratierten Demo-Beispiele durch das Bayes-Update (deterministisch, kein
    Zufall). So steht vor den Strategie-/Agent-Agenten ein sauber trainierter Graph.

    Antwort: ``{ok, edges_updated, base_profile: true, edges_reset, demo_outcomes,
    nodes_total, edges_total}``. Robust: jeder Fehler -> HTTP 200 mit ``ok: false``."""
    return _run_train(base=True)


@router.post("/patterns/learn")
def learn_from_call(req: LearnRequest) -> dict[str, Any]:
    """Lernt aus einem (Live-)Anruf: speichert ggf. das Transkript und mahlt den
    GESAMTEN Korpus neu. Pro Anruf waechst so der Lerngraph.

    Vertrag — Antwort:
        { ok, corpus_size, clusters, knackpunkte, new_states, learned_transcript_id }

    Robust: jeder Fehler -> HTTP 200 mit ``ok: false`` (nie 500), damit der
    LiveCall-Flow nicht abbricht.
    """
    learned_id: Optional[str] = None
    try:
        # ── 1) Transkript ablegen (nur wenn echte Turns geliefert wurden) ──
        if req.turns:
            if _store is None:
                return {
                    "ok": False,
                    "error": "Store nicht verfuegbar — Transkript kann nicht gespeichert werden.",
                    "corpus_size": _corpus_size(),
                    "clusters": 0,
                    "knackpunkte": 0,
                    "new_states": 0,
                    "learned_transcript_id": None,
                }
            turns = [
                {"role": t.role, "text": t.text}
                for t in req.turns
                if (t.text or "").strip()
            ]
            tid = (req.transcript_id or "").strip() or _gen_transcript_id(turns, req.scenario or "")
            transcript = {
                "transcript_id": tid,
                "scenario": req.scenario or "live_call",
                "turns": turns,
                "meta": {
                    "source": "live_call",
                    "live": True,
                    "captured_ts": time.time(),
                },
            }
            try:
                _store.save_transcript(transcript)
                learned_id = tid
            except Exception as exc:  # noqa: BLE001
                return {
                    "ok": False,
                    "error": f"Transkript konnte nicht gespeichert werden: {exc}",
                    "corpus_size": _corpus_size(),
                    "clusters": 0,
                    "knackpunkte": 0,
                    "new_states": 0,
                    "learned_transcript_id": None,
                }
            # Leichtgewichtiges Live-Outcome ableiten (echte Propagation) und
            # persistieren, damit der weight_trainer ein Signal aus diesem Anruf hat.
            try:
                live_outcome = _derive_live_outcome(transcript)
                if live_outcome:
                    _store.save_outcome(live_outcome)
            except Exception:
                # Outcome ist best-effort; der Lern-Flow darf nie daran scheitern.
                pass
        else:
            # Sim/Showcase: id schon im Store, oder gar nichts -> nur neu mahlen.
            learned_id = (req.transcript_id or "").strip() or None

        # ── 2) Korpus neu mahlen (ueber ALLE Transkripte) + persistieren ──
        if _mining is None:
            return {
                "ok": False,
                "error": "pattern_mining-Modul nicht verfuegbar.",
                "corpus_size": _corpus_size(),
                "clusters": 0,
                "knackpunkte": 0,
                "new_states": 0,
                "learned_transcript_id": learned_id,
            }

        summary = _mining.run() or {}

        # ── 3) Lern-Kreis SCHLIESSEN: alpha/beta-Update ueber die Outcomes ──
        # Nach dem Mining die Gewichte des Strategie-Graphen aus allen Outcomes
        # (inkl. dem soeben abgeleiteten Live-Outcome) aktualisieren. Fehlertolerant:
        # ein Trainer-Problem darf den Lern-Flow nie kippen (trained=false).
        trained = False
        weights_updated = 0
        if _trainer is not None:
            try:
                tr = _trainer.train() or {}
                trained = bool(tr.get("ok", False))
                weights_updated = int(tr.get("edges_updated", 0))
            except Exception:
                trained = False
                weights_updated = 0

        return {
            "ok": bool(summary.get("ok", True)),
            "corpus_size": int(summary.get("transcripts", _corpus_size())),
            "clusters": int(summary.get("clusters", 0)),
            "knackpunkte": int(summary.get("knackpunkte", 0)),
            "new_states": int(summary.get("proposed_states", 0)),
            "learned_transcript_id": learned_id,
            "explainer": summary.get("explainer", ""),
            "trained": trained,
            "weights_updated": weights_updated,
        }
    except Exception as exc:  # noqa: BLE001
        # Letzte Sicherung: nie 500, immer ein verwertbares ok:false zurueck.
        return {
            "ok": False,
            "error": str(exc),
            "corpus_size": _corpus_size(),
            "clusters": 0,
            "knackpunkte": 0,
            "new_states": 0,
            "learned_transcript_id": learned_id,
            "trained": False,
            "weights_updated": 0,
        }
