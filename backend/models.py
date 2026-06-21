"""VoltVoice — geteilte Datenkontrakte (pydantic v2).

Single Source of Truth fuer alle Backend-Module und die API. Bau-Agenten importieren
aus dieser Datei und definieren diese Typen NICHT neu.
"""
from __future__ import annotations

from enum import Enum
from typing import Optional, Literal

from pydantic import BaseModel, Field


# ──────────────────────────── Enums ────────────────────────────

class CaseType(str, Enum):
    kundenidentifikation = "kundenidentifikation"
    kuendigungsbestaetigung = "kuendigungsbestaetigung"
    netzanmeldung = "netzanmeldung"
    maluident_fallback = "maluident_fallback"


class CaseStatus(str, Enum):
    neu = "neu"
    in_arbeit = "in_arbeit"
    identifiziert = "identifiziert"
    bestaetigt = "bestaetigt"
    human_review = "human_review"
    abgebrochen = "abgebrochen"
    dropped = "dropped"


class ConfidenceLevel(str, Enum):
    A = "A"            # eindeutig identifiziert — Aktion erlaubt
    B = "B"            # wahrscheinlich — Freigabe/Zusatzabfrage
    C = "C"            # unsicher — Eskalation
    REJECT = "REJECT"  # kein Match


class VollmachtForm(str, Enum):
    textform = "textform"
    muendlich = "muendlich"
    none = "none"


# ──────────────────────────── Stammdaten ────────────────────────────

class Address(BaseModel):
    street: str = ""
    house_no: str = ""
    zip: str = ""
    city: str = ""


class CustomerRecord(BaseModel):
    """Wechselwilliger Kunde unseres Auftraggebers (neuer Lieferant)."""
    customer_id: str
    name: str
    birthdate: Optional[str] = None              # ISO yyyy-mm-dd
    address: Address = Field(default_factory=Address)
    malo_id: Optional[str] = None                # 11-stellig
    meter_number: Optional[str] = None           # Zaehlernummer
    contract_account: Optional[str] = None       # Vertragskontonummer beim Altlieferanten
    old_supplier_code: Optional[str] = None      # BDEW-Code Altlieferant
    new_supplier_code: Optional[str] = None      # BDEW-Code neuer Lieferant
    email: Optional[str] = None
    phone: Optional[str] = None
    vollmacht_form: VollmachtForm = VollmachtForm.none
    vollmacht_ref: Optional[str] = None          # Referenz-ID der Vollmachtsurkunde
    pin_secret: Optional[str] = None             # Geheimnis fuer DSGVO-Auth (Art. 32)


class MaLuRecord(BaseModel):
    """Marktlokation beim Netzbetreiber (MaLuIdent-Trefferliste)."""
    malo_id: str                                 # 11-stellig
    melo_id: Optional[str] = None                # 33-stellig
    address: Address = Field(default_factory=Address)
    meter_number: Optional[str] = None
    name: Optional[str] = None
    nb_code: Optional[str] = None                # BDEW-Code Netzbetreiber
    energy_direction: Literal["entnahme", "einspeisung"] = "entnahme"


class BDEWPartner(BaseModel):
    """Marktpartner: Lieferant (LF) oder Netzbetreiber (NB)."""
    bdew_code: str
    name: str
    role: Literal["LF", "NB"]
    phone: Optional[str] = None
    email: Optional[str] = None


# ──────────────────────────── Triangulation ────────────────────────────

class TriangulationInput(BaseModel):
    malo_id: Optional[str] = None
    meter_number: Optional[str] = None
    name: Optional[str] = None
    birthdate: Optional[str] = None
    address: Optional[Address] = None
    contract_account: Optional[str] = None


class FieldMatch(BaseModel):
    field: str
    provided: Optional[str] = None
    matched_value: Optional[str] = None
    similarity: float = 0.0
    ok: bool = False


class TriangulationResult(BaseModel):
    confidence_level: ConfidenceLevel
    score: float = 0.0
    matched_fields: list[FieldMatch] = Field(default_factory=list)
    malo_id: Optional[str] = None
    candidate_count: int = 0
    recommended_action: str = ""
    reasoning: str = ""


