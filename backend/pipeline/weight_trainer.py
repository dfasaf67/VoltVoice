"""VoltVoice — Weight-Trainer (Modul I).

Offline-Batch-Job: aktualisiert die Beta-Gewichte (alpha/beta) der Strategie-Graph-Kanten
aus abgeschlossenen Calls (outcomes.json) und schreibt den aktualisierten
``strategy_graph.json`` zurueck.

Analog zu das Substrat ``eg_lifecycle_fixpoint``-Scheduler-Job (Spec 02 §c): NICHT im Hot-Path,
sondern stuendlich/taeglich. Kein LLM, kein API-Key noetig — rein deterministisch.

Bevorzugt die Engine-Funktionen aus ``engine/strategy_graph.py`` (Modul C):
``load_graph`` -> ``batch_update`` -> ``dump_graph``. Ist Modul C (noch) nicht vorhanden
oder bietet es diese API nicht, faellt der Trainer auf ein in sich geschlossenes
Beta-Posterior-Update direkt auf dem JSON zurueck — der Job bleibt damit auch isoliert
lauffaehig und stuerzt nie ab.

Lauf (aus backend/):
    python -m pipeline.weight_trainer
"""
from __future__ import annotations

import sys
from typing import Optional

# ──────────────────────────── tolerante Imports ────────────────────────────
# Lauf-Kontext ist backend/ (vgl. store.py, variant_generator.py): erst flache
# Importe versuchen, dann backend-praefigierte als Fallback.

try:  # store (Modul L) — Pflicht fuer Laden/Schreiben
    from engine import store as _store  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.engine import store as _store  # type: ignore
    except Exception:
        import importlib

        _store = importlib.import_module("store")  # type: ignore

# Engine (Modul C) optional — wenn vorhanden, nutzen wir ihre Beta-Logik.
_engine = None
for _modname in ("engine.strategy_graph", "backend.engine.strategy_graph", "strategy_graph"):
    try:  # pragma: no cover - umgebungsabhaengig
        import importlib

        _engine = importlib.import_module(_modname)
        break
    except Exception:
        _engine = None


# Decay-Faktor (Spec 02 §c): ~100-Calls-Fenster fuer Nicht-Stationaritaet.
DEFAULT_DECAY = 0.99

# Neutrale Beta-Prior (uninformiert, E[p]=0.5) — Ausgangspunkt fuer das Basistraining.
BASE_PRIOR_ALPHA = 2.0
BASE_PRIOR_BETA = 2.0

# Praefixe von Transkripten/Outcomes, die zur LAUFZEIT entstehen (echte Live-Anrufe,
# Sim-Dialoge) und damit NICHT zum 30er-Demo-Basiskorpus gehoeren. Das Basistraining
# soll genau die kuratierten Demo-Beispiele durch das Bayes-Update jagen, nichts sonst.
_RUNTIME_PREFIXES = ("live_", "dialog_")


# ──────────────────────────── Hilfsfunktionen ────────────────────────────


def _edge_weight(alpha: float, beta: float) -> float:
    """Bayes-Posterior-Erwartungswert E[p] = alpha / (alpha + beta)."""
    denom = alpha + beta
    if denom <= 0:
        return 0.0
    return alpha / denom


def _weights_sample(edges: list[dict], limit: int = 6) -> list[dict]:
    """Kompakte Gewichts-Stichprobe fuer das Summary (erste ``limit`` Kanten)."""
    out: list[dict] = []
    for e in edges[:limit]:
        a = float(e.get("alpha", 2.0) or 0.0)
        b = float(e.get("beta", 2.0) or 0.0)
        out.append(
            {
                "edge_id": e.get("id") or e.get("edge_id"),
                "move_type": e.get("move_type"),
                "alpha": round(a, 3),
                "beta": round(b, 3),
                "weight": round(_edge_weight(a, b), 4),
            }
        )
    return out


