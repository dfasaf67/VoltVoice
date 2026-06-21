"""VoltVoice — Grounding (die EINE Wahrheits-Quelle pro Fall).

``ground_case(case_id)`` buendelt ALLES, was ein Gespraech (egal welcher Modus:
Live-RTC, a2a-Simulation, lokales Duell) ueber einen konkreten Fall wissen muss,
zu EINEM provider-agnostischen dict. Damit hoert die bisherige Parallelitaet auf,
in der Routers/Modi jeweils ihre eigene halbe Wahrheit zusammenstoppeln.

Gebuendelt wird ausschliesslich aus den ECHTEN Substrat-Bausteinen:

  * dynamic_variables  — ALLE Kennungen auf ihre echten Werte (engine.identifiers),
                         inkl. marktpartner_id (BDEW-/Counterpart-Code) und melo_id
                         (Join ueber maluident_records). Plus die Fall-/Kunden-
                         Klartextfelder (Name, Adresse, Symptom ...).
  * truth              — die EINE abgeleitete Wahrheit des Vorgangs
                         {diagnosis, next_step, corrected_malo, vorgangsnummer, ...}.
                         Die _derive_truth-Logik aus routers/dialogue.py ist HIERHER
                         gehoben und ist ab jetzt die Quelle (die Kopie in dialogue.py
                         bleibt vorerst stehen, wird spaeter ersetzt).
  * strategy           — der ECHTE Strategie-Graph ({nodes, edges}) + der gelernte
                         stats_prompt_block (engine.strategy_graph).
  * legal              — Ergebnis des ECHTEN Rechts-Entscheidungsgraphen
                         (engine.legal_graph.query_legal), NICHT flache Fallbacks.
  * mako               — passendstes MaKo-Fehlerbild (engine.mako_graph.query_mako).
  * triangulation      — deterministische Identifikation pro Fall
                         (engine.triangulation.triangulate) ueber die echten
                         MaLuIdent-/Kundenlisten.

Robustheit ist Pflicht: faellt ein Baustein aus (fehlender Import, leere Daten,
Exception), liefert das jeweilige Feld einen sauberen leeren Default — ``ground_case``
crasht NIE und gibt immer alle Top-Level-Keys zurueck.
"""
from __future__ import annotations

from typing import Any, Dict, Optional


# ──────────────────────────── Import-pfad-tolerante Bausteine ────────────────────────────
# Gleiche Konvention wie im uebrigen Backend (cwd=backend -> `engine.*`, sonst
# `backend.engine.*`). Jeder Baustein optional: fehlt er, bleibt das Feld leer.


def _imp(*candidates: str):
    import importlib

    for name in candidates:
        try:
            return importlib.import_module(name)
        except Exception:
            continue
    return None


store = _imp("engine.store", "backend.engine.store")
identifiers = _imp("engine.identifiers", "backend.engine.identifiers")
strategy_graph = _imp("engine.strategy_graph", "backend.engine.strategy_graph")
legal_graph = _imp("engine.legal_graph", "backend.engine.legal_graph")
mako_graph = _imp("engine.mako_graph", "backend.engine.mako_graph")
triangulation = _imp("engine.triangulation", "backend.engine.triangulation")
_models = _imp("models", "backend.models")


# ──────────────────────────── Kleine Helfer ────────────────────────────


def _s(v: Any) -> str:
    """None/leer -> '' ; sonst getrimmter String."""
    if v is None:
        return ""
    return str(v).strip()


def _as_plain(obj: Any) -> Any:
    """pydantic-Model -> dict (mode=json), dict/list bleiben, sonst unveraendert.
    Garantiert JSON-serialisierbare, provider-agnostische Strukturen."""
    if obj is None:
        return None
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
    return obj


# ──────────────────────────── Fall + Kunde aufloesen ────────────────────────────


def _resolve_case(case_id: Optional[str]) -> Optional[dict]:
    """Liefert den ECHTEN Case (per case_id). Ist keine ID gegeben/unbekannt,
    wird ein sinnvoller Default mit Klaer-Kontext (symptom/statustext) gewaehlt,
    sonst der erste Case. Nie ein Crash -> None bei leerem Store."""
    if store is None:
        return None
    if case_id:
        try:
            c = store.get_case(case_id)
        except Exception:
            c = None
        if c:
            return c
    try:
        cases = store.get_cases() or []
    except Exception:
        cases = []
    for c in cases:
        if c.get("symptom") or c.get("statustext"):
            return c
    return cases[0] if cases else None


