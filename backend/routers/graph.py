"""VoltVoice — Modul N: Graph-Router + Quellen.

Stellt die Viz- und Quellen-Endpoints unter dem Prefix ``/api`` bereit:

* ``GET  /api/graph/strategy``                  — Strategie-Graph im Viz-Kontrakt
                                                  (nodes/edges, je Kante ``weight``
                                                  = alpha/(alpha+beta) ergaenzt).
* ``GET  /api/graph/legal``                     — Rechts-Entscheidungsgraph (nodes/edges).
* ``GET  /api/graph/propagation/{tid}``         — Propagations-Replay eines Transkripts
                                                  als ``{nodes_visited, edges_traversed, steps}``.
* ``GET  /api/sources/bdew``                    — BDEW-Marktpartner.
* ``GET  /api/sources/malu``                    — MaLuIdent-Datensaetze.
* ``POST /api/sources/triangulate``             — deterministische Triangulation gegen Store-Daten.
* ``GET  /api/mako/glossary``                    — MaKo-Glossar (Term -> Klartext, CHEATSHEET).
* ``POST /api/mako/query``                       — MaKo-Wissensabfrage zu einem Fehlerbild/Case.
* ``GET  /api/graph/mako``                        — MaKo-Prozesswissen als Viz-Graph (nodes/edges).

Alle Endpoints sind robust: fehlende Daten/Module fuehren zu sauberen, leeren
Antworten oder klaren HTTP-Fehlern, nie zu einem Crash. Keine LLM-Aufrufe — dieser
Router ist rein deterministisch und laeuft auch ohne API-Keys voll funktionsfaehig.

Rechtsaussagen im Rechtsgraphen sind Demo-Niveau, kein Rechtsrat.
"""
from __future__ import annotations

from typing import Any, Optional

from fastapi import APIRouter, HTTPException

# ──────────────────────────── Store (Datenzugriff) ────────────────────────────
# Importpfade relativ zu backend/ (uvicorn-Lauf) mit Fallback auf Paket-Pfad.
try:  # pragma: no cover - umgebungsabhaengig
    from engine import store  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.engine import store  # type: ignore
    except Exception:
        store = None  # type: ignore

# ──────────────────────────── Engine-Module (lazy/tolerant) ────────────────────────────
try:  # Rechtsgraph (Modul B)
    from engine import legal_graph as _legal_graph  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.engine import legal_graph as _legal_graph  # type: ignore
    except Exception:
        _legal_graph = None  # type: ignore

try:  # Triangulation (Modul A)
    from engine import triangulation as _triangulation  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.engine import triangulation as _triangulation  # type: ignore
    except Exception:
        _triangulation = None  # type: ignore

try:  # MaKo-Prozesswissen (Modul MAKO) — defensiv, Modul kann (noch) fehlen
    from engine import mako_graph as _mako_graph  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.engine import mako_graph as _mako_graph  # type: ignore
    except Exception:
        _mako_graph = None  # type: ignore

# Geteilter Kontrakt fuer die Triangulations-Eingabe (Modul wird NICHT redefiniert).
try:
    from models import TriangulationInput  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.models import TriangulationInput  # type: ignore
    except Exception:
        TriangulationInput = None  # type: ignore


router = APIRouter(prefix="/api", tags=["graph", "sources"])


# ════════════════════════════ Hilfsfunktionen ════════════════════════════


def _edge_weight(edge: dict) -> Optional[float]:
    """Beta-Gewicht einer Kante: alpha/(alpha+beta). None wenn nicht ableitbar."""
    try:
        alpha = float(edge.get("alpha"))
        beta = float(edge.get("beta"))
    except (TypeError, ValueError):
        return None
    denom = alpha + beta
    if denom <= 0:
        return None
    return alpha / denom


def _ensure_graph_shape(g: Any) -> dict:
    """Garantiert ein {nodes:[...], edges:[...]}-dict, egal was hereinkommt."""
    if not isinstance(g, dict):
        return {"nodes": [], "edges": []}
    nodes = g.get("nodes")
    edges = g.get("edges")
    return {
        "nodes": list(nodes) if isinstance(nodes, list) else [],
        "edges": list(edges) if isinstance(edges, list) else [],
    }