def _apply_outcome_fallback(
    edges_by_id: dict[str, dict],
    move_index: dict[str, list[dict]],
    outcome: dict,
    decay: float,
) -> int:
    """In sich geschlossenes Beta-Update fuer ein Outcome (ohne Modul C).

    Bevorzugt die expliziten ``success_edges``/``failure_edges`` (edge_ids) aus dem
    CallOutcome-Kontrakt (models.py). Fehlen diese, wird ueber ``path`` (Sequenz von
    move_types) + ``won`` aktualisiert (Spec 02 §c, ``batch_update_from_outcomes``).

    Gibt die Zahl der beruehrten Kanten zurueck.
    """
    touched: set[str] = set()

    success_edges = outcome.get("success_edges") or []
    failure_edges = outcome.get("failure_edges") or []

    if success_edges or failure_edges:
        for eid in success_edges:
            e = edges_by_id.get(eid)
            if e is None:
                continue
            e["alpha"] = decay * float(e.get("alpha", 2.0)) + 1.0
            e["beta"] = decay * float(e.get("beta", 2.0))
            touched.add(eid)
        for eid in failure_edges:
            e = edges_by_id.get(eid)
            if e is None:
                continue
            e["alpha"] = decay * float(e.get("alpha", 2.0))
            e["beta"] = decay * float(e.get("beta", 2.0)) + 1.0
            touched.add(eid)
        return len(touched)

    # Fallback ueber path + won: jede Kante mit passendem move_type bekommt das Update.
    won = bool(outcome.get("won", False))
    for move_type in outcome.get("path") or []:
        for e in move_index.get(move_type, []):
            if won:
                e["alpha"] = decay * float(e.get("alpha", 2.0)) + 1.0
                e["beta"] = decay * float(e.get("beta", 2.0))
            else:
                e["alpha"] = decay * float(e.get("alpha", 2.0))
                e["beta"] = decay * float(e.get("beta", 2.0)) + 1.0
            eid = e.get("id") or e.get("edge_id")
            if eid:
                touched.add(eid)
    return len(touched)


def _train_via_engine(graph_json: dict, outcomes: list[dict], decay: float):
    """Versucht, das Update ueber Modul C zu fahren. Gibt (graph_json, ok) zurueck.

    Erwartet die Spec-02-API: ``load_graph(json)`` -> Graph-Objekt,
    ``batch_update(graph, outcomes, decay=...)`` (akzeptiert dicts ODER CallOutcome),
    ``dump_graph(graph)`` -> JSON-dict. Schlaegt irgendetwas davon fehl -> (None, False),
    dann uebernimmt der deterministische Fallback.
    """
    if _engine is None:
        return None, False
    load_graph = getattr(_engine, "load_graph", None)
    batch_update = getattr(_engine, "batch_update", None)
    dump_graph = getattr(_engine, "dump_graph", None)
    if not (callable(load_graph) and callable(batch_update) and callable(dump_graph)):
        return None, False

    # Outcomes ggf. zu CallOutcome-Modellen aufwerten (tolerant ueber den Store-Helfer).
    model_outcomes: list = []
    for o in outcomes:
        try:
            model_outcomes.append(_store.to_model("CallOutcome", o))
        except Exception:
            model_outcomes.append(o)

    try:
        graph = load_graph(graph_json)
    except Exception:
        return None, False

    try:
        try:
            batch_update(graph, model_outcomes, decay=decay)
        except TypeError:
            # Engine-Signatur ohne decay-Keyword.
            batch_update(graph, model_outcomes)
    except Exception:
        return None, False

    try:
        updated_json = dump_graph(graph)
    except Exception:
        return None, False

    if not isinstance(updated_json, dict) or "edges" not in updated_json:
        return None, False
    return updated_json, True


# ──────────────────────────── Haupt-API ────────────────────────────