def _resolve_customer(case: dict) -> dict:
    if store is None:
        return {}
    cid = case.get("customer_id")
    if not cid:
        return {}
    try:
        return store.get_customer(cid) or {}
    except Exception:
        return {}


# ──────────────────────────── dynamic_variables ────────────────────────────


def _build_dynamic_variables(case: dict, customer: dict) -> dict:
    """Baut die dynamic_variables aus ECHTEN Case- + Kundendaten und ergaenzt die
    strukturierte Kennungsschicht (engine.identifiers).

    Case-Felder haben Vorrang vor Kundenstammdaten; Kundenstammdaten fuellen Luecken.
    Die Kennungsschicht (marktpartner_id, melo_id, ...) fuellt nur fehlende Felder auf,
    ueberschreibt also keine bereits gesetzte Case-/Kunden-Wahrheit."""
    addr = customer.get("address") or {}
    addr_str = ""
    if isinstance(addr, dict) and addr:
        addr_str = " ".join(
            _s(addr.get(k)) for k in ("street", "house_no", "zip", "city")
        ).strip()

    dv = {
        "customer_name": _s(customer.get("name")),
        "birthdate": _s(customer.get("birthdate")),
        "malo_id": _s(case.get("malo_id") or customer.get("malo_id")),
        "zaehlernummer": _s(case.get("zaehlernummer") or customer.get("meter_number")),
        "contract_account": _s(customer.get("contract_account")),
        "lieferstelle": _s(case.get("lieferstelle") or addr_str),
        "vnb_name": _s(case.get("vnb_name")),
        "vollmacht_ref": _s(customer.get("vollmacht_ref")),
        "anmeldung_datum": _s(case.get("anmeldung_datum")),
        "lieferbeginn": _s(case.get("lieferbeginn")),
        "symptom": _s(case.get("symptom") or case.get("statustext")),
        "case_title": _s(case.get("case_title") or case.get("type")),
        "case_id": _s(case.get("case_id")),
    }

    # Strukturierte Kennungsschicht (EINE Wahrheit): ergaenzt v.a. marktpartner_id
    # (= case.counterpart_code, der BDEW-Code) und melo_id (Join aus den
    # maluident_records). Erst dadurch kann der Agent die vom Clerk verlangte
    # Marktpartner-ID tatsaechlich herausgeben.
    if identifiers is not None and hasattr(identifiers, "identifier_values"):
        try:
            ident = identifiers.identifier_values(case, customer) or {}
        except Exception:
            ident = {}
        for key, val in ident.items():
            if _s(val) and not _s(dv.get(key)):
                dv[key] = _s(val)

    return dv


# ──────────────────────────── truth (aus routers/dialogue.py gehoben) ────────────────────────────


def _mako_rules() -> list:
    if store is None:
        return []
    try:
        data = store.load_json("mako_rules", default={})
    except Exception:
        data = {}
    if isinstance(data, dict):
        return data.get("rules") or []
    if isinstance(data, list):
        return data
    return []


def _match_mako_rule(symptom: str) -> Optional[dict]:
    """Findet die mako_rule, deren symptom_keys im Symptom-/Statustext vorkommen."""
    text = (symptom or "").lower()
    if not text:
        return None
    for rule in _mako_rules():
        for key in rule.get("symptom_keys") or []:
            if key and key.lower() in text:
                return rule
    return None


def _derive_truth(case: dict, dv: dict) -> dict:
    """Leitet die 'Wahrheit' des Vorgangs ab (Diagnose + naechster Schritt + ggf.
    korrigierte MaLo / Vorgangsnummer). Diese Logik ist 1:1 aus routers/dialogue.py
    gehoben und ist ab jetzt die EINE Quelle.

    Quellen (in dieser Reihenfolge): bereits ermitteltes Case-Outcome, passende
    mako_rule (likely_diagnosis/next_steps), sonst eine generische Diagnose aus dem
    Symptomtext."""
    symptom = dv.get("symptom") or _s(case.get("symptom")) or _s(case.get("statustext"))
    outcome = case.get("outcome") or {}

    diagnosis = _s(outcome.get("diagnosis"))
    next_step = _s(outcome.get("next_step"))
    corrected_malo = _s(outcome.get("corrected_malo"))
    vorgangsnummer = _s(outcome.get("vorgangsnummer"))
    plain_note = _s(outcome.get("plain_note"))

    rule = _match_mako_rule(symptom)
    if rule:
        if not diagnosis:
            diagnosis = _s(rule.get("likely_diagnosis"))
        if not next_step:
            steps = rule.get("next_steps") or []
            if isinstance(steps, list) and steps:
                next_step = _s("; ".join(_s(s) for s in steps))
            else:
                next_step = _s(steps)
    talking_points = (rule.get("talking_points") if rule else None) or []

    if not diagnosis:
        if symptom:
            diagnosis = (
                f"Im System ist zu diesem Vorgang ein Hinweis hinterlegt: {symptom} "
                "Die genaue Ursache muss in der Sachbearbeitung geprüft werden."
            )
        else:
            diagnosis = (
                "Der Vorgang ist auffällig; die genaue Ursache muss in der "
                "Sachbearbeitung geprüft werden."
            )
    if not next_step:
        next_step = (
            "Vorgang aufnehmen, im System prüfen und das Ergebnis schriftlich "
            "mitteilen bzw. eine Vorgangsnummer vergeben."
        )

    return {
        "symptom": symptom,
        "diagnosis": diagnosis,
        "next_step": next_step,
        "corrected_malo": corrected_malo,
        "vorgangsnummer": vorgangsnummer,
        "plain_note": plain_note,
        "talking_points": [_s(t) for t in talking_points if _s(t)],
    }