# ──────────────────────────── Rechtsgraph ────────────────────────────

class LegalRule(BaseModel):
    rule_id: str                                 # z.B. "R07"
    fact: str
    norm: str
    result: str = ""
    gate: Optional[str] = None                   # Entscheidungsfrage, None wenn reine Folge
    edges: dict[str, str] = Field(default_factory=dict)   # outcome -> next rule_id
    tags: list[str] = Field(default_factory=list)


class LegalQueryResult(BaseModel):
    topic: str
    path: list[str] = Field(default_factory=list)        # traversierte rule_ids
    norms: list[str] = Field(default_factory=list)
    claim: str = ""
    summary: str = ""
    talking_points: list[str] = Field(default_factory=list)   # was der Agent sagen kann
    citations: list[str] = Field(default_factory=list)        # Normen + Quellen
    confidence: Literal["a", "b", "c"] = "b"


# ──────────────────────────── MaKo-Prozesswissen (Clearing-Calls) ────────────────────────────

class MaKoResult(BaseModel):
    """Ergebnis der MaKo-Wissensabfrage zu einem Fehlerbild/Symptom."""
    symptom: str
    likely_diagnosis: str = ""
    diagnosis_hypotheses: list[str] = Field(default_factory=list)
    next_steps: list[str] = Field(default_factory=list)
    talking_points: list[str] = Field(default_factory=list)    # was der Agent am Telefon sagt
    glossary: dict = Field(default_factory=dict)               # Term -> Klartext (CHEATSHEET)
    path: list[str] = Field(default_factory=list)              # traversierte mako_rule-ids


# ──────────────────────────── Scoring ────────────────────────────

SCORE_DIMS: list[str] = [
    "identifikations_konfidenz",   # wie sicher ist die Identifikation gediehen
    "rechtsgrundlage_staerke",     # wie gut wurde die Rechtsgrundlage genannt/akzeptiert
    "sachbearbeiter_kooperation",  # Kooperationsgrad der Gegenseite
    "eskalations_risiko",          # Risiko, dass das Gespraech kippt (monoton_strict)
    "einwilligung_erhalten",       # wurde Bestaetigung/Mail-Zusage erreicht
]

# Kategoriale Dimension (kein 0-100): Art des Haupteinwands der Gegenseite
EINWAND_TYPEN: list[str] = [
    "keiner", "vollmacht", "nur_schriftlich", "datenschutz",
    "identitaet_unklar", "zustaendigkeit", "grundsaetzliche_ablehnung",
]


class DimScore(BaseModel):
    dim: str
    score: int = 0                # 0..100
    reasoning: str = ""


class CallScore(BaseModel):
    case_id: Optional[str] = None
    transcript_id: Optional[str] = None
    dims: list[DimScore] = Field(default_factory=list)
    einwand_typ: str = "keiner"
    overall_risk: int = 0         # 0..100
    recommended_path: list[str] = Field(default_factory=list)  # move_types
    summary: str = ""


# ──────────────────────────── Transkript ────────────────────────────

class Turn(BaseModel):
    role: Literal["agent", "counterpart", "system"]
    text: str
    ts: float = 0.0
    state_id: Optional[str] = None     # Strategie-Zustand als der Agent sprach
    move_type: Optional[str] = None    # gewaehlter Zug


class CallTranscript(BaseModel):
    transcript_id: str
    case_id: Optional[str] = None
    scenario: Optional[str] = None     # Counterpart-Variante (kooperativ/skeptisch/...)
    turns: list[Turn] = Field(default_factory=list)
    meta: dict = Field(default_factory=dict)


# ──────────────────────────── Outcome ────────────────────────────

