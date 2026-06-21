"""Erzeugt das Showcase-Telefonat als EINGEFRORENEN Kern-Lauf — KEIN Hand-Skript mehr.

Das Showcase-Transkript wird hier ueber denselben graph-getriebenen Dialog-Kern
erzeugt, den auch Live-RTC und A2A nutzen (eine Quelle, drei Sichten):

  * ``engine.grounding.ground_case(case_id)``        — die EINE Wahrheit pro Fall.
  * ``engine.conversation_engine.next_turn(...)``    — pro Turn DETERMINISTISCH den
    Zug + Ziel-Zustand aus dem Strategie-Graphen (``propagate``), Sprachoberflaeche
    via Render-LLM (Haiku) bzw. keyless-Stub.

Der Dialing-/Consent-/ziffernweise-Ident-Bogen kommt damit NICHT aus einem
hartcodierten BEATS-Skript, sondern aus den echten Strategie-Graph-Zustaenden
(IVR_MENU → BEGRUESSUNG → KI_OFFENLEGUNG → ANLIEGEN_NENNEN → IDENT_VERIFIKATION → …).
state_id/move_type jedes Agent-Turns stammen direkt aus der Steuerung.

Die Gegenseite (Sachbearbeiter:in) antwortet ueber den Rollen-LLM des Kerns
(``engine.conversation_engine._clerk_reply``) auf Basis von ``grounding.truth``.

Ausgabe (unveraendert konsumierbar wie bisher):
  * data/transcripts/showcase_long.json    — {transcript_id, case_id, turns[...], meta}
    turns: [{role, text, ts, state_id, move_type}]
  * data/propagations/showcase_long.json    — Propagations-Events
    [{idx, state_id, actual_move, move_type, edge_id, edge:{source,target}, score{...}}]
  * outcomes.json                            — ein Outcome-Eintrag (idempotent).

Lauf:  cd backend && python3 -m pipeline.showcase_transcript
"""
import json
import os

from engine import grounding as grounding_mod
from engine import conversation_engine as ce
from engine import scoring as scoring_mod

_HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(_HERE, "..", "data")
TID = "showcase_long"
# Echter Showcase-Fall: gleiche Quelle wie live/a2a. CASE-A hat eine echte
# Diagnose (Baustromzaehler ausgebaut, MaLo tot) und volle Kennungen.
SHOWCASE_CASE_ID = "CASE-A"

# Wie viele Kern-Turns hoechstens laufen (der Lauf endet frueher, sobald die
# Steuerung einen terminalen Zustand erreicht — ABSCHLUSS_ERFOLG/ESKALATION/ABBRUCH).
MAX_TURNS = 16
# Pacing pro Turn (Sekunden) fuer die ts-Spur — realistisches Telefon-Tempo.
SECONDS_PER_TURN = 7.9


def _s(value):
    return ("" if value is None else str(value)).strip()


def _flat_score(history_turns):
    """Bewertet den bisherigen Gespraechsstand DETERMINISTISCH (force_heuristic,
    derselbe Pfad wie das Live-Signal) und flacht das CallScore auf das vom
    Propagations-Consumer erwartete Score-dict ab:
        {overall_risk, <5 dims>, einwand_typ}.
    Faellt das Scoring aus -> neutrales, aber gueltiges Score-dict.
    """
    base = {
        "einwand_typ": "keiner",
        "overall_risk": 35,
        "identifikations_konfidenz": 50,
        "rechtsgrundlage_staerke": 20,
        "sachbearbeiter_kooperation": 55,
        "eskalations_risiko": 10,
        "einwilligung_erhalten": 20,
    }
    if scoring_mod is None or not history_turns:
        return base
    try:
        transcript = {"transcript_id": "showcase_score", "turns": history_turns}
        sc = scoring_mod.score_transcript(transcript, force_heuristic=True)
    except Exception:
        return base
    d = sc.model_dump() if hasattr(sc, "model_dump") else getattr(sc, "__dict__", {})
    out = dict(base)
    out["einwand_typ"] = _s(d.get("einwand_typ")) or base["einwand_typ"]
    ov = d.get("overall_risk")
    if isinstance(ov, (int, float)):
        out["overall_risk"] = int(ov)
    for dim in d.get("dims") or []:
        if isinstance(dim, dict):
            name = _s(dim.get("dim"))
            val = dim.get("score")
            if name in out and isinstance(val, (int, float)):
                out[name] = int(val)
    return out


def _edge_id_for(graph, state_id, move_type):
    """Liefert die edge_id der Kante (state_id --move_type-->) aus dem Graphen.
    None, wenn nicht aufloesbar (terminaler/leerer Zug)."""
    if graph is None or not state_id or not move_type:
        return None
    node = graph.get_state(state_id)
    if node is None:
        return None
    for edge in node.outgoing_edges:
        if edge.move_type == move_type:
            return edge.edge_id
    return None