def train(outcomes: Optional[list] = None, decay: float = DEFAULT_DECAY) -> dict:
    """Aktualisiert die Beta-Gewichte des Strategie-Graphen aus Outcomes.

    Ablauf:
      1. strategy_graph.json laden (store.get_strategy_graph).
      2. Outcomes laden (Parameter ODER store.get_outcomes).
      3. batch_update der alpha/beta — bevorzugt ueber Modul C, sonst deterministischer
         Fallback direkt auf dem JSON.
      4. aktualisierten strategy_graph.json zurueckschreiben (store.save_json).

    Args:
        outcomes: Liste von CallOutcome (dicts oder Modelle). None -> aus dem Store.
        decay: Decay-Faktor fuer das Beta-Update (Default 0.99, ~100-Calls-Fenster).

    Returns:
        Summary-dict: edges_updated, calls_processed, before/after-weights-sample,
        engine ("module_c"|"fallback"), ok, written.
    """
    graph_json = _store.get_strategy_graph()
    if not isinstance(graph_json, dict):
        graph_json = {"nodes": [], "edges": []}
    graph_json.setdefault("nodes", [])
    graph_json.setdefault("edges", [])

    edges_before = graph_json.get("edges") or []
    before_sample = _weights_sample(edges_before)

    if outcomes is None:
        try:
            outcomes = _store.get_outcomes()
        except Exception:
            outcomes = []
    if not isinstance(outcomes, list):
        outcomes = []

    # Outcomes auf dicts normalisieren (akzeptiert pydantic-Modelle).
    norm_outcomes: list[dict] = []
    for o in outcomes:
        if hasattr(o, "model_dump"):
            norm_outcomes.append(o.model_dump(mode="json"))
        elif isinstance(o, dict):
            norm_outcomes.append(o)
        # alles andere wird uebersprungen (tolerant)

    calls_processed = len(norm_outcomes)
    edges_updated = 0
    engine_used = "fallback"

    # 1) Versuch ueber Modul C.
    updated_json, ok = _train_via_engine(graph_json, norm_outcomes, decay)
    if ok and updated_json is not None:
        graph_json = updated_json
        graph_json.setdefault("nodes", [])
        graph_json.setdefault("edges", [])
        engine_used = "module_c"
        # edges_updated aus Differenz der Stichprobe ist unzuverlaessig -> ueber
        # success/failure-Kanten bzw. path zaehlen wir konservativ.
        edges_updated = _count_touched(norm_outcomes, graph_json.get("edges") or [])
    else:
        # 2) Deterministischer Fallback direkt auf dem JSON.
        edges = graph_json.get("edges") or []
        edges_by_id: dict[str, dict] = {}
        move_index: dict[str, list[dict]] = {}
        for e in edges:
            eid = e.get("id") or e.get("edge_id")
            if eid:
                edges_by_id[eid] = e
            mt = e.get("move_type")
            if mt:
                move_index.setdefault(mt, []).append(e)

        touched_total: set[str] = set()
        for o in norm_outcomes:
            n = _apply_outcome_fallback(edges_by_id, move_index, o, decay)
            # _apply_outcome_fallback aktualisiert in-place; wir zaehlen die IDs neu.
            # (n ist die Zahl beruehrter Kanten dieses Outcomes.)
            if n:
                # Annaeherung: nach jedem Outcome alle mit veraenderten Werten sind
                # bereits in edges_by_id referenziert; wir sammeln IDs erneut unten.
                pass
        # Genaue Menge beruehrter Kanten ueber erneuten Scan (success/failure/path).
        touched_total = _touched_ids(norm_outcomes, edges_by_id, move_index)
        edges_updated = len(touched_total)

    after_sample = _weights_sample(graph_json.get("edges") or [])

    written_path = ""
    try:
        written_path = _store.save_json("strategy_graph", graph_json)
    except Exception as exc:  # nie crashen — Job bleibt robust
        return {
            "ok": False,
            "engine": engine_used,
            "calls_processed": calls_processed,
            "edges_updated": edges_updated,
            "written": "",
            "error": f"save_json fehlgeschlagen: {exc}",
            "weights_sample": {"before": before_sample, "after": after_sample},
        }

    return {
        "ok": True,
        "engine": engine_used,
        "calls_processed": calls_processed,
        "edges_updated": edges_updated,
        "edges_total": len(graph_json.get("edges") or []),
        "decay": decay,
        "written": written_path,
        "weights_sample": {"before": before_sample, "after": after_sample},
    }


# ──────────────────────────── Basistraining (Modul I) ────────────────────────────


def _is_demo_outcome(o: dict) -> bool:
    """True, wenn ein Outcome zum kuratierten 30er-Demo-Basiskorpus gehoert.

    Ausgeschlossen werden zur Laufzeit erzeugte Outcomes (echte Live-Anrufe und
    Sim-Dialoge), erkennbar an ``transcript_id``-Praefix (live_/dialog_) ODER an
    ``meta.source == 'live_call'`` / ``meta.live == True``. Alles uebrige (die
    kuratierten Szenario-Outcomes wie altlieferant_*, bounced_*, silent_aperak_*,
    wrong_malo_*, messy_hold_*, seed*) ist Demo-Basis.
    """
    tid = str(o.get("transcript_id") or "")
    if tid.startswith(_RUNTIME_PREFIXES):
        return False
    meta = o.get("meta")
    if isinstance(meta, dict):
        if meta.get("source") == "live_call" or meta.get("live") is True:
            return False
        if meta.get("derived") is True:
            return False
    return True