OUTCOME_CLASSES: list[str] = [
    # Clearing-Calls Netzbetreiber (Nomos-Task)
    "diagnose_neue_anlage",          # Zähler ausgebaut/Baustrom -> neue Anlage, zurück zum Kunden
    "malo_korrigiert",               # korrekte MaLo erhalten + zurückgelesen
    "in_bearbeitung_vorgangsnummer", # Anmeldung lag nur, jetzt in Bearbeitung + Vorgangsnummer
    "eskaliert_warten",             # Clerk eskaliert intern, Rückmeldung zugesagt (Vorgangsnummer notiert)
    "ergebnisoffen",                # kein klares Ergebnis, korrekt protokolliert
    # Altlieferanten-/Kündigungs-Dimension (zweite Produktlinie)
    "bestaetigt", "vollmacht_verlangt", "nur_schriftlich",
    "identifikation_gescheitert", "abgelehnt", "human_review",
]

# Maschinelle Folgeaktion nach dem Call (Close-the-loop)
NEXT_ACTIONS: list[str] = [
    "write_malo",            # korrigierte MaLo ins System schreiben
    "resubmit_registration", # Netzanmeldung neu senden (gegen korrigierte MaLo)
    "create_new_anlage",     # neue Anlage anlegen lassen
    "email_customer",        # E-Mail-Agent: Kunde kontaktieren
    "log_and_wait",          # Vorgangsnummer notieren, auf Rückmeldung warten
    "human_review",          # an Mensch übergeben
    "none",
]


class CallOutcome(BaseModel):
    case_id: Optional[str] = None
    transcript_id: Optional[str] = None
    won: bool = False
    outcome_class: str = ""           # einer aus OUTCOME_CLASSES
    path: list[str] = Field(default_factory=list)          # Sequenz move_types
    success_edges: list[str] = Field(default_factory=list) # edge_ids auf Erfolgspfad
    failure_edges: list[str] = Field(default_factory=list) # edge_ids auf Verlustpfad
    mail_required: bool = True
    summary: str = ""
    # Close-the-loop: strukturierte Extraktion + Folgeaktion
    diagnosis: str = ""                                       # echte Ursache in Klartext
    next_step: str = ""                                       # vereinbarter naechster Schritt
    plain_note: str = ""                                      # Back-Office-Notiz (Alltagssprache)
    next_action: str = "none"                                # einer aus NEXT_ACTIONS
    vorgangsnummer: Optional[str] = None                     # ggf. erhaltene Vorgangs-/Referenznummer
    corrected_malo: Optional[str] = None                     # ggf. korrigierte MaLo (write_malo)
    extracted: dict = Field(default_factory=dict)            # weitere strukturierte Fakten


# ──────────────────────────── Nachfass-Mail ────────────────────────────

class FollowupMail(BaseModel):
    case_id: Optional[str] = None
    to: Optional[str] = None
    subject: str = ""
    body: str = ""
    kind: str = "bestaetigung_erbitten"


# ──────────────────────────── Case (Workflow-Entry) ────────────────────────────

class Case(BaseModel):
    case_id: str
    customer_id: str
    type: CaseType
    status: CaseStatus = CaseStatus.neu
    autonomy_level: int = 0           # 0=Human-Review+Mail ... 3=autonom
    counterpart_code: Optional[str] = None   # BDEW-Code Altlieferant/NB
    created_at: float = 0.0
    triangulation: Optional[TriangulationResult] = None
    transcript_id: Optional[str] = None
    score: Optional[CallScore] = None
    outcome: Optional[CallOutcome] = None
    followup_mail: Optional[FollowupMail] = None
    notes: str = ""
    tags: list[str] = Field(default_factory=list)
    # Clearing-Call-Kontext (aus fixtures.json / Fall-Akte; optional)
    case_title: Optional[str] = None
    vnb_name: Optional[str] = None              # Netzbetreiber, der angerufen wird
    malo_id: Optional[str] = None
    lieferstelle: Optional[str] = None
    zaehlernummer: Optional[str] = None
    anmeldung_datum: Optional[str] = None
    lieferbeginn: Optional[str] = None
    statustext: Optional[str] = None
    symptom: Optional[str] = None              # was schiefging (Klartext)
    goal: Optional[str] = None                 # was ein gecleartes Ergebnis waere