# ──────────────────────────── Deterministisches Layered-Layout ────────────────────────────
# Positionen kommen AUS dem Backend (keine Frontend-Parallelstruktur): y = BFS-Tiefe
# von der Wurzel entlang der echten Kanten, x = gleichmaessige Verteilung in der Ebene
# (Hauptpfad mittig, Terminal-/Seitenknoten nach aussen). Neue Knoten (z.B. via /accept)
# bekommen automatisch eine Position, da rein aus der Topologie berechnet.

# Pixel-Konstanten. >=80px vertikal, damit Label-Boxen sich nicht ueberlappen.
_LAYOUT_X0 = 120          # linker Rand (Ebenen-Zentrum)
_LAYOUT_Y0 = 80           # oberer Rand (Wurzel-Ebene)
_LAYOUT_DX = 220          # horizontaler Abstand zwischen Knoten einer Ebene
_LAYOUT_DY = 140          # vertikaler Abstand zwischen Ebenen (>= 80px Pflicht)


def _root_nodes(node_ids: list[str], edges: list[dict]) -> list[str]:
    """Bestimmt deterministisch die Wurzel(n) fuer die BFS-Tiefe.

    Praeferenz: IVR_MENU, sonst BEGRUESSUNG. Fehlen beide, dienen alle Knoten ohne
    eingehende Kante als Wurzeln. Gibt es auch die nicht (reiner Zyklus), wird der
    id-kleinste Knoten genommen, damit das Layout deterministisch bleibt.
    """
    id_set = set(node_ids)
    for preferred in ("IVR_MENU", "BEGRUESSUNG"):
        if preferred in id_set:
            return [preferred]

    has_incoming: set[str] = set()
    for e in edges:
        tgt = e.get("target")
        if tgt is not None:
            has_incoming.add(str(tgt))
    roots = sorted(nid for nid in node_ids if nid not in has_incoming)
    if roots:
        return roots
    return [min(node_ids)] if node_ids else []


def _bfs_levels(node_ids: list[str], edges: list[dict]) -> dict[str, int]:
    """y-Ebene je Knoten = BFS-Tiefe von der/den Wurzel(n) entlang gerichteter Kanten.

    Erst-Besuch-Tiefe gewinnt (Zyklen wie WARTESCHLEIFE-Self-Loop oder
    DIAGNOSE<->NUMMER_RUECKLESEN terminieren so sauber). Nicht erreichbare Knoten
    werden unter die tiefste erreichte Ebene gehaengt, damit sie sichtbar bleiben.
    """
    # Adjazenz deterministisch aufbauen (Ziele je Quelle nach id sortiert).
    adj: dict[str, list[str]] = {nid: [] for nid in node_ids}
    for e in edges:
        src = e.get("source")
        tgt = e.get("target")
        if src is None or tgt is None:
            continue
        src, tgt = str(src), str(tgt)
        if src in adj and tgt in adj and tgt not in adj[src]:
            adj[src].append(tgt)
    for src in adj:
        adj[src].sort()

    level: dict[str, int] = {}
    from collections import deque

    roots = _root_nodes(node_ids, edges)
    queue: deque[str] = deque()
    for r in roots:
        level[r] = 0
        queue.append(r)

    while queue:
        cur = queue.popleft()
        for nxt in adj.get(cur, []):
            if nxt not in level:
                level[nxt] = level[cur] + 1
                queue.append(nxt)

    # Nicht erreichbare Knoten (isoliert/nur eingehend ohne Pfad von Wurzel) anhaengen.
    if level:
        fallback = max(level.values()) + 1
    else:
        fallback = 0
    for nid in node_ids:
        level.setdefault(nid, fallback)
    return level


def _is_side_node(nid: str, node_type: str, has_outgoing: set[str]) -> bool:
    """Terminal-/Seitenknoten: type 'terminal' ODER ohne ausgehende Kante."""
    if str(node_type) == "terminal":
        return True
    return nid not in has_outgoing


