"""VoltVoice — Modul CLOSELOOP: Outcome-Extraktor (Clearing-Calls Nomos).

Zieht aus einem (oft messy) Clearing-Call-Transkript + der Fall-Akte (Case) die
strukturierten Fakten heraus, die das Back-Office braucht, um den Vorgang zu
schliessen ("close the loop"):

    extract_outcome(transcript, case, score) -> dict mit
        diagnosis        : echte Ursache in Klartext (warum klemmt die Anmeldung?)
        next_step        : vereinbarter naechster Schritt (was passiert jetzt?)
        plain_note       : Back-Office-Notiz in Alltagssprache, wie ein Mensch sie
                           ins System tippen wuerde
        next_action      : maschinelle Folgeaktion, einer aus models.NEXT_ACTIONS
        vorgangsnummer   : ggf. erhaltene Vorgangs-/Referenznummer (Heuristik aus Text)
        corrected_malo   : ggf. korrigierte/zurueckgelesene MaLo (11-stellig)
        extracted        : weitere strukturierte Fakten (dict)

Zwei Pfade (vgl. Modul D scoring.py), LLM ZUERST:

* **Mit ``settings.llm_enabled``** : EIN ``llm_client.complete_json``-Call
  (Mimo 2.5 Pro via opencode). System-Prompt erklaert den MaKo-Clearing-Kontext;
  Antwort wird robust geparst und gegen den Kontrakt normalisiert. Faellt der
  LLM-Pfad aus irgendeinem Grund aus (Modul fehlt, Timeout, Parse), wird
  transparent auf die Heuristik zurueckgefallen.
* **Sonst (LLM None)** : rein deterministische Schlagwort-/Pattern-Heuristik
  ueber die Turns + Case-Symptom. Nie ein Netzwerk-Call, nie ein Crash.

Diese Funktion crasht NIE; Rueckgabe ist immer ein dict mit allen oben
genannten Feldern (next_action stets gueltig aus NEXT_ACTIONS).

Aussagen sind Demo-Niveau (Vorgangsbearbeitung), kein Rechtsrat.
"""
from __future__ import annotations

import json
import re
from typing import Any, Optional, Union

# ── Robuste Imports (Lauf-Kontext `cd backend && uvicorn app:app`, Tests evtl.
#    als backend.*). Beim Import NIE crashen.
try:  # pragma: no cover - haengt von Lauf-Kontext ab
    from config import settings  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.config import settings  # type: ignore
    except Exception:  # pragma: no cover
        settings = None  # type: ignore

try:  # pragma: no cover
    from models import NEXT_ACTIONS  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.models import NEXT_ACTIONS  # type: ignore
    except Exception:  # pragma: no cover
        NEXT_ACTIONS = [
            "write_malo", "resubmit_registration", "create_new_anlage",
            "email_customer", "log_and_wait", "human_review", "none",
        ]

# ── Einheitlicher LLM-Zugang (Mimo 2.5 Pro via opencode). Robuster Import:
#    beim Import NIE crashen, auch wenn das Modul fehlt.
try:  # pragma: no cover
    from engine import llm_client  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.engine import llm_client  # type: ignore
    except Exception:  # pragma: no cover
        llm_client = None  # type: ignore


# ──────────────────────────── kleine Helfer ────────────────────────────


def _as_dict(obj: Any) -> dict:
    """pydantic-Model ODER dict -> dict (nie crashen)."""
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


def _transcript_text(transcript: dict) -> str:
    """Verkettet alle Turn-Texte zu einem Klartext-Block (klein geschrieben)."""
    turns = transcript.get("turns") or []
    parts = []
    for t in turns:
        if isinstance(t, dict):
            parts.append(t.get("text") or "")
    return " ".join(parts)


def _render_transcript(transcript: dict) -> str:
    """Hubsches Transkript fuer den LLM-Prompt (Rolle: Text je Zeile)."""
    rolle = {"agent": "Agent", "counterpart": "Sachbearbeiter", "system": "System"}
    lines = []
    for t in transcript.get("turns") or []:
        if not isinstance(t, dict):
            continue
        r = rolle.get(t.get("role") or "", t.get("role") or "?")
        txt = (t.get("text") or "").strip()
        if txt:
            lines.append(f"{r}: {txt}")
    return "\n".join(lines)


