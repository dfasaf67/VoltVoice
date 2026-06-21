"""VoltVoice — Kennungs-/Begriffsschicht (Domaenen-Wissen, EINE Wahrheit).

Dies ist die *eine* strukturierte Begriffs-/Kennungsschicht des Systems. Sie
beantwortet zwei Fragen, die im Energie-Lieferantenwechsel staendig verwechselt
werden:

  1. Was IST eine Kennung (Konzept)? -> identifier_glossary.json
  2. Welchen echten WERT hat sie fuer einen konkreten Fall? -> identifier_values()

Zentrale fachliche Wahrheit, die hier kodifiziert ist:
  * Marktlokation (MaLo)      -> der Verbrauchs-/Lieferort
  * Messlokation (MeLo)       -> die Messstelle
  * Marktpartner-ID (BDEW)    -> der MARKTPARTNER (Netzbetreiber/Lieferant),
                                 NICHT der Ort und NICHT die Messstelle
  * Zaehlernummer             -> das physische Geraet
Das sind VERSCHIEDENE Dinge. Diese Schicht mappt jeden Begriff auf genau seine
Kennung und seinen echten Wert, statt zu raten.

Robust by design: faellt nie aus. Fehlende Werte -> leere Strings; fehlende
Dateien -> leeres Glossar. Andere Module IMPORTIEREN diese Schicht nur, sie
legen sie nicht parallel neu an.
"""
from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(_HERE, "..", "data")
_GLOSSARY_FILE = os.path.join(DATA_DIR, "identifier_glossary.json")
_MALU_FILE = os.path.join(DATA_DIR, "maluident_records.json")


# ──────────────────────────── tolerante Datei-Helfer ────────────────────────────


def _load_json_file(path: str, default: Any) -> Any:
    """Laedt eine JSON-Datei tolerant. Fehlt/kaputt -> default. Nie crashen."""
    try:
        if not os.path.exists(path):
            return default
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def _as_mapping(obj: Any) -> Dict[str, Any]:
    """Akzeptiert dict ODER pydantic-Model -> dict. Sonst leeres dict."""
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


def _s(value: Any) -> str:
    """Wert -> sauberer String. None/leer -> ''. Nie crashen."""
    if value is None:
        return ""
    try:
        s = str(value).strip()
    except Exception:
        return ""
    return s


# ──────────────────────────── Glossar (Konzept-Ebene) ────────────────────────────


def get_glossary() -> List[Dict[str, Any]]:
    """Gibt das Kennungs-Glossar zurueck (Liste von dicts).

    Jeder Eintrag: id, label, was_es_ist, identifiziert, datenfeld, format, laenge.
    Fehlt die Datei -> leere Liste (tolerant).
    """
    data = _load_json_file(_GLOSSARY_FILE, default=[])
    if not isinstance(data, list):
        return []
    return [d for d in data if isinstance(d, dict)]


# ──────────────────────────── Reasoning-Baustein (Prompt) ────────────────────────────


def reasoning_block() -> str:
    """Prompt-Baustein fuer den Agenten, generiert AUS dem Glossar.

    Erklaert knapp, dass die Kennungen UNTERSCHIEDLICHE Dinge sind, zeigt pro
    Begriff auf das passende Datenfeld, und etabliert den Verhaltens-Reflex:
    ordne den genannten Begriff der richtigen Kennung zu, gib GENAU deren Wert,
    Marktpartner-ID ist NICHT die MaLo, und bei Unklarheit kurz nachfragen statt
    raten. KEIN Synonym-Dump.
    """
    gl = get_glossary()
    lines: List[str] = []
    lines.append(
        "Kennungen im Energie-Lieferantenwechsel sind UNTERSCHIEDLICHE Dinge — "
        "nicht synonym. Verwechsle sie nie:"
    )
    if gl:
        for entry in gl:
            label = _s(entry.get("label")) or _s(entry.get("id"))
            was = _s(entry.get("was_es_ist"))
            ident = _s(entry.get("identifiziert"))
            feld = _s(entry.get("datenfeld"))
            part = f"- {label}"
            if was:
                part += f": {was}"
            tail = []
            if ident:
                tail.append(f"identifiziert {ident}")
            if feld:
                tail.append(f"Feld `{feld}`")
            if tail:
                part += " (" + "; ".join(tail) + ")"
            lines.append(part)
    # Kern-Abgrenzung explizit, unabhaengig vom Glossar-Inhalt:
    lines.append(
        "Wichtig: Die Marktpartner-ID (BDEW-Codenummer) identifiziert den "
        "MARKTPARTNER (Netzbetreiber/Lieferant) und ist NICHT die MaLo "
        "(Marktlokation = Lieferort) und NICHT die MeLo (Messlokation = Messstelle)."
    )
    lines.append(
        "Verhaltensregel: Ordne den genannten Begriff der richtigen Kennung zu "
        "und gib GENAU deren passenden Wert aus dem zugehoerigen Datenfeld. Rate "
        "nicht und vertausche keine Kennungen. Bei Unklarheit, welche Kennung "
        "gemeint ist (z. B. 'Zaehlpunkt' = MaLo oder MeLo?), frage kurz nach, "
        "statt zu raten."
    )
    return "\n".join(lines)