def _layout_positions(nodes: list[dict], edges: list[dict]) -> dict[str, tuple[int, int]]:
    """Berechnet deterministisch (x, y)-Pixelpositionen pro Knoten-id (Layered-Layout).

    y = Ebene per BFS-Tiefe von der Wurzel; x = gleichmaessige Verteilung innerhalb der
    Ebene. Hauptpfad-Knoten (mit ausgehender Kante, kein Terminal) liegen mittig,
    Terminal-/Seitenknoten werden nach aussen sortiert. Stabile Sortierung nach id.
    """
    node_ids = [str(n.get("id")) for n in nodes if isinstance(n, dict) and n.get("id") is not None]
    if not node_ids:
        return {}

    type_by_id: dict[str, str] = {}
    for n in nodes:
        if isinstance(n, dict) and n.get("id") is not None:
            type_by_id[str(n.get("id"))] = str(n.get("type") or "")

    has_outgoing: set[str] = set()
    for e in edges:
        src = e.get("source")
        if src is not None:
            has_outgoing.add(str(src))

    level = _bfs_levels(node_ids, edges)

    # Knoten je Ebene gruppieren.
    by_level: dict[int, list[str]] = {}
    for nid in node_ids:
        by_level.setdefault(level[nid], []).append(nid)

    positions: dict[str, tuple[int, int]] = {}
    for lvl in sorted(by_level):
        members = by_level[lvl]
        # Sortierschluessel: Hauptpfad zuerst (False<True bei is_side), dann stabil nach id.
        # So liegen Hauptpfad-Knoten in der Mitte, Seiten-/Terminalknoten aussen.
        def _sort_key(nid: str) -> tuple[int, str]:
            side = _is_side_node(nid, type_by_id.get(nid, ""), has_outgoing)
            return (1 if side else 0, nid)

        ordered = sorted(members, key=_sort_key)

        # Hauptpfad mittig, Seitenknoten nach aussen: wir ordnen so um, dass die
        # "wichtigsten" (Hauptpfad) zentral stehen und Seitenknoten alternierend
        # links/rechts nach aussen wandern.
        centered = _center_order(ordered)

        n = len(centered)
        # x mittig um _LAYOUT_X0 + (n-1)/2 * DX herum, gleichmaessig verteilt.
        for i, nid in enumerate(centered):
            x = int(_LAYOUT_X0 + i * _LAYOUT_DX)
            y = int(_LAYOUT_Y0 + lvl * _LAYOUT_DY)
            positions[nid] = (x, y)

    return positions


def _center_order(ordered: list[str]) -> list[str]:
    """Ordnet eine bereits priorisierte Liste (Hauptpfad zuerst) so um, dass die
    ersten (wichtigsten) Elemente mittig stehen und spaetere alternierend nach
    aussen (rechts/links) wandern.

    Beispiel ['A','B','C','D']  ->  ['C','A','B','D']  (A,B mittig, C/D aussen).
    Rein indexbasiert -> bijektiv, deterministisch, ohne Luecken.
    """
    n = len(ordered)
    if n <= 2:
        return list(ordered)
    slots: list[Optional[str]] = [None] * n
    mid = (n - 1) // 2
    # Zielindizes in Reihenfolge der Wichtigkeit: mid, mid+1, mid-1, mid+2, mid-2, ...
    targets: list[int] = [mid]
    step = 1
    while len(targets) < n:
        right = mid + step
        if right < n:
            targets.append(right)
        left = mid - step
        if left >= 0:
            targets.append(left)
        step += 1
    for item, idx in zip(ordered, targets):
        slots[idx] = item
    return [s for s in slots]  # keine Luecken: |targets| == n, Bijektion


# ════════════════════════════ Graph-Endpoints ════════════════════════════