# ──────────────────────────── Zifferngruppen / Nummern-Heuristik ────────────────────────────

# Zahlwoerter -> Ziffer. Clearing-Clerks lesen Nummern haeufig ziffernweise als
# Worte ("drei null fuenf neun ..."). Wir rekonstruieren daraus Zifferngruppen.
_ZAHLWORT: dict[str, str] = {
    "null": "0", "eins": "1", "ein": "1", "eine": "1", "zwei": "2", "zwo": "2",
    "drei": "3", "vier": "4", "fuenf": "5", "fünf": "5", "sechs": "6",
    "sieben": "7", "acht": "8", "neun": "9",
}


def _normalize(text: str) -> str:
    return (text or "").lower()


def _digits_from_words(text: str) -> str:
    """Wandelt eine zusammenhaengende Folge von Zahlwoertern in Ziffern.

    Beispiel: "drei null fuenf neun" -> "3059". Nicht-Zahlwoerter trennen Gruppen.
    Liefert die laengste so gebildete Zifferngruppe (nuetzlich fuer Vorgangsnummern,
    die ziffernweise zurueckgelesen werden).
    """
    best = ""
    cur = ""
    for tok in re.split(r"[^a-zäöü]+", text.lower()):
        if tok in _ZAHLWORT:
            cur += _ZAHLWORT[tok]
        else:
            if len(cur) > len(best):
                best = cur
            cur = ""
    if len(cur) > len(best):
        best = cur
    return best


def _join_word_digits_run(text: str) -> str:
    """Wie _digits_from_words, aber liefert ALLE Ziffern aus dem ersten langen
    Zahlwort-Lauf zusammengezogen (fuer Faelle mit kleinen Luecken/Bestaetigungen
    wie 'drei null fuenf neun. genau. zwei eins sechs').

    Heuristik: nimm die Konkatenation aller Zahlwort-Ziffern im Text, wenn diese
    plausibel als eine Nummer durchgeht (>= 4 Ziffern). Sonst leer.
    """
    digits = "".join(_ZAHLWORT[t] for t in re.split(r"[^a-zäöü]+", text.lower()) if t in _ZAHLWORT)
    return digits


def find_malo(text: str) -> Optional[str]:
    """Sucht eine 11-stellige MaLo. Erst als Ziffernblock, dann aus Zahlwoertern.

    Bevorzugt einen explizit "richtig"/"korrekt"/"zurueckgelesen" markierten Kontext.
    """
    t = _normalize(text)

    # 1) Direkter 11-stelliger Ziffernblock
    for m in re.finditer(r"\b(\d{11})\b", t):
        return m.group(1)

    # 2) Aus Zahlwort-Laeufen rekonstruieren: pruefe jede 11er-Sequenz.
    #    Wir sammeln zusammenhaengende Zahlwort-Ziffern und schneiden 11er-Fenster.
    runs: list[str] = []
    cur = ""
    for tok in re.split(r"[^a-zäöü]+", t):
        if tok in _ZAHLWORT:
            cur += _ZAHLWORT[tok]
        else:
            if cur:
                runs.append(cur)
            cur = ""
    if cur:
        runs.append(cur)
    for run in runs:
        if len(run) == 11:
            return run
    # Erlaube auch leicht laengere Laeufe (Bestaetigungs-Echo) -> erstes 11er-Fenster
    for run in runs:
        if len(run) > 11:
            return run[:11]
    return None