# ──────────────────────────── strategy + stats ────────────────────────────


def _build_strategy() -> dict:
    """Buendelt den ECHTEN Strategie-Graphen ({nodes, edges}) und den gelernten
    stats_prompt_block. Faellt der Graph aus -> leere Struktur + Hinweis-Text."""
    graph: dict = {"nodes": [], "edges": []}
    if store is not None and hasattr(store, "get_strategy_graph"):
        try:
            g = store.get_strategy_graph()
            if isinstance(g, dict):
                graph = g
        except Exception:
            graph = {"nodes": [], "edges": []}

    stats = ""
    if strategy_graph is not None and hasattr(strategy_graph, "stats_prompt_block"):
        try:
            stats = strategy_graph.stats_prompt_block(graph)
        except Exception:
            stats = ""

    return {"graph": graph, "stats_prompt_block": stats}


# ──────────────────────────── legal (ECHTER Graph) ────────────────────────────


def _legal_topic(case: dict, dv: dict) -> str:
    """Waehlt den Rechts-Topic fall-getrieben aus dem Symptom-/Titeltext. Der
    eigentliche Topic-Klassifizierer steckt in legal_graph._classify_topic — wir
    geben hier nur den freien Text hinein (KEINE hartcodierte Norm)."""
    parts = [
        _s(dv.get("symptom")),
        _s(case.get("case_title")),
        _s(case.get("goal")),
        _s(case.get("type")),
    ]
    text = " ".join(p for p in parts if p).strip()
    # Identifikation ist der natuerliche Default-Topic im Clearing-Call, wenn aus dem
    # Klartext kein staerkeres Stichwort spricht. Der Klassifizierer selbst entscheidet.
    return text or "identifikation"


def _legal_facts(case: dict, customer: dict, triangulation_result: dict) -> dict:
    """Stellt die Gate-Fakten fuer den Rechtsgraphen zusammen (Vollmachtsform,
    erreichte Konfidenz). Nur echte Werte; fehlt etwas -> Schluessel weggelassen."""
    facts: dict = {}
    vf = _s(customer.get("vollmacht_form")) or _s(case.get("vollmacht_form"))
    if vf:
        facts["vollmacht_form"] = vf
    konf = _s((triangulation_result or {}).get("confidence_level"))
    if konf:
        facts["konfidenz"] = konf
    return facts


def _build_legal(case: dict, customer: dict, dv: dict, triangulation_result: dict) -> dict:
    """Fragt den ECHTEN Rechts-Entscheidungsgraphen (query_legal) entlang des aus
    dem Fall abgeleiteten Topics + Gate-Fakten. Faellt er aus -> leeres Ergebnis."""
    empty = {
        "topic": "",
        "path": [],
        "norms": [],
        "claim": "",
        "summary": "",
        "talking_points": [],
        "citations": [],
        "confidence": "c",
    }
    if legal_graph is None or not hasattr(legal_graph, "query_legal"):
        return empty
    topic = _legal_topic(case, dv)
    facts = _legal_facts(case, customer, triangulation_result)
    try:
        res = legal_graph.query_legal(topic, facts or None)
    except Exception:
        return empty
    plain = _as_plain(res)
    if isinstance(plain, dict):
        return plain
    return empty


# ──────────────────────────── mako ────────────────────────────