@router.get("/graph/strategy")
def graph_strategy() -> dict:
    """Strategie-Graph im Viz-Kontrakt (nodes/edges).

    Ergaenzt je Kante ``weight`` = alpha/(alpha+beta) (Beta-Gewicht als
    Kanten-Opacity in der Viz). Vorhandene alpha/beta-Felder bleiben erhalten.
    """
    if store is None:
        return {"nodes": [], "edges": []}
    try:
        raw = store.get_strategy_graph()
    except Exception:
        raw = None
    graph = _ensure_graph_shape(raw)

    out_edges: list[dict] = []
    for edge in graph["edges"]:
        if not isinstance(edge, dict):
            continue
        e = dict(edge)
        w = _edge_weight(e)
        if w is not None:
            e["weight"] = w
        out_edges.append(e)

    # Positionen kommen AUS dem Backend: deterministisches Layered-Layout aus der
    # echten Topologie. Pro Knoten x,y (Pixel). Neue Knoten (z.B. via /accept) und der
    # DIAGNOSE-Knoten werden so automatisch mitplatziert. Bestehende Felder bleiben.
    valid_nodes = [n for n in graph["nodes"] if isinstance(n, dict)]
    positions = _layout_positions(valid_nodes, out_edges)
    out_nodes: list[dict] = []
    for node in graph["nodes"]:
        if not isinstance(node, dict):
            out_nodes.append(node)
            continue
        n = dict(node)
        pos = positions.get(str(n.get("id")))
        if pos is not None:
            n["x"], n["y"] = pos
        out_nodes.append(n)

    return {"nodes": out_nodes, "edges": out_edges}


@router.get("/graph/legal")
def graph_legal() -> dict:
    """Rechts-Entscheidungsgraph als {nodes, edges} (Demo-Niveau, kein Rechtsrat)."""
    if _legal_graph is None or not hasattr(_legal_graph, "legal_as_graph"):
        return {"nodes": [], "edges": []}
    try:
        return _ensure_graph_shape(_legal_graph.legal_as_graph())
    except Exception as exc:  # noqa: BLE001
        # Robust: kaputte Regeln -> leerer Graph statt 500.
        return {"nodes": [], "edges": [], "error": str(exc)}


def _propagation_from_pipeline(transcript_id: str) -> Optional[dict]:
    """Versucht, gespeicherte propagation_events ueber die Pipeline (Modul G/M)
    abzurufen. Fehlt das Modul oder die Funktion -> None (Fallback greift)."""
    pipeline = None
    for mod_name in ("pipeline.transcript_pipeline", "backend.pipeline.transcript_pipeline"):
        try:
            import importlib

            pipeline = importlib.import_module(mod_name)
            break
        except Exception:
            pipeline = None
    if pipeline is None:
        return None
    fn = getattr(pipeline, "replay_events", None)
    if not callable(fn):
        return None
    try:
        result = fn(transcript_id)
    except Exception:
        return None
    if not isinstance(result, dict):
        return None
    # In den Kontrakt {nodes_visited, edges_traversed, steps} normalisieren.
    return _normalize_propagation(result)


def _normalize_propagation(result: dict) -> dict:
    nodes_visited = result.get("nodes_visited")
    edges_traversed = result.get("edges_traversed")
    steps = result.get("steps")
    return {
        "nodes_visited": list(nodes_visited) if isinstance(nodes_visited, list) else [],
        "edges_traversed": list(edges_traversed) if isinstance(edges_traversed, list) else [],
        "steps": list(steps) if isinstance(steps, list) else [],
    }