def _reset_edges_to_prior(edges: list[dict]) -> int:
    """Setzt ALLE Kanten auf die neutrale Beta-Prior (alpha/beta = 2/2) zurueck.

    In-place; gibt die Zahl zurueckgesetzter Kanten zurueck. Damit beginnt das
    Basistraining reproduzierbar von einem uninformierten Graphen — unabhaengig
    davon, wie der Graph vorher trainiert war."""
    n = 0
    for e in edges:
        if not isinstance(e, dict):
            continue
        e["alpha"] = BASE_PRIOR_ALPHA
        e["beta"] = BASE_PRIOR_BETA
        n += 1
    return n


def train_base(outcomes: Optional[list] = None, decay: float = 1.0) -> dict:
    """Basistraining: erzeugt ein reproduzierbares Grundpropagationsprofil.

    Reihenfolge fuer die Demo (Saleem): ZUERST das Basistraining auf den ~30
    Demo-Beispielen, DANN laufen die Strategie-/Agent-Agenten auf dem trainierten
    Graphen. Dieser Lauf ist deterministisch und idempotent:

      1. strategy_graph.json laden.
      2. ALLE Kanten auf die neutrale Prior 2/2 zuruecksetzen (Profil-Reset).
      3. Outcomes laden (Parameter ODER store.get_outcomes) und auf den
         Demo-Basiskorpus filtern (live_/dialog_-Outcomes werden ausgeschlossen).
      4. Bayes-Posterior-Update der alpha/beta ueber genau diese Demo-Outcomes
         (bevorzugt Modul C, sonst deterministischer Fallback).
      5. den entstandenen Basisgraphen zurueckschreiben.

    ``decay`` ist hier per Default 1.0 (reine Bayes-Akkumulation: alpha += Erfolge,
    beta += Misserfolge), damit das Profil unabhaengig von der Outcome-Reihenfolge
    und der Laufanzahl identisch reproduzierbar bleibt. Kein Zufall.

    Args:
        outcomes: Demo-Outcomes (dicts/Modelle). None -> aus dem Store laden und
            auf den Demo-Basiskorpus filtern. Wird eine Liste uebergeben, wird sie
            ebenfalls auf Demo-Outcomes gefiltert.
        decay: Decay-Faktor (Default 1.0 = reine Akkumulation, reproduzierbar).

    Returns:
        Summary-dict wie ``train()``, zusaetzlich ``base_profile: True``,
        ``edges_reset`` und ``demo_outcomes``.
    """
    graph_json = _store.get_strategy_graph()
    if not isinstance(graph_json, dict):
        graph_json = {"nodes": [], "edges": []}
    graph_json.setdefault("nodes", [])
    graph_json.setdefault("edges", [])

    edges = graph_json.get("edges") or []
    before_sample = _weights_sample(edges)

    # ── Profil-Reset: neutrale Prior 2/2 ──
    edges_reset = _reset_edges_to_prior(edges)
    graph_json["edges"] = edges

    # ── Demo-Outcomes beschaffen + filtern ──
    if outcomes is None:
        try:
            outcomes = _store.get_outcomes()
        except Exception:
            outcomes = []
    if not isinstance(outcomes, list):
        outcomes = []

    norm_outcomes: list[dict] = []
    for o in outcomes:
        if hasattr(o, "model_dump"):
            d = o.model_dump(mode="json")
        elif isinstance(o, dict):
            d = o
        else:
            continue
        if _is_demo_outcome(d):
            norm_outcomes.append(d)

    demo_count = len(norm_outcomes)
    engine_used = "fallback"
    edges_updated = 0

    # 1) Update bevorzugt ueber Modul C (auf dem bereits resetteten Graphen).
    updated_json, ok = _train_via_engine(graph_json, norm_outcomes, decay)
    if ok and updated_json is not None:
        graph_json = updated_json
        graph_json.setdefault("nodes", [])
        graph_json.setdefault("edges", [])
        engine_used = "module_c"
        edges_updated = _count_touched(norm_outcomes, graph_json.get("edges") or [])
    else:
        # 2) Deterministischer Fallback direkt auf dem JSON.
        edges = graph_json.get("edges") or []
        edges_by_id: dict[str, dict] = {}
        move_index: dict[str, list[dict]] = {}
        for e in edges:
            eid = e.get("id") or e.get("edge_id")
            if eid:
                edges_by_id[eid] = e
            mt = e.get("move_type")
            if mt:
                move_index.setdefault(mt, []).append(e)
        for o in norm_outcomes:
            _apply_outcome_fallback(edges_by_id, move_index, o, decay)
        edges_updated = len(_touched_ids(norm_outcomes, edges_by_id, move_index))

    after_sample = _weights_sample(graph_json.get("edges") or [])

    written_path = ""
    try:
        written_path = _store.save_json("strategy_graph", graph_json)
    except Exception as exc:  # nie crashen — Job bleibt robust
        return {
            "ok": False,
            "base_profile": True,
            "engine": engine_used,
            "edges_reset": edges_reset,
            "demo_outcomes": demo_count,
            "calls_processed": demo_count,
            "edges_updated": edges_updated,
            "written": "",
            "error": f"save_json fehlgeschlagen: {exc}",
            "weights_sample": {"before": before_sample, "after": after_sample},
        }

    return {
        "ok": True,
        "base_profile": True,
        "engine": engine_used,
        "edges_reset": edges_reset,
        "demo_outcomes": demo_count,
        "calls_processed": demo_count,
        "edges_updated": edges_updated,
        "edges_total": len(graph_json.get("edges") or []),
        "decay": decay,
        "written": written_path,
        "weights_sample": {"before": before_sample, "after": after_sample},
    }