def _build_mako(case: dict) -> dict:
    """Liefert das passendste MaKo-Fehlerbild fuer den Fall (query_mako, dict-fest).
    Faellt er aus -> leeres dict."""
    if mako_graph is None or not hasattr(mako_graph, "query_mako"):
        return {}
    try:
        res = mako_graph.query_mako(case)
    except Exception:
        return {}
    plain = _as_plain(res)
    return plain if isinstance(plain, dict) else {}


# ──────────────────────────── triangulation (pro Fall) ────────────────────────────


def _build_triangulation(case: dict, customer: dict) -> dict:
    """Berechnet die deterministische Triangulation fuer den Fall ueber die echten
    MaLuIdent- und Kundenlisten. Die Eingabe sind die telefonisch 'genannten' Daten
    (hier: die bekannten Fall-/Kundenkennungen). Faellt etwas aus -> REJECT-aehnliches
    leeres Ergebnis statt Crash."""
    empty = {
        "confidence_level": "REJECT",
        "score": 0.0,
        "matched_fields": [],
        "malo_id": None,
        "candidate_count": 0,
        "recommended_action": "eskalation_mensch",
        "reasoning": "Triangulation nicht verfuegbar (Modul/Daten fehlen).",
    }
    if triangulation is None or _models is None:
        return empty
    TriangulationInput = getattr(_models, "TriangulationInput", None)
    Address = getattr(_models, "Address", None)
    if TriangulationInput is None:
        return empty

    addr = customer.get("address") or {}
    addr_obj = None
    if Address is not None and isinstance(addr, dict) and addr:
        try:
            addr_obj = Address(
                street=_s(addr.get("street")),
                house_no=_s(addr.get("house_no")),
                zip=_s(addr.get("zip")),
                city=_s(addr.get("city")),
            )
        except Exception:
            addr_obj = None

    try:
        inp = TriangulationInput(
            malo_id=_s(case.get("malo_id") or customer.get("malo_id")) or None,
            meter_number=_s(case.get("zaehlernummer") or customer.get("meter_number")) or None,
            name=_s(customer.get("name")) or None,
            birthdate=_s(customer.get("birthdate")) or None,
            address=addr_obj,
            contract_account=_s(customer.get("contract_account")) or None,
        )
    except Exception:
        return empty

    try:
        malu = store.get_malu() if store is not None else []
    except Exception:
        malu = []
    try:
        customers = store.get_customers() if store is not None else []
    except Exception:
        customers = []

    try:
        result = triangulation.triangulate(inp, malu or [], customers or [])
    except Exception:
        return empty

    plain = _as_plain(result)
    return plain if isinstance(plain, dict) else empty


# ──────────────────────────── Oeffentliche API ────────────────────────────


def ground_case(case_id: Optional[str]) -> Dict[str, Any]:
    """Die EINE Grounding-Quelle fuer einen Fall.

    Buendelt dynamic_variables, truth, strategy(+stats), legal (echter Graph), mako
    und triangulation zu EINEM provider-agnostischen dict. Robust: fehlt der Store
    oder ein Baustein, kommen leere Defaults statt eines Crashes; es gibt immer alle
    Top-Level-Keys zurueck.

    Returns:
        {
          "case_id": str,
          "case": dict | None,
          "customer": dict,
          "dynamic_variables": dict,
          "truth": dict,
          "strategy": {"graph": dict, "stats_prompt_block": str},
          "legal": dict,        # LegalQueryResult-Form
          "mako": dict,         # MaKoResult-Form
          "triangulation": dict # TriangulationResult-Form
        }
    """
    case = _resolve_case(case_id)
    if not case:
        # Auch ohne Fall ein vollstaendiges, leeres Buendel liefern (nie crashen).
        return {
            "case_id": _s(case_id),
            "case": None,
            "customer": {},
            "dynamic_variables": {},
            "truth": {},
            "strategy": {"graph": {"nodes": [], "edges": []}, "stats_prompt_block": ""},
            "legal": {},
            "mako": {},
            "triangulation": {},
        }

    customer = _resolve_customer(case)
    dv = _build_dynamic_variables(case, customer)
    truth = _derive_truth(case, dv)
    strategy = _build_strategy()
    triangulation_result = _build_triangulation(case, customer)
    legal = _build_legal(case, customer, dv, triangulation_result)
    mako = _build_mako(case)

    return {
        "case_id": _s(case.get("case_id")) or _s(case_id),
        "case": case,
        "customer": customer,
        "dynamic_variables": dv,
        "truth": truth,
        "strategy": strategy,
        "legal": legal,
        "mako": mako,
        "triangulation": triangulation_result,
    }


__all__ = ["ground_case"]