def build():
    """Faehrt den graph-getriebenen Kern fuer den Showcase-Fall und friert das
    Ergebnis als Showcase-Transkript + Propagations-Events ein.

    Spiegelt run_core_dialogue() (next_turn(VoltVoice) gegen den Clerk-LLM),
    erfasst aber zusaetzlich pro Turn target_state, edge_id und einen
    deterministischen Score-Snapshot fuer die Propagations-Spur."""
    g = grounding_mod.ground_case(SHOWCASE_CASE_ID)
    truth = (g or {}).get("truth") or {}
    case = (g or {}).get("case") or {}
    dv = (g or {}).get("dynamic_variables") or {}
    graph = ce._graph_from_grounding(g)

    history = []          # Steuer-/Render-History (role/text/state_id/move_type)
    score_turns = []      # nur role/text fuer das Scoring
    turns = []            # Ausgabe-Turns mit ts
    events = []           # Propagations-Events
    counterpart_utterance = ""  # der Agent eroeffnet (er ruft an)
    t = 0.0

    for i in range(MAX_TURNS):
        result = ce.next_turn(history, counterpart_utterance, g)
        agent_text = _s(result.get("agent_text"))
        state_id = _s(result.get("state_id"))
        move_type = _s(result.get("move_type"))
        target_state = _s(result.get("target_state")) or state_id

        # Agent-Turn in History + Ausgabe.
        history.append({"role": "agent", "text": agent_text,
                        "state_id": state_id, "move_type": move_type})
        score_turns.append({"role": "agent", "text": agent_text})
        turns.append({"role": "agent", "text": agent_text, "ts": round(t, 1),
                      "state_id": state_id, "move_type": move_type})
        t += SECONDS_PER_TURN

        # Propagations-Event fuer DIESEN Zug (state_id --move_type--> target_state).
        edge_id = _edge_id_for(graph, state_id, move_type)
        events.append({
            "idx": i,
            "state_id": state_id,
            "actual_move": move_type,
            "move_type": move_type,
            "edge_id": edge_id or f"S{i:02d}",
            "edge": {"source": state_id, "target": target_state},
            "to_state": target_state,
            "score": _flat_score(score_turns),
        })

        if result.get("done"):
            break

        # Gegenseite (Clerk-LLM) antwortet — gleiche Quelle wie A2A/Live.
        clerk_text = _s(ce._clerk_reply(history, agent_text, truth))
        if not clerk_text:
            clerk_text = "Verstanden, koennen Sie mir dazu bitte die Details nennen?"
        history.append({"role": "counterpart", "text": clerk_text})
        score_turns.append({"role": "counterpart", "text": clerk_text})
        turns.append({"role": "counterpart", "text": clerk_text, "ts": round(t, 1),
                      "state_id": None, "move_type": None})
        t += SECONDS_PER_TURN
        counterpart_utterance = clerk_text

    transcript = {
        "transcript_id": TID,
        "case_id": SHOWCASE_CASE_ID,
        "scenario": "maluident_messy_lang",
        "turns": turns,
        "meta": {
            "showcase": True,
            "from_core": True,
            "dauer_sekunden": round(t),
            "vnb": _s(dv.get("vnb_name")) or _s(case.get("vnb_name")) or "Netzbetreiber",
            "malo": _s(dv.get("malo_id")) or _s(case.get("malo_id")),
            "marktpartner_id": _s(dv.get("marktpartner_id")) or _s(case.get("counterpart_code")),
            "path": [e["state_id"] for e in events],
        },
    }
    return transcript, events, truth


def main():
    transcript, events, truth = build()
    os.makedirs(os.path.join(DATA, "transcripts"), exist_ok=True)
    os.makedirs(os.path.join(DATA, "propagations"), exist_ok=True)
    with open(os.path.join(DATA, "transcripts", f"{TID}.json"), "w", encoding="utf-8") as f:
        json.dump(transcript, f, ensure_ascii=False, indent=2)
    with open(os.path.join(DATA, "propagations", f"{TID}.json"), "w", encoding="utf-8") as f:
        json.dump(events, f, ensure_ascii=False, indent=2)

    # Outcome anhaengen (idempotent) — gespeist aus der EINEN Wahrheit (truth)
    # und dem tatsaechlich gelaufenen Pfad, kein Hand-Text.
    op = os.path.join(DATA, "outcomes.json")
    outs = []
    if os.path.exists(op):
        try:
            outs = json.load(open(op, encoding="utf-8"))
        except Exception:
            outs = []
    last_state = events[-1]["state_id"] if events else ""
    won = last_state == "ABSCHLUSS_ERFOLG"
    outcome_class = "abschluss_erfolg" if won else (
        "eskaliert_warten" if last_state == "ESKALATION_MENSCH" else "in_bearbeitung"
    )
    # Bestehenden Eintrag ersetzen (der Lauf ist die neue Wahrheit), sonst anhaengen.
    outs = [o for o in outs if o.get("transcript_id") != TID]
    outs.append({
        "case_id": SHOWCASE_CASE_ID,
        "transcript_id": TID,
        "won": bool(won),
        "outcome_class": outcome_class,
        "path": [e["state_id"] for e in events],
        "success_edges": [],
        "failure_edges": [],
        "mail_required": True,
        "summary": _s(truth.get("plain_note")) or _s(truth.get("diagnosis"))
        or "Graph-getriebener Showcase-Klaerfall.",
        "diagnosis": _s(truth.get("diagnosis")),
        "next_step": _s(truth.get("next_step")),
        "plain_note": _s(truth.get("plain_note")) or _s(truth.get("diagnosis")),
        "next_action": "create_new_anlage",
        "vorgangsnummer": _s(truth.get("vorgangsnummer")),
        "corrected_malo": _s(truth.get("corrected_malo")) or None,
        "extracted": {"status": outcome_class, "letzter_zustand": last_state},
    })
    with open(op, "w", encoding="utf-8") as f:
        json.dump(outs, f, ensure_ascii=False, indent=2)

    dauer = transcript["meta"]["dauer_sekunden"]
    print(
        f"OK: {TID}  turns={len(transcript['turns'])}  events={len(events)}  "
        f"pfad={'→'.join(transcript['meta']['path'])}  "
        f"dauer≈{dauer}s ({dauer // 60}:{dauer % 60:02d} min)"
    )


if __name__ == "__main__":
    main()