def _count_touched(outcomes: list[dict], edges: list[dict]) -> int:
    """Konservative Zaehlung beruehrter Kanten (fuer den Modul-C-Pfad)."""
    edges_by_id = {(e.get("id") or e.get("edge_id")): e for e in edges if (e.get("id") or e.get("edge_id"))}
    move_index: dict[str, list[dict]] = {}
    for e in edges:
        mt = e.get("move_type")
        if mt:
            move_index.setdefault(mt, []).append(e)
    return len(_touched_ids(outcomes, edges_by_id, move_index))


def _touched_ids(
    outcomes: list[dict],
    edges_by_id: dict[str, dict],
    move_index: dict[str, list[dict]],
) -> set[str]:
    """Welche edge_ids waeren von diesen Outcomes betroffen (success/failure ODER path)."""
    touched: set[str] = set()
    for o in outcomes:
        se = o.get("success_edges") or []
        fe = o.get("failure_edges") or []
        if se or fe:
            for eid in list(se) + list(fe):
                if eid in edges_by_id:
                    touched.add(eid)
            continue
        for mt in o.get("path") or []:
            for e in move_index.get(mt, []):
                eid = e.get("id") or e.get("edge_id")
                if eid:
                    touched.add(eid)
    return touched


# ──────────────────────────── CLI ────────────────────────────


def main(argv: Optional[list] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    is_base = "--base" in args or "--train-base" in args
    summary = train_base() if is_base else train()
    sample_before = summary.get("weights_sample", {}).get("before", [])
    sample_after = summary.get("weights_sample", {}).get("after", [])
    if is_base:
        print("VoltVoice Weight-Trainer — BASISTRAINING (Modul I)")
        print(f"  Demo-Outcomes : {summary.get('demo_outcomes')}")
        print(f"  Kanten Reset  : {summary.get('edges_reset')} auf Prior 2/2")
    else:
        print("VoltVoice Weight-Trainer (Modul I)")
    print(f"  Engine        : {summary.get('engine')}")
    print(f"  Calls         : {summary.get('calls_processed')}")
    print(f"  Kanten geupdated: {summary.get('edges_updated')} / {summary.get('edges_total')}")
    print(f"  Geschrieben   : {summary.get('written') or '(nicht geschrieben)'}")
    if not summary.get("ok"):
        print(f"  FEHLER        : {summary.get('error')}")
    print("  Gewichte (Stichprobe) before -> after:")
    after_by_id = {s.get("edge_id"): s for s in sample_after}
    for s in sample_before:
        a = after_by_id.get(s.get("edge_id"), {})
        print(
            f"    {s.get('edge_id')} [{s.get('move_type')}]: "
            f"w={s.get('weight')} -> {a.get('weight', s.get('weight'))}"
        )
    return 0 if summary.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