def _propagation_from_transcript(transcript_id: str) -> dict:
    """Deterministischer Fallback: leitet die Propagation aus den Transkript-Turns
    (state_id/move_type) + dem Strategie-Graphen ab. So funktioniert die Viz auch
    ohne Pipeline-Lauf und ohne Keys.
    """
    if store is None:
        raise HTTPException(status_code=503, detail="Store nicht verfuegbar")

    transcript = None
    try:
        transcript = store.get_transcript(transcript_id)
    except Exception:
        transcript = None
    if transcript is None:
        raise HTTPException(status_code=404, detail=f"Transkript '{transcript_id}' nicht gefunden")

    # Strategie-Graph fuer Kanten-Lookup (state, move_type) -> edge_id/target.
    try:
        graph = _ensure_graph_shape(store.get_strategy_graph())
    except Exception:
        graph = {"nodes": [], "edges": []}

    # Lookup: (source_state, move_type) -> edge-dict
    edge_by_move: dict[tuple[str, str], dict] = {}
    edge_by_source: dict[str, list[dict]] = {}
    for e in graph["edges"]:
        if not isinstance(e, dict):
            continue
        src = str(e.get("source") or "")
        mv = str(e.get("move_type") or "")
        if src and mv:
            edge_by_move[(src, mv)] = e
        if src:
            edge_by_source.setdefault(src, []).append(e)

    turns = transcript.get("turns") if isinstance(transcript, dict) else None
    if not isinstance(turns, list):
        turns = []

    nodes_visited: list[str] = []
    seen_nodes: set[str] = set()
    edges_traversed: list[dict] = []
    steps: list[dict] = []

    for turn in turns:
        if not isinstance(turn, dict):
            continue
        state_id = turn.get("state_id")
        move_type = turn.get("move_type")
        if not state_id and not move_type:
            continue

        if state_id and state_id not in seen_nodes:
            seen_nodes.add(state_id)
            nodes_visited.append(state_id)

        edge = None
        if state_id and move_type:
            edge = edge_by_move.get((str(state_id), str(move_type)))

        edge_id = None
        target = None
        if edge is not None:
            edge_id = edge.get("id")
            target = edge.get("target")
            edges_traversed.append({
                "id": edge_id,
                "source": edge.get("source"),
                "target": target,
                "move_type": edge.get("move_type"),
                "weight": _edge_weight(edge),
            })
            if target and target not in seen_nodes:
                seen_nodes.add(target)
                nodes_visited.append(target)

        steps.append({
            "state_id": state_id,
            "move_type": move_type,
            "edge_id": edge_id,
            "target": target,
            "role": turn.get("role"),
        })

    return {
        "nodes_visited": nodes_visited,
        "edges_traversed": edges_traversed,
        "steps": steps,
        "transcript_id": transcript_id,
        "source": "transcript_fallback",
    }


@router.get("/graph/propagation/{transcript_id}")
def graph_propagation(transcript_id: str) -> dict:
    """Propagations-Replay eines Transkripts.

    Bevorzugt gespeicherte ``propagation_events`` aus der Pipeline
    (``pipeline.replay_events``). Ist die Pipeline (noch) nicht da, wird die
    Propagation deterministisch aus den Transkript-Turns + Strategie-Graph
    abgeleitet. Rueckgabe-Kontrakt: ``{nodes_visited, edges_traversed, steps}``.
    """
    via_pipeline = _propagation_from_pipeline(transcript_id)
    if via_pipeline is not None:
        via_pipeline["transcript_id"] = transcript_id
        via_pipeline.setdefault("source", "pipeline")
        return via_pipeline
    return _propagation_from_transcript(transcript_id)


# ════════════════════════════ Quellen-Endpoints ════════════════════════════


@router.get("/sources/bdew")
def sources_bdew() -> list[dict]:
    """BDEW-Marktpartner (Lieferanten + Netzbetreiber)."""
    if store is None:
        return []
    try:
        data = store.get_bdew()
    except Exception:
        return []
    return data if isinstance(data, list) else []


@router.get("/sources/malu")
def sources_malu() -> list[dict]:
    """MaLuIdent-Datensaetze (Marktlokationen beim Netzbetreiber)."""
    if store is None:
        return []
    try:
        data = store.get_malu()
    except Exception:
        return []
    return data if isinstance(data, list) else []


@router.post("/sources/triangulate")
def sources_triangulate(payload: dict) -> dict:
    """Deterministische Triangulation der genannten Stammdaten gegen Store-Daten.

    Body = ``TriangulationInput``-dict. Liefert ein ``TriangulationResult``-dict
    (confidence_level A/B/C/REJECT, score, matched_fields, ...). Crasht nie:
    leere/fehlerhafte Eingabe -> REJECT bzw. klare Fehlermeldung.
    """
    if _triangulation is None or not hasattr(_triangulation, "triangulate"):
        raise HTTPException(status_code=503, detail="Triangulations-Engine nicht verfuegbar")
    if store is None:
        raise HTTPException(status_code=503, detail="Store nicht verfuegbar")

    # Eingabe validieren/coercen, wenn der Kontrakt verfuegbar ist; sonst dict durchreichen.
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="Body muss ein TriangulationInput-Objekt sein")

    if TriangulationInput is not None:
        try:
            inp = TriangulationInput(**payload)
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=422, detail=f"Ungueltige Eingabe: {exc}")
    else:
        inp = payload  # type: ignore[assignment]

    try:
        malu = store.get_malu()
        customers = store.get_customers()
    except Exception:
        malu, customers = [], []

    try:
        result = _triangulation.triangulate(inp, malu, customers)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Triangulation fehlgeschlagen: {exc}")

    # TriangulationResult (pydantic) -> dict; tolerant fuer abweichende Rueckgaben.
    if hasattr(result, "model_dump"):
        return result.model_dump(mode="json")
    if hasattr(result, "dict"):
        try:
            return result.dict()
        except Exception:
            pass
    return result if isinstance(result, dict) else {"result": str(result)}