def _dedupe_echo(num: str) -> str:
    """Faltet eine verdoppelte Echo-Nummer (Ansage + Ruecklesen) auf eine Haelfte.

    Vorgangsnummern werden angesagt UND zurueckgelesen; landet beides im selben
    Fenster, steht die Ziffernfolge doppelt da ('...817...817'). Liefert die
    erste Haelfte, wenn die Nummer exakt aus zwei identischen Haelften besteht.
    """
    n = len(num)
    if n >= 8 and n % 2 == 0 and num[: n // 2] == num[n // 2:]:
        return num[: n // 2]
    return num


def _number_from_window(window: str) -> Optional[str]:
    """Extrahiert die erste plausible Nummer aus einem Textfenster.

    Erkennt optionalen Buchstaben-Praefix (auch ziffernweise buchstabiert wie
    'K L zwei null ...'), zieht Ziffern aus Ziffern- UND Zahlwort-Tokens, stoppt
    am ersten klaren Bruch (Doppelpunkt-Rueckblick, neuer Satz mit Verb) und
    entfaltet ein verdoppeltes Echo.
    """
    low = window.lower()
    prefix = ""
    digits = ""
    started = False
    # Tokenweise durchgehen: Buchstaben (vor Ziffern) als Praefix, dann Ziffern
    # sammeln. Sobald nach Ziffernbeginn ein laengeres Nicht-Nummer-Wort kommt,
    # abbrechen (Echo-Schutz).
    breaker = {"ich", "lese", "lese", "zurueck", "zurück", "genau", "richtig",
               "das", "und", "danke", "perfekt", "okay", "ja", "super"}
    for tok in re.split(r"[\s.\-/,]+", low):
        if not tok:
            continue
        if tok.isdigit():
            digits += tok
            started = True
        elif tok in _ZAHLWORT:
            digits += _ZAHLWORT[tok]
            started = True
        elif len(tok) <= 2 and tok.isalpha() and not started:
            prefix += tok.upper()
        else:
            if started:
                if tok in breaker or len(tok) >= 3:
                    break
            # kurze Fuellsel vor Start ignorieren
    if not digits:
        return None
    digits = _dedupe_echo(digits)
    if sum(c.isdigit() for c in digits) < 3:
        return None
    return (prefix + digits) if prefix else digits


def find_vorgangsnummer(text: str) -> Optional[str]:
    """Heuristik fuer eine Vorgangs-/Referenznummer.

    Vorgangsnummern werden im Clearing-Call typischerweise in Bloecken angesagt
    und zurueckgelesen, manchmal mit Buchstaben-Praefix (z.B. "KL2026..."). Wir
    suchen:
      1) explizit nach Schluesselwoertern ("Vorgangsnummer", "Referenz", "Ticket")
         und ziehen die Nummer aus dem direkt folgenden Fenster (Echo-entfaltet),
      2) sonst einen Buchstaben+Ziffern-Token irgendwo im Text,
      3) sonst die laengste plausible Zahlwort-/Ziffern-Gruppe (>= 4, != 11=MaLo).
    Liefert None, wenn nichts Plausibles gefunden wird.
    """
    raw = text or ""
    low = raw.lower()

    # 1) Kontext um Schluesselwort: Fenster NACH dem Stichwort auswerten.
    for kw in ("vorgangsnummer", "vorgangs nummer", "referenznummer", "referenz",
               "ticketnummer", "ticket", "aktenzeichen", "geschaeftsvorfall"):
        idx = low.find(kw)
        if idx >= 0:
            window = raw[idx + len(kw): idx + len(kw) + 160]
            num = _number_from_window(window)
            if num:
                return num

    # 2) Buchstaben-Praefix + Ziffern (z.B. "KL2026448 17") irgendwo im Text
    mt = re.search(r"\b([A-Za-z]{1,3}[\s.\-]?\d[\d\s.\-/]{3,})", raw)
    if mt:
        cleaned = re.sub(r"[\s.\-/]", "", mt.group(1))
        if sum(c.isdigit() for c in cleaned) >= 4:
            return _dedupe_echo(cleaned.upper())

    # 3) Laengste Zahlwort-Gruppe (>= 4 Ziffern), aber KEINE 11-stellige (=MaLo).
    dw = _digits_from_words(low)
    dw = _dedupe_echo(dw)
    if 4 <= len(dw) <= 10:
        return dw

    # 4) Reiner Ziffernblock >= 4 (aber nicht 11 = MaLo)
    for m in re.finditer(r"\b(\d{4,})\b", raw):
        g = m.group(1)
        if len(g) != 11:
            return g
    return None


# ──────────────────────────── Heuristik-Klassifikation ────────────────────────────


def _heuristic_outcome(transcript: dict, case: dict, score: dict) -> dict:
    """Deterministischer Extraktor ohne LLM. Mappt Schlagworte auf next_action.

    Logik (Reihenfolge = Prioritaet, vgl. Realignment-Spec):
      * "ausgebaut"/"Baustrom"/"neue Anlage"   -> create_new_anlage + email_customer
      * "richtige Marktlokation"/"MaLo ist"     -> write_malo + resubmit_registration
      * "in Bearbeitung"/"liegt noch"/Vorgangsnr -> log_and_wait (+ Vorgangsnummer)
      * Eskalation/Warteschleife/Rueckmeldung    -> log_and_wait (Vorgangsnummer notieren)
      * ergebnisoffen                            -> log_and_wait
    """
    text = _transcript_text(transcript)
    low = text.lower()
    scenario = (transcript.get("scenario") or "").lower()

    symptom = (case.get("symptom") or "") if case else ""
    case_malo = (case.get("malo_id") or "") if case else ""
    statustext = (case.get("statustext") or "") if case else ""

    vorgangsnummer = find_vorgangsnummer(text)
    malo_in_text = find_malo(text)

    diagnosis = ""
    next_step = ""
    next_action = "log_and_wait"
    corrected_malo: Optional[str] = None
    extracted: dict = {}

    # Starke Eskalations-/Handover-Signale: der Clerk kann am Telefon NICHT
    # abschliessen, eskaliert intern und sagt eine Rueckmeldung zu. In diesem Fall
    # ist "log_and_wait" richtig — NICHT eine Anlage/Loesung vorzutaeuschen (real &
    # messy, vgl. example-4). Erkennung an mehreren unabhaengigen Markern.
    _esk_marker = sum(1 for k in (
        "warteschleife", "fachbereich", "zuarbeit", "zwischeninfo",
        "rückmeldung", "rueckmeldung", "nächste woche", "naechste woche",
        "melde mich", "melden uns", "intern weiter", "anderen fachbereich",
    ) if k in low)
    # Explizite "neue Anlage anlegen"-Entscheidung des Clerks (Gold-Pattern A).
    _neue_anlage_entschieden = any(k in low for k in (
        "neue anlage", "komplett neue anlage", "anlage angelegt", "anlage anlegen",
        "neu angelegt werden", "neu aufgebaut",
    ))
    _eskaliert = _esk_marker >= 2 and not _neue_anlage_entschieden

    # ── (0) Eskalation/Handover ohne klare Loesung -> log_and_wait (Vorrang) ──
    if _eskaliert:
        diagnosis = (
            "Der Fall konnte am Telefon nicht abschliessend geklaert werden; der "
            "Sachbearbeiter eskaliert intern (Zuarbeit an einen Fachbereich) und hat "
            "eine Rueckmeldung zugesagt."
        )
        if any(k in low for k in ("ausgebaut", "zählerausbau", "zaehlerausbau", "ausbau")):
            diagnosis += (
                " Hinweis: ein Zaehlerausbau wurde erwaehnt, aber ohne eindeutige "
                "Folgeentscheidung — daher noch ergebnisoffen."
            )
        next_step = (
            "Vorgangsnummer notieren und auf die zugesagte Rueckmeldung warten "
            "(kein eigenes Neusenden, keine Loesung vortaeuschen)."
        )
        next_action = "log_and_wait"
        extracted["status"] = "eskaliert_warten"
        if vorgangsnummer:
            extracted["vorgangsnummer"] = vorgangsnummer

    # ── (A) Zaehler ausgebaut / Baustrom -> neue Anlage, zurueck zum Kunden ──
    elif any(k in low for k in ("ausgebaut", "baustrom", "baustromzähler",
                              "baustromzaehler", "neue anlage", "zählerausbau",
                              "zaehlerausbau", "abgebaut", "demontiert")):
        diagnosis = (
            "Der Zaehler hinter der Marktlokation war ein temporaerer Baustromzaehler "
            "und wurde bereits ausgebaut. Die alte Marktlokation ist damit tot; es "
            "muss eine komplett neue Anlage angelegt werden."
        )
        next_step = (
            "Zurueck zum Kunden: neue Anlage anlegen lassen, dann die Netzanmeldung "
            "gegen die neue Marktlokation erneut stellen."
        )
        next_action = "create_new_anlage"
        extracted["ursache"] = "baustromzaehler_ausgebaut"
        # Ausbaudatum mitnehmen, falls genannt (z.B. "18.05." / "29. Januar").
        m = re.search(r"(\d{1,2}\.\s?\d{1,2}\.(?:\s?\d{2,4})?)", text)
        if m:
            extracted["ausbaudatum"] = m.group(1).strip()

    # ── (B) Korrigierte/zurueckgelesene MaLo -> write_malo + resubmit ──
    elif (any(k in low for k in ("richtige marktlokation", "richtige malo",
                                 "korrekte marktlokation", "korrekte malo",
                                 "malo ist", "marktlokation ist", "die richtige",
                                 "zurücklesen", "zuruecklesen", "lese zurück",
                                 "lese zurueck"))
          and malo_in_text and malo_in_text != case_malo):
        diagnosis = (
            "Die bisher gefuehrte Marktlokation passte nicht zur Adresse; ueber die "
            "Zaehlernummer wurde die korrekte Marktlokation eindeutig bestimmt."
        )
        corrected_malo = malo_in_text
        next_step = (
            f"Korrigierte Marktlokation {malo_in_text} ins System schreiben und die "
            "Netzanmeldung damit erneut senden."
        )
        next_action = "write_malo"
        extracted["alte_malo"] = case_malo or None
        extracted["neue_malo"] = malo_in_text

    # ── (C) In Bearbeitung / lag nur / Frist -> log_and_wait + Vorgangsnummer ──
    elif any(k in low for k in ("in bearbeitung", "liegt noch", "liegt hier",
                                "noch nicht weiterbearbeitet", "noch nicht bearbeitet",
                                "nehme sie jetzt", "nehme sie direkt", "kümmere mich",
                                "kuemmere mich", "wird bearbeitet", "ist angekommen",
                                "alles korrekt bei ihnen", "müssen nichts neu",
                                "muessen nichts neu", "nichts neu senden")):
        diagnosis = (
            "Die Netzanmeldung war korrekt eingegangen, lag aber unbearbeitet liegen "
            "(nicht weitergereicht). Von unserer Seite muss nichts neu gesendet werden."
        )
        next_step = (
            "Vorgang ist jetzt in Bearbeitung; Vorgangsnummer notieren und auf die "
            "Bestaetigung warten."
        )
        next_action = "log_and_wait"
        if vorgangsnummer:
            extracted["vorgangsnummer"] = vorgangsnummer

    # ── (D) Eskalation / Warteschleife / Rueckmeldung zugesagt -> log_and_wait ──
    elif any(k in low for k in ("warteschleife", "fachbereich", "zuarbeit",
                                "eskalier", "kollege", "kollegen", "rückmeldung",
                                "rueckmeldung", "zwischeninfo", "melde mich",
                                "melden uns", "nächste woche", "naechste woche",
                                "intern weiter")):
        diagnosis = (
            "Der Fall konnte am Telefon nicht abschliessend geklaert werden; der "
            "Sachbearbeiter eskaliert intern (Zuarbeit an einen Fachbereich) und hat "
            "eine Rueckmeldung zugesagt."
        )
        next_step = (
            "Vorgangsnummer notieren und auf die zugesagte Rueckmeldung warten "
            "(kein eigenes Neusenden noetig)."
        )
        next_action = "log_and_wait"
        if vorgangsnummer:
            extracted["vorgangsnummer"] = vorgangsnummer

    # ── (E) Ergebnisoffen -> sauber protokollieren ──
    else:
        diagnosis = (
            "Kein eindeutiges Ergebnis im Gespraech. "
            + (f"Ausgangslage laut Akte: {symptom or statustext}" if (symptom or statustext) else "")
        ).strip()
        next_step = "Sachverhalt protokollieren und auf weitere Klaerung/Rueckmeldung warten."
        next_action = "log_and_wait"
        if vorgangsnummer:
            extracted["vorgangsnummer"] = vorgangsnummer

    # Plausibilitaets-Guard: next_action muss aus NEXT_ACTIONS sein.
    if next_action not in NEXT_ACTIONS:
        next_action = "log_and_wait" if "log_and_wait" in NEXT_ACTIONS else "none"

    plain_note = _build_plain_note(case, diagnosis, next_step, next_action,
                                   vorgangsnummer, corrected_malo)

    return {
        "diagnosis": diagnosis,
        "next_step": next_step,
        "plain_note": plain_note,
        "next_action": next_action,
        "vorgangsnummer": vorgangsnummer,
        "corrected_malo": corrected_malo,
        "extracted": extracted,
    }


def _build_plain_note(case: dict, diagnosis: str, next_step: str, next_action: str,
                      vorgangsnummer: Optional[str], corrected_malo: Optional[str]) -> str:
    """Baut eine kurze Back-Office-Notiz in Alltagssprache (wie handschriftlich)."""
    vnb = (case.get("vnb_name") if case else None) or "Netzbetreiber"
    stelle = (case.get("lieferstelle") if case else None) or ""
    bits = [f"Telefonat mit {vnb}"]
    if stelle:
        bits[0] += f" ({stelle})"
    bits[0] += "."

    if next_action == "create_new_anlage":
        bits.append("Alte MaLo tot (Baustromzaehler ausgebaut) — neue Anlage noetig, gehe zurueck zum Kunden.")
    elif next_action == "write_malo" and corrected_malo:
        bits.append(f"Richtige MaLo ist {corrected_malo}, zurueckgelesen. Schreibe sie ins System und melde neu an.")
    elif next_action == "log_and_wait":
        if vorgangsnummer:
            bits.append(f"Liegt in Bearbeitung, nichts neu schicken. Vorgangsnummer {vorgangsnummer} notiert, warte auf Rueckmeldung.")
        else:
            bits.append("Noch ergebnisoffen — protokolliert, warte auf Rueckmeldung.")
    elif next_action == "email_customer":
        bits.append("Kunde muss kontaktiert werden (E-Mail-Agent angestossen).")
    else:
        if diagnosis:
            bits.append(diagnosis)

    return " ".join(b for b in bits if b).strip()


# ──────────────────────────── LLM-Pfad ────────────────────────────

_OUTCOME_SCHEMA_HINT = (
    '{\n'
    '  "diagnosis": "echte Ursache in Klartext",\n'
    '  "next_step": "vereinbarter naechster Schritt",\n'
    '  "plain_note": "kurze Back-Office-Notiz in Alltagssprache",\n'
    '  "next_action": "einer aus: ' + ", ".join(NEXT_ACTIONS) + '",\n'
    '  "vorgangsnummer": "Referenz-/Vorgangsnummer oder null",\n'
    '  "corrected_malo": "11-stellige korrigierte MaLo oder null",\n'
    '  "extracted": { "freie": "Zusatzfakten" }\n'
    '}'
)


def _build_system_prompt(case: dict) -> str:
    """System-Prompt fuer den LLM-Extraktor mit MaKo-Clearing-Kontext + Case-Akte."""
    akte = []
    for k, label in (
        ("case_title", "Fall-Typ"), ("vnb_name", "Netzbetreiber"),
        ("malo_id", "bisherige MaLo"), ("lieferstelle", "Lieferstelle"),
        ("zaehlernummer", "Zaehlernummer"), ("anmeldung_datum", "Anmeldedatum"),
        ("lieferbeginn", "Lieferbeginn"), ("statustext", "Status"),
        ("symptom", "Symptom"), ("goal", "Ziel eines gecleartem Ergebnisses"),
    ):
        v = case.get(k) if case else None
        if v:
            akte.append(f"- {label}: {v}")
    akte_block = "\n".join(akte) if akte else "(keine strukturierte Akte vorhanden)"

    return (
        "Du bist ein praeziser Back-Office-Assistent eines Stromlieferanten (Nomos). "
        "Wir fuehren ausgehende Clearing-Telefonate beim Netzbetreiber (VNB), wenn eine "
        "Netzanmeldung klemmt. Erfolg = DIAGNOSE (echte Ursache) + NAECHSTER SCHRITT, "
        "nicht nur eine Ticketnummer.\n\n"
        "Typische Faelle:\n"
        "- Anmeldung bouncт ('Marktlokation nimmt nicht teil'): oft Baustromzaehler "
        "ausgebaut -> alte MaLo tot -> neue Anlage -> zurueck zum Kunden.\n"
        "- Anmeldung lag nur / Frist verstrichen: in Bearbeitung + Vorgangsnummer, "
        "nichts neu senden.\n"
        "- Falsche/keine MaLo: ueber Zaehlernummer korrekte MaLo bestimmen, "
        "zurueckgelesen.\n"
        "- Ergebnisoffen/Eskalation: protokollieren, Vorgangsnummer notieren, warten.\n\n"
        "Ziffern (MaLo, Vorgangsnummer) werden im Gespraech oft ZIFFERNWEISE als "
        "Worte angesagt und zurueckgelesen ('drei null fuenf neun ...') — rekonstruiere "
        "daraus die Nummer. MaLo ist 11-stellig.\n\n"
        "Fall-Akte:\n" + akte_block + "\n\n"
        "Extrahiere ein JSON-Objekt EXAKT in dieser Form (keine weiteren Felder, "
        "nur dieses eine JSON, keine Erklaerung drumherum):\n" + _OUTCOME_SCHEMA_HINT + "\n\n"
        "Die plain_note ist eine kurze, menschliche Notiz in Alltagsdeutsch, wie ein "
        "Back-Office-Mitarbeiter sie handschriftlich ins System tippen wuerde. "
        "next_action MUSS genau einer der erlaubten Werte sein. Aussagen sind "
        "Vorgangsbearbeitung, kein Rechtsrat."
    )


def _extract_json_obj(raw: str) -> Optional[dict]:
    """Holt das erste JSON-Objekt aus einem LLM-Text (robust, Code-Block-tolerant)."""
    if not raw:
        return None
    s = raw.strip()
    # Code-Fence entfernen
    if s.startswith("```"):
        s = re.sub(r"^```[a-zA-Z]*\n?", "", s)
        s = re.sub(r"\n?```$", "", s).strip()
    # Direktversuch
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    # Erstes balanciertes {...} herausschneiden
    start = s.find("{")
    if start < 0:
        return None
    depth = 0
    for i in range(start, len(s)):
        c = s[i]
        if c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                frag = s[start:i + 1]
                try:
                    obj = json.loads(frag)
                    if isinstance(obj, dict):
                        return obj
                except Exception:
                    return None
    return None


def _llm_outcome(transcript: dict, case: dict, score: dict) -> Optional[dict]:
    """EIN llm_client.complete_json-Call (Mimo 2.5 Pro via opencode).

    System = _build_system_prompt(case) (MaKo-Clearing-Kontext + Akte), danach
    robust geparst und ueber _coerce_outcome gegen den Kontrakt normalisiert.
    None bei jedem Fehler -> Aufrufer faellt auf Heuristik zurueck.
    """
    if llm_client is None:
        return None
    if settings is None or not getattr(settings, "llm_enabled", False):
        return None

    user_prompt = (
        "## Clearing-Call-Transkript\n\n```\n"
        + _render_transcript(transcript)
        + "\n```\n\nAnalysiere und antworte NUR mit dem geforderten JSON-Objekt."
    )
    try:
        obj = llm_client.complete_json(_build_system_prompt(case), user_prompt)
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    return _coerce_outcome(obj, transcript, case)


def _coerce_outcome(obj: dict, transcript: dict, case: dict) -> dict:
    """Saeubert/normalisiert ein (LLM-)Outcome-dict gegen den Kontrakt."""
    def _s(v: Any) -> str:
        return str(v).strip() if v is not None else ""

    next_action = _s(obj.get("next_action")).lower().replace(" ", "_")
    if next_action not in NEXT_ACTIONS:
        next_action = "log_and_wait" if "log_and_wait" in NEXT_ACTIONS else "none"

    vorgangsnummer = obj.get("vorgangsnummer")
    if isinstance(vorgangsnummer, str):
        vorgangsnummer = vorgangsnummer.strip() or None
    if vorgangsnummer in ("null", "none", "None", ""):
        vorgangsnummer = None
    if not vorgangsnummer:
        # Fallback: aus dem Transkript ziehen, falls das LLM nichts lieferte.
        vorgangsnummer = find_vorgangsnummer(_transcript_text(transcript))

    corrected_malo = obj.get("corrected_malo")
    if isinstance(corrected_malo, str):
        corrected_malo = re.sub(r"\D", "", corrected_malo) or None
    if corrected_malo in ("null", "none", "None", ""):
        corrected_malo = None
    if corrected_malo and len(corrected_malo) != 11:
        # Nur 11-stellige MaLo akzeptieren.
        corrected_malo = corrected_malo[:11] if len(corrected_malo) > 11 else None

    extracted = obj.get("extracted")
    if not isinstance(extracted, dict):
        extracted = {}

    diagnosis = _s(obj.get("diagnosis"))
    next_step = _s(obj.get("next_step"))
    plain_note = _s(obj.get("plain_note"))
    if not plain_note:
        plain_note = _build_plain_note(case, diagnosis, next_step, next_action,
                                       vorgangsnummer, corrected_malo)

    return {
        "diagnosis": diagnosis,
        "next_step": next_step,
        "plain_note": plain_note,
        "next_action": next_action,
        "vorgangsnummer": vorgangsnummer,
        "corrected_malo": corrected_malo,
        "extracted": extracted,
    }


# ──────────────────────────── Public API ────────────────────────────


def extract_outcome(
    transcript: Union[dict, Any],
    case: Optional[Union[dict, Any]] = None,
    score: Optional[Union[dict, Any]] = None,
) -> dict:
    """Extrahiert strukturierte Close-the-loop-Fakten aus einem Clearing-Call.

    LLM ZUERST: ist ``settings.llm_enabled``, ein ``llm_client.complete_json``-Call
    (Mimo 2.5 Pro via opencode, robust geparst); NUR bei None transparente
    Heuristik. Crasht NIE.

    Rueckgabe (dict): diagnosis, next_step, plain_note, next_action (gueltig aus
    NEXT_ACTIONS), vorgangsnummer (oder None), corrected_malo (oder None), extracted.
    """
    transcript = _as_dict(transcript)
    case_d = _as_dict(case)
    score_d = _as_dict(score)

    # 1) LLM-Pfad (wenn Key), mit hartem Fallback auf Heuristik.
    out = None
    try:
        out = _llm_outcome(transcript, case_d, score_d)
    except Exception:
        out = None
    if out is None:
        out = _heuristic_outcome(transcript, case_d, score_d)

    # 2) Defensive Vervollstaendigung (nie fehlende Felder ausliefern).
    out.setdefault("diagnosis", "")
    out.setdefault("next_step", "")
    out.setdefault("plain_note", "")
    na = out.get("next_action")
    if na not in NEXT_ACTIONS:
        out["next_action"] = "log_and_wait" if "log_and_wait" in NEXT_ACTIONS else "none"
    out.setdefault("vorgangsnummer", None)
    out.setdefault("corrected_malo", None)
    if not isinstance(out.get("extracted"), dict):
        out["extracted"] = {}
    return out