# ──────────────────────────── MeLo-Join (Stammdaten) ────────────────────────────


def _malu_records() -> List[Dict[str, Any]]:
    data = _load_json_file(_MALU_FILE, default=[])
    if not isinstance(data, list):
        return []
    return [r for r in data if isinstance(r, dict)]


def _join_melo(malo_keys: List[str], name: str) -> str:
    """Loest melo_id aus maluident_records.json auf.

    Join-Reihenfolge (erste Treffer gewinnt):
      1. ueber malo_id (irgendeiner der uebergebenen Schluessel)
      2. ueber den Kundennamen (Fallback)
    Kein Treffer -> ''.
    """
    records = _malu_records()
    if not records:
        return ""
    wanted = {k for k in (_s(x) for x in malo_keys) if k}
    if wanted:
        for rec in records:
            if _s(rec.get("malo_id")) in wanted:
                melo = _s(rec.get("melo_id"))
                if melo:
                    return melo
    nm = _s(name).lower()
    if nm:
        for rec in records:
            if _s(rec.get("name")).lower() == nm:
                melo = _s(rec.get("melo_id"))
                if melo:
                    return melo
    return ""


# ──────────────────────────── Werte-Ebene (echte Werte) ────────────────────────────


def identifier_values(case: Any, customer: Any) -> Dict[str, str]:
    """Mappt ALLE Kennungen auf ihre echten Werte fuer einen konkreten Fall.

    Rueckgabe-Keys (immer alle vorhanden, leere Strings wenn unbekannt):
      malo_id, melo_id, marktpartner_id, zaehlernummer, contract_account,
      vollmacht_ref

    Quellen-Aufloesung (KEINE Synonyme, echte Felder):
      * malo_id         <- case.malo_id, sonst customer.malo_id
      * melo_id         <- Join aus maluident_records.json ueber malo_id/Name
      * marktpartner_id <- case.counterpart_code (Marktpartner-ID/BDEW-Code)
      * zaehlernummer   <- case.zaehlernummer, sonst customer.meter_number
      * contract_account<- customer.contract_account
      * vollmacht_ref   <- customer.vollmacht_ref, sonst case.vollmacht_ref

    Robust: case/customer duerfen dict, pydantic-Model oder None sein.
    """
    c = _as_mapping(case)
    k = _as_mapping(customer)

    malo_id = _s(c.get("malo_id")) or _s(k.get("malo_id"))
    marktpartner_id = _s(c.get("counterpart_code"))
    zaehlernummer = _s(c.get("zaehlernummer")) or _s(k.get("meter_number"))
    contract_account = _s(k.get("contract_account")) or _s(c.get("contract_account"))
    vollmacht_ref = _s(k.get("vollmacht_ref")) or _s(c.get("vollmacht_ref"))

    # MeLo gibt es nicht direkt am Case/Customer -> Join ueber Stammdaten.
    # Beide MaLo-Kandidaten und den Namen anbieten (Stammdaten-MaLo des Kunden
    # ist oft die, die im maluident_records gefuehrt wird).
    melo_id = _s(c.get("melo_id")) or _s(k.get("melo_id"))
    if not melo_id:
        melo_id = _join_melo(
            [c.get("malo_id"), k.get("malo_id")],
            _s(k.get("name")) or _s(c.get("name")),
        )

    return {
        "malo_id": malo_id,
        "melo_id": melo_id,
        "marktpartner_id": marktpartner_id,
        "zaehlernummer": zaehlernummer,
        "contract_account": contract_account,
        "vollmacht_ref": vollmacht_ref,
    }


__all__ = ["get_glossary", "reasoning_block", "identifier_values"]