# ════════════════════════════ MaKo-Endpoints (Clearing-Call-Prozesswissen) ════════════════════════════


def _to_dict(obj: Any) -> Any:
    """pydantic/Objekt -> dict (mode=json), tolerant. Listen/dicts werden durchgereicht."""
    if obj is None:
        return None
    if isinstance(obj, (dict, list, str, int, float, bool)):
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
    return str(obj)


def _case_symptom(case_id: str) -> Optional[str]:
    """Holt das Symptom/Fehlerbild eines Case aus dem Store (fuer query_mako per case_id)."""
    if store is None or not case_id:
        return None
    try:
        case = store.get_case(case_id)
    except Exception:
        case = None
    if not isinstance(case, dict):
        return None
    # Bevorzugt das Klartext-Symptom, sonst Statustext/Case-Titel als Fehlerbild.
    return case.get("symptom") or case.get("statustext") or case.get("case_title")


@router.get("/mako/glossary")
def mako_glossary() -> dict:
    """MaKo-Glossar (Term -> Klartext, aus dem CHEATSHEET-Wissen).

    503, wenn das MaKo-Modul nicht verfuegbar ist. Crasht nie.
    """
    if _mako_graph is None or not hasattr(_mako_graph, "glossary"):
        raise HTTPException(status_code=503, detail="MaKo-Wissen nicht verfuegbar")
    try:
        gloss = _mako_graph.glossary()
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"Glossar fehlgeschlagen: {exc}")
    return gloss if isinstance(gloss, dict) else {"glossary": _to_dict(gloss)}


@router.post("/mako/query")
def mako_query(payload: dict) -> dict:
    """MaKo-Wissensabfrage zu einem Fehlerbild.

    Body = ``{symptom?: str, case_id?: str}``. Entweder ein freies ``symptom``
    oder eine ``case_id`` (dann wird das Symptom aus dem Case gezogen). Liefert ein
    ``MaKoResult``-dict (likely_diagnosis, diagnosis_hypotheses, next_steps,
    talking_points, glossary, path). Robust: fehlendes Modul -> 503, leere Eingabe -> 422.
    """
    if _mako_graph is None or not hasattr(_mako_graph, "query_mako"):
        raise HTTPException(status_code=503, detail="MaKo-Wissen nicht verfuegbar")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="Body muss ein Objekt {symptom?, case_id?} sein")

    symptom = payload.get("symptom")
    case_id = payload.get("case_id")
    if not symptom and case_id:
        symptom = _case_symptom(str(case_id))
    if not symptom:
        raise HTTPException(
            status_code=422,
            detail="Bitte 'symptom' oder eine aufloesbare 'case_id' angeben",
        )

    try:
        result = _mako_graph.query_mako(symptom)
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=500, detail=f"MaKo-Abfrage fehlgeschlagen: {exc}")

    out = _to_dict(result)
    if not isinstance(out, dict):
        out = {"result": out}
    # Kontext fuer den Aufrufer mitfuehren, ohne ein vorhandenes Symptom zu ueberschreiben.
    out.setdefault("symptom", symptom)
    if case_id:
        out.setdefault("case_id", str(case_id))
    return out


@router.get("/graph/mako")
def graph_mako() -> dict:
    """MaKo-Prozesswissen als Viz-Graph ({nodes, edges}).

    503, wenn das MaKo-Modul nicht verfuegbar ist; defekte Regeln -> leerer Graph
    statt 500.
    """
    if _mako_graph is None or not hasattr(_mako_graph, "mako_as_graph"):
        raise HTTPException(status_code=503, detail="MaKo-Wissen nicht verfuegbar")
    try:
        return _ensure_graph_shape(_mako_graph.mako_as_graph())
    except Exception as exc:  # noqa: BLE001
        return {"nodes": [], "edges": [], "error": str(exc)}
