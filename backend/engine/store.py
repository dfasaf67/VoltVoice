"""VoltVoice — JSON-Datei-Store (Modul L).

Liest und schreibt die data/*.json-Dateien (von pipeline/synth_data.py erzeugt) sowie
Transkripte und Outcomes. Tolerant: fehlende Datei -> leere Liste/leeres dict, nie crashen.

pydantic-Modelle werden OPTIONAL importiert (try/except). Standardmaessig werden plain
dicts zurueckgegeben (robust fuer JSON-Serialisierung in den Routern). Hilfsfunktionen
to_model()/to_dict() erlauben Validierung wo gewuenscht.

Thread-genug fuer Demo: ein globales Lock schuetzt Lese-/Schreibzugriffe.
"""
from __future__ import annotations

import json
import os
import threading

_HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(_HERE, "..", "data")
TRANSCRIPTS_DIR = os.path.join(DATA_DIR, "transcripts")

_LOCK = threading.RLock()

# Optionaler pydantic-Import (Kontrakte aus models.py). Nie harte Pflicht.
try:  # pragma: no cover - abhaengig von Umgebung
    import models as _models  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend import models as _models  # type: ignore
    except Exception:
        _models = None  # type: ignore


# ──────────────────────────── Low-Level ────────────────────────────


def _path(name: str) -> str:
    if not name.endswith(".json"):
        name = name + ".json"
    return os.path.join(DATA_DIR, name)


def load_json(name: str, default=None):
    """Laedt data/<name>.json. Fehlt die Datei oder ist sie kaputt -> default
    (leere Liste, wenn default None)."""
    if default is None:
        default = []
    path = _path(name)
    with _LOCK:
        if not os.path.exists(path):
            return default
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return default


def save_json(name: str, obj) -> str:
    path = _path(name)
    with _LOCK:
        os.makedirs(DATA_DIR, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    return path


# ──────────────────────────── pydantic-Helfer ────────────────────────────


def _as_dict(obj) -> dict:
    """Akzeptiert pydantic-Model ODER dict -> dict."""
    if hasattr(obj, "model_dump"):
        return obj.model_dump(mode="json")
    if hasattr(obj, "dict"):
        try:
            return obj.dict()
        except Exception:
            pass
    return dict(obj)


def to_model(name: str, data: dict):
    """Optional: validiere ein dict gegen ein models.py-Model. Bei fehlendem
    pydantic oder Validierungsfehler -> das rohe dict zurueck (tolerant)."""
    if _models is None or not isinstance(data, dict):
        return data
    cls = getattr(_models, name, None)
    if cls is None:
        return data
    try:
        return cls(**data)
    except Exception:
        return data


# ──────────────────────────── Stammdaten (read-only) ────────────────────────────


def get_bdew() -> list[dict]:
    return load_json("bdew_partners")


def get_malu() -> list[dict]:
    return load_json("maluident_records")


def get_customers() -> list[dict]:
    return load_json("customers")


def get_customer(customer_id: str):
    for c in get_customers():
        if c.get("customer_id") == customer_id:
            return c
    return None


def get_legal_rules() -> list[dict]:
    return load_json("legal_rules")


def get_strategy_graph() -> dict:
    return load_json("strategy_graph", default={"nodes": [], "edges": []})


def save_strategy_graph(graph: dict) -> str:
    return save_json("strategy_graph", graph)


def get_anchor_bank() -> dict:
    return load_json("anchor_bank", default={})


def get_mail_templates() -> list[dict]:
    return load_json("mail_templates")


def get_identifier_glossary() -> list[dict]:
    """Kennungs-Glossar (data/identifier_glossary.json). Fehlt -> leere Liste."""
    data = load_json("identifier_glossary", default=[])
    if not isinstance(data, list):
        return []
    return [d for d in data if isinstance(d, dict)]


# ──────────────────────────── Cases ────────────────────────────


def get_cases() -> list[dict]:
    return load_json("cases")


def get_case(case_id: str):
    for c in get_cases():
        if c.get("case_id") == case_id:
            return c
    return None


def save_case(case) -> dict:
    """Fuegt einen Case hinzu oder ersetzt den bestehenden (per case_id)."""
    data = _as_dict(case)
    cid = data.get("case_id")
    with _LOCK:
        cases = get_cases()
        replaced = False
        for i, c in enumerate(cases):
            if c.get("case_id") == cid:
                cases[i] = data
                replaced = True
                break
        if not replaced:
            cases.append(data)
        save_json("cases", cases)
    return data


# ──────────────────────────── Transkripte ────────────────────────────


def list_transcripts() -> list[str]:
    """Gibt die transcript_ids aller Dateien in data/transcripts/ zurueck."""
    with _LOCK:
        if not os.path.isdir(TRANSCRIPTS_DIR):
            return []
        ids = []
        for fn in sorted(os.listdir(TRANSCRIPTS_DIR)):
            if fn.endswith(".json"):
                ids.append(fn[: -len(".json")])
        return ids


def get_transcript(transcript_id: str):
    path = os.path.join(TRANSCRIPTS_DIR, f"{transcript_id}.json")
    with _LOCK:
        if not os.path.exists(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None


def get_all_transcripts() -> list[dict]:
    out = []
    for tid in list_transcripts():
        t = get_transcript(tid)
        if t is not None:
            out.append(t)
    return out


def save_transcript(t) -> dict:
    data = _as_dict(t)
    tid = data.get("transcript_id")
    if not tid:
        raise ValueError("transcript braucht transcript_id")
    with _LOCK:
        os.makedirs(TRANSCRIPTS_DIR, exist_ok=True)
        path = os.path.join(TRANSCRIPTS_DIR, f"{tid}.json")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    return data


# ──────────────────────────── Outcomes ────────────────────────────


def get_outcomes() -> list[dict]:
    return load_json("outcomes")


def save_outcome(o) -> dict:
    """Haengt ein Outcome an; ersetzt vorhandenes mit gleicher transcript_id."""
    data = _as_dict(o)
    tid = data.get("transcript_id")
    with _LOCK:
        outcomes = get_outcomes()
        replaced = False
        if tid:
            for i, ex in enumerate(outcomes):
                if ex.get("transcript_id") == tid:
                    outcomes[i] = data
                    replaced = True
                    break
        if not replaced:
            outcomes.append(data)
        save_json("outcomes", outcomes)
    return data


def save_outcomes(items: list) -> str:
    return save_json("outcomes", [_as_dict(o) for o in items])
