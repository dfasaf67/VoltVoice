"""VoltVoice — Modul K: ElevenLabs-Router (Prefix /api/elevenlabs).

Server-seitige Endpunkte, die den ElevenLabs-API-Key schuetzen und dem Frontend
das Starten einer Conversational-AI-Session ermoeglichen:

- GET  /api/elevenlabs/signed-url   -> Signed URL fuer WebSocket-Session
- GET  /api/elevenlabs/token        -> WebRTC-Conversation-Token
- POST /api/elevenlabs/provision-agent -> legt den Agenten an (create) bzw. updatet
- GET  /api/elevenlabs/agent-config -> build_agent_config() zum Anschauen/Pitch

Degradation ohne Key (Spec 06 §E): signed-url und token liefern HTTP 200 mit
{... : null, "mode": "replay"}, sodass das Frontend sauber auf den Replay-Modus
faellt. provision-agent liefert 503 mit klarer Meldung (ohne Key kein Live-Agent).
Alle httpx-Fehler werden gefangen — NIE crashen.
"""
from __future__ import annotations

import hashlib
import os
import re
from typing import Any, Optional

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response

try:
    import httpx
except Exception:  # pragma: no cover - httpx sollte vorhanden sein
    httpx = None  # type: ignore

from config import settings
from routers.agent_config import build_agent_config

router = APIRouter(prefix="/api/elevenlabs", tags=["elevenlabs"])

_TIMEOUT = 15.0


# ──────────────────────────── Helfer ────────────────────────────


def _xi_headers(json_body: bool = False) -> dict:
    headers = {"xi-api-key": settings.ELEVENLABS_API_KEY}
    if json_body:
        headers["Content-Type"] = "application/json"
    return headers


def _base() -> str:
    return (settings.ELEVENLABS_BASE or "https://api.elevenlabs.io").rstrip("/")


# ──────────────────────────── TTS (Sim-Anruf-Stimmen) ────────────────────────────

_TTS_CACHE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "data", "tts_cache")
# Zwei Stimmen: Agent (VoltVoice) vs. Gegenseite (Sachbearbeiter:in). Premade-Voices,
# auf jedem ElevenLabs-Account verfuegbar; per ENV ueberschreibbar.
_AGENT_VOICE = settings.ELEVENLABS_VOICE_ID or "EXAVITQu4vr4xnSDxMaL"          # Sarah
_COUNTERPART_VOICE = os.getenv("ELEVENLABS_VOICE_COUNTERPART", "AZnzlk1XvdvUeBnXmlld")  # Domi
_TTS_MODEL = os.getenv("ELEVENLABS_TTS_MODEL", "eleven_flash_v2_5")            # multilingual, schnell


# ──────────────────────────── Umlaut-Normalisierung (vor TTS) ────────────────────────────
#
# Problem: Im Domaenen-Text tauchen ASCII-Transliterationen auf (zurueck, ueber,
# fuer, …). ElevenLabs spricht dann woertlich "z-u-r-u-e-c-k" bzw. "ae" als zwei
# Buchstaben. Loesung: VOR der Synthese gezielt zurueck-mappen — aber NUR an einer
# kuratierten Liste von Woertern/Mustern mit Wortgrenzen, damit echte Woerter mit
# 'ae/oe/ue' (aktuell, Duell, individuell, Poesie, Koeffizient, Aerodynamik,
# Israel, Vollmacht, …) NICHT zerstoert werden.
#
# Defensiv & idempotent: Wer bereits echte Umlaute schickt, wird nicht angefasst
# (die Muster matchen nur die ASCII-Form). Gross-/Kleinschreibung wird bei den
# generischen Endungen erhalten.

# 1) Feste, ganze Woerter / Stamm-Muster der Domaene. Jeder Eintrag: (regex, ersatz).
#    \b-Grenzen verhindern Treffer mitten in laengeren Woertern.
_UMLAUT_WORD_RULES: list[tuple[str, str]] = [
    # haeufige Funktionswoerter
    (r"\bueber\b", "über"),
    (r"\bUeber\b", "Über"),
    (r"\bfuer\b", "für"),
    (r"\bFuer\b", "Für"),
    (r"\bzurueck(\w*)", r"zurück\1"),   # zurueck, zuruecklesen, zurueckrufen, zurueckmelden
    (r"\bZurueck(\w*)", r"Zurück\1"),
    (r"\bwaehrend\b", "während"),
    (r"\bWaehrend\b", "Während"),
    (r"\bgemaess\b", "gemäß"),
    (r"\bGemaess\b", "Gemäß"),
    (r"\bnaemlich\b", "nämlich"),
    (r"\bNaemlich\b", "Nämlich"),
    (r"\bspaeter\b", "später"),
    (r"\bSpaeter\b", "Später"),
    (r"\bungefaehr\b", "ungefähr"),
    (r"\bUngefaehr\b", "Ungefähr"),
    (r"\bvonnoeten\b", "vonnöten"),
    # Stamm-Muster (mit beliebiger Endung) — \b nur am Wortanfang, danach \w*
    (r"\bkoenn(\w*)", r"könn\1"),     # koennen, koennte, koennten
    (r"\bKoenn(\w*)", r"Könn\1"),
    (r"\bmoecht(\w*)", r"möcht\1"),   # moechte, moechten, moechtest
    (r"\bMoecht(\w*)", r"Möcht\1"),
    (r"\bmuess(\w*)", r"müss\1"),     # muessen, muesste
    (r"\bMuess(\w*)", r"Müss\1"),
    (r"\bmoegl(\w*)", r"mögl\1"),     # moeglich, moeglichkeit
    (r"\bMoegl(\w*)", r"Mögl\1"),
    (r"\bnaechst(\w*)", r"nächst\1"), # naechste, naechsten
    (r"\bNaechst(\w*)", r"Nächst\1"),
    (r"\btaeglich(\w*)", r"täglich\1"),
    (r"\bTaeglich(\w*)", r"Täglich\1"),
    (r"\bpruef(\w*)", r"prüf\1"),     # pruefen, pruefung
    (r"\bPruef(\w*)", r"Prüf\1"),
    (r"\bzustaend(\w*)", r"zuständ\1"),  # zustaendig, zustaendigkeit
    (r"\bZustaend(\w*)", r"Zuständ\1"),
    # Domaene: Klaerfall / Klaerung / Netzbetreiber-Kontext
    (r"\bklaer(\w*)", r"klär\1"),     # klaeren, klaerung, klaerfall
    (r"\bKlaer(\w*)", r"Klär\1"),     # Klaerung, Klaerfall, Klaerung
    (r"\bgespraech(\w*)", r"gespräch\1"),
    (r"\bGespraech(\w*)", r"Gespräch\1"),
    (r"\bvertraeg(\w*)", r"verträg\1"),   # vertraege, vertraeglich
    (r"\bVertraeg(\w*)", r"Verträg\1"),
    (r"\banschluss(\w*)", r"anschluss\1"),  # no-op-Schutz: bleibt
    (r"\bzaehler(\w*)", r"zähler\1"),     # zaehler, zaehlerstand, zaehlernummer
    (r"\bZaehler(\w*)", r"Zähler\1"),
    (r"\bzaehl(\w+)", r"zähl\1"),         # zaehlt, zaehlung (nach Zaehler-Regel)
    (r"\bZaehl(\w+)", r"Zähl\1"),
    (r"\bgeschaeft(\w*)", r"geschäft\1"),
    (r"\bGeschaeft(\w*)", r"Geschäft\1"),
    (r"\baenderung(\w*)", r"änderung\1"),
    (r"\bAenderung(\w*)", r"Änderung\1"),
    (r"\baender(\w*)", r"änder\1"),       # aendern, aendert
    (r"\bAender(\w*)", r"Änder\1"),
    (r"\bbestaetig(\w*)", r"bestätig\1"), # bestaetigen, bestaetigung
    (r"\bBestaetig(\w*)", r"Bestätig\1"),
    (r"\berklaer(\w*)", r"erklär\1"),     # erklaeren, erklaerung
    (r"\bErklaer(\w*)", r"Erklär\1"),
    (r"\bmaerkt(\w*)", r"märkt\1"),
    (r"\bMaerkt(\w*)", r"Märkt\1"),
    (r"\bgueltig(\w*)", r"gültig\1"),     # gueltig, gueltigkeit, ungueltig faengt unten
    (r"\bGueltig(\w*)", r"Gültig\1"),
    (r"\bungueltig(\w*)", r"ungültig\1"),
    (r"\bschluess(\w*)", r"schlüss\1"),   # schluessel
    (r"\bSchluess(\w*)", r"Schlüss\1"),
    (r"\bgruess(\w*)", r"grüß\1"),        # gruessen -> gruess -> grüß? behutsam: nur Stamm
    (r"\bGruess(\w*)", r"Grüß\1"),
    (r"\bverfuegbar(\w*)", r"verfügbar\1"),
    (r"\bVerfuegbar(\w*)", r"Verfügbar\1"),
    (r"\bverfueg(\w*)", r"verfüg\1"),     # verfuegung, verfuegen
    (r"\bVerfueg(\w*)", r"Verfüg\1"),
    (r"\beinfuehr(\w*)", r"einführ\1"),
    (r"\bEinfuehr(\w*)", r"Einführ\1"),
    (r"\bausfuehr(\w*)", r"ausführ\1"),
    (r"\bAusfuehr(\w*)", r"Ausführ\1"),
    (r"\bdurchfuehr(\w*)", r"durchführ\1"),
    (r"\bDurchfuehr(\w*)", r"Durchführ\1"),
    (r"\bfuehr(\w*)", r"führ\1"),     # fuehren, fuehrt (nach den Praefix-Regeln)
    (r"\bFuehr(\w*)", r"Führ\1"),
    (r"\bbenoetig(\w*)", r"benötig\1"),   # benoetigen, benoetigt
    (r"\bBenoetig(\w*)", r"Benötig\1"),
    # ── Audit-Nachzügler: a2a/live-Tokens, die die enge \b-Whitelist verfehlt hat ──
    (r"\bbevollmaecht(\w*)", r"bevollmächt\1"),  # bevollmaechtigt, bevollmaechtigte
    (r"\bBevollmaecht(\w*)", r"Bevollmächt\1"),
    (r"\bvollmaecht(\w*)", r"vollmächt\1"),      # vollmaechtigen (ohne Praefix)
    (r"\bVollmaecht(\w*)", r"Vollmächt\1"),
    (r"\bgehoer(\w*)", r"gehör\1"),               # gehoert, gehoeren, gehoerig
    (r"\bGehoer(\w*)", r"Gehör\1"),
    (r"\bhoer(\w*)", r"hör\1"),                   # hoeren, Wiederhoeren faengt der Compound unten
    (r"\bHoer(\w*)", r"Hör\1"),
    (r"\bstoer(\w*)", r"stör\1"),                 # stoeren, Stoerung, gestoert
    (r"\bStoer(\w*)", r"Stör\1"),
    (r"\bauskuenft(\w*)", r"auskünft\1"),         # auskuenfte
    (r"\bAuskuenft(\w*)", r"Auskünft\1"),
    (r"\bauskunft(\w*)", r"auskunft\1"),          # no-op-Schutz: 'u' bleibt 'u'
    (r"\bmueh(\w*)", r"müh\1"),                   # muehe, muehevoll, bemuehen faengt unten
    (r"\bMueh(\w*)", r"Müh\1"),
    (r"\bbemueh(\w*)", r"bemüh\1"),               # bemuehen, bemueht
    (r"\bBemueh(\w*)", r"Bemüh\1"),
    (r"\bueblich(\w*)", r"üblich\1"),             # ueblich, ueblicherweise
    (r"\bUeblich(\w*)", r"Üblich\1"),
    (r"\bueb(en|t|te|ung|ungen)\b", r"üb\1"),     # ueben/uebt/uebung (eng, schuetzt 'ueber' davor schon gemappt)
    (r"\bUeb(en|t|te|ung|ungen)\b", r"Üb\1"),
    # Zahlwoerter
    (r"\bfuenf(\w*)", r"fünf\1"),                 # fuenf, fuenfzig, fuenfzehn, fuenfte
    (r"\bFuenf(\w*)", r"Fünf\1"),
    (r"\bdreissig(\w*)", r"dreißig\1"),           # ss -> ß
    (r"\bDreissig(\w*)", r"Dreißig\1"),
    (r"\bzwanzig(\w*)", r"zwanzig\1"),            # no-op-Schutz
    (r"\bvierzig(\w*)", r"vierzig\1"),            # no-op-Schutz
    # ── Nachzügler 2: häufige ä-Stämme (Demo-Fall: "hängende Netzanmeldung") ──
    (r"\bhaeng(\w*)", r"häng\1"),                 # haengende, haengt, haengen, haengig
    (r"\bHaeng(\w*)", r"Häng\1"),
    (r"\bfaell(\w*)", r"fäll\1"),                 # faellt, faellig, Faelle
    (r"\bFaell(\w*)", r"Fäll\1"),
    (r"\bhaelt\b", r"hält"),                      # haelt
    (r"\bHaelt\b", r"Hält"),
    (r"\bwaere(n|st)?\b", r"wäre\1"),             # waere, waeren (NICHT 'waehrend')
    (r"\bWaere(n|st)?\b", r"Wäre\1"),
    (r"\bhaett(\w*)", r"hätt\1"),                 # haette, haetten
    (r"\bHaett(\w*)", r"Hätt\1"),
    (r"\bspaet(\w*)", r"spät\1"),                 # spaeter, spaetestens
    (r"\bSpaet(\w*)", r"Spät\1"),
    (r"\bnaeml(\w*)", r"näml\1"),                 # naemlich
    (r"\bNaeml(\w*)", r"Näml\1"),
    (r"\bzusaetz(\w*)", r"zusätz\1"),             # zusaetzlich
    (r"\bZusaetz(\w*)", r"Zusätz\1"),
    (r"\baehnlich(\w*)", r"ähnlich\1"),           # aehnlich
    (r"\bAehnlich(\w*)", r"Ähnlich\1"),
    (r"\bhaeuf(\w*)", r"häuf\1"),                 # haeufig
    (r"\bHaeuf(\w*)", r"Häuf\1"),
    (r"\bwaehl(\w*)", r"wähl\1"),                 # waehlen, waehlt (NICHT 'waehrend')
    (r"\bWaehl(\w*)", r"Wähl\1"),
]

# 1b) COMPOUND-Treffer: dieselben Domaenen-Staemme auch INNERHALB laengerer
#     Komposita (nicht nur am Wortanfang). Ein vorangehender Klein-/Grossbuchstabe
#     (?<=\w) heisst: wir sind in einem Wort. So greift z.B. ...zaehler ->
#     ...zähler in Baustromzaehler/Zaehlernummer und ...hoeren in Wiederhoeren,
#     ...zurueck in zuruecklesen. Bewusst NUR sehr eindeutige Domaenen-Staemme,
#     damit echte ae/oe/ue-Woerter (aktuell, Duell, individuell, Poesie, Feuer,
#     teuer, neue, manuell, Israel) nicht getroffen werden — keiner enthaelt diese
#     Staemme als Teilstring.
_UMLAUT_COMPOUND_RULES: list[tuple[str, str]] = [
    (r"(?<=\w)zaehler", "zähler"),     # Baustromzaehler, Hauptzaehler, Zaehlernummer
    (r"(?<=\w)zaehlung", "zählung"),
    (r"(?<=\w)hoeren", "hören"),       # Wiederhoeren, Zuhoeren
    (r"(?<=\w)hoerig", "hörig"),
    (r"(?<=\w)zurueck", "zurück"),     # zuruecklesen, zurueckrufen, zurueckmelden
    (r"(?<=\w)gespraech", "gespräch"), # Beratungsgespraech, Telefongespraech
    (r"(?<=\w)pruef", "prüf"),         # nachpruefen, ueberpruefen
    (r"(?<=\w)fuehr", "führ"),         # durchfuehren faengt schon oben, hier Komposita
    (r"(?<=\w)stoer", "stör"),         # Netzstoerung
    (r"(?<=\w)maessig", "mäßig"),      # ordnungsgemaessig faengt Suffix; Komposita
    (r"(?<=\w)dreissig", "dreißig"),   # einunddreissig
    (r"(?<=\w)fuenf", "fünf"),         # einundfuenfzig
    (r"(?<=\w)haeng", "häng"),         # abhaengig, zusammenhaengen, aufhaengen
    (r"(?<=\w)faell", "fäll"),         # zerfaellt, ausfaellt
    (r"(?<=\w)haelt", "hält"),         # enthaelt, behaelt, unterhaelt
]

# 2) Wenige sichere generische Endungen. Nur am WORTENDE (\b danach), damit
#    Wortmitten (z.B. "Duell", "aktuell", "individuell", "Koeffizient") unberuehrt
#    bleiben. Gross/Klein via re.IGNORECASE + Erhaltung ueber Lambda nicht noetig,
#    da Endungen klein sind.
_UMLAUT_SUFFIX_RULES: list[tuple[str, str]] = [
    (r"aetig\b", "ätig"),    # taetig -> faengt schon oben; defensiv
    (r"maessig\b", "mäßig"), # regelmaessig, planmaessig
    (r"haeuser\b", "häuser"),
    (r"staedt(e|en)?\b", r"städt\1"),  # staedte, staedten
]

# Kompilierte Regeln (einmalig)
_COMPILED_WORD: list[tuple[re.Pattern, str]] = [
    (re.compile(pat), rep) for pat, rep in _UMLAUT_WORD_RULES
]
_COMPILED_COMPOUND: list[tuple[re.Pattern, str]] = [
    (re.compile(pat), rep) for pat, rep in _UMLAUT_COMPOUND_RULES
]
_COMPILED_SUFFIX: list[tuple[re.Pattern, str]] = [
    (re.compile(pat), rep) for pat, rep in _UMLAUT_SUFFIX_RULES
]


# ──────────────────────────── Ziffern-Pausen (ID-Nummern vorlesen) ────────────────────────────
#
# Problem: MaLo (11-stellig), Marktpartner-/Markt­lokations-ID, Zaehlernummer u.a.
# wurden von ElevenLabs als EINE grosse Zahl "gerappt" (50312478901 -> in 2.4s am
# Stueck) statt Ziffer fuer Ziffer. Fuer eine Telefon-Identifikation muss der
# Mensch jede Ziffer mitschreiben koennen — es braucht hoerbare Pausen.
#
# Recherche (gemessen 21.06.2026 gegen die Live-API mit eleven_flash_v2_5):
#   - SSML <break time="x.xs"/> WIRD von eleven_flash_v2_5 UND eleven_multilingual_v2
#     honoriert (nur Eleven v3 unterstuetzt es NICHT — dort gaebe es [pause]-Tags).
#     Quellen: ElevenLabs Help "How can I add pauses?" + Docs "Best practices"
#     (text-to-speech) + "Do pauses and SSML phoneme tags work with the API?".
#   - Das oft genannte "DMX-Format" existiert bei ElevenLabs NICHT (DMX ist ein
#     Buehnenlicht-Protokoll) — gemeint war SSML <break>. Belegt: keine ElevenLabs-
#     Quelle kennt "DMX"; die offizielle Pausen-Syntax ist ausschliesslich <break>.
#   - Messung (MaLo "50312478901", flash_v2_5):
#       plain  2.40s (am Stueck)  |  0.25s-break/Ziffer 8.20s mit 12 echten
#       Stille-Luecken (ffmpeg silencedetect). Komma/Bindestrich nur ~3.6s (zu schwach).
#   - Caveat der Docs: SEHR viele Breaks pro Generierung koennen instabil werden;
#     0.25s pro Ziffer + Gruppierung bleibt im stabilen Bereich (gemessen sauber).
#
# Methode: SSML <break> zwischen die Ziffern setzen — eine API-Anfrage, voll
# Cache-kompatibel (Transform laeuft VOR Cache-Key, wie die Umlaut-Norm). Reiner
# String-Vorgang -> kein Crash ohne Key. Deterministische ffmpeg-Stille-Einfuegung
# waere modellunabhaengig, kostet aber N+1 Calls/Nummer; da <break> beim genutzten
# Modell nachweislich greift, ist der Single-Call-Weg hier robust und guenstiger.

# Pause pro Ziffer. 0.10s ist gemessen noch hoerbar/mitschreibbar, haelt aber den
# Turn kurz: ein 11-stelliger MaLo faellt damit von ~8.2s (0.25s) auf ~3s.
_DIGIT_BREAK = '<break time="0.10s"/>'
# Etwas laengere Pause an Gruppengrenzen (Leerzeichen/Bindestrich/Slash in einer ID).
_GROUP_BREAK = '<break time="0.15s"/>'
# Ab dieser Lauf-Laenge gilt eine Ziffernfolge als "ID-Nummer" (MaLo=11, Zaehler-
# nummer/Marktpartner-ID i.d.R. >=8). 4 faengt auch PLZ/kurze Codes; Jahreszahlen
# (4-stellig) wuerden mitbuchstabiert — daher Schwelle 5, damit "2026"/"1990" als
# Wort gesprochen bleiben, MaLo/Zaehlernummer/IDs aber Ziffer fuer Ziffer kommen.
_ID_MIN_LEN = 5
# Eine "ID" darf intern Gruppentrenner tragen (z.B. "9870 057 700" / "DE-1234-5678").
# Wir matchen einen Block aus Ziffern, optional unterbrochen von einzelnen
# Trennern, mit insgesamt genuegend Ziffern.
_ID_TOKEN = re.compile(r"(?<![\w<])(\d[\d \-/.]*\d|\d)(?![\w>])")


def _spell_digits(token: str) -> str:
    """Wandelt einen erkannten Ziffern-/ID-Token in eine Folge mit SSML-Pausen:
    Ziffern werden einzeln mit <break> getrennt; vorhandene Gruppentrenner werden
    zu etwas laengeren Gruppen-Pausen. Reine Trenner-frei-Zaehlung entscheidet, ob
    es ueberhaupt eine ID ist (>= _ID_MIN_LEN Ziffern)."""
    digits_only = re.sub(r"\D", "", token)
    if len(digits_only) < _ID_MIN_LEN:
        return token  # zu kurz -> normale Aussprache (Jahr, kleine Zahl)
    out: list[str] = []
    for ch in token:
        if ch.isdigit():
            out.append(ch)
            out.append(_DIGIT_BREAK)
        elif ch in " -/.":
            # Gruppengrenze: die letzte Ziffer-Pause durch eine Gruppen-Pause ersetzen
            if out and out[-1] == _DIGIT_BREAK:
                out[-1] = _GROUP_BREAK
            # den Trenner selbst nicht sprechen lassen
        else:
            out.append(ch)
    # abschliessende Pause entfernen (am Token-Ende soll der Satz normal weitergehen)
    if out and out[-1] in (_DIGIT_BREAK, _GROUP_BREAK):
        out.pop()
    return "".join(out)


def insert_digit_pauses(text: str) -> str:
    """Erkennt ID-Nummern / laengere Ziffernfolgen (MaLo, Marktpartner-ID,
    Zaehlernummer …) im Sprechtext und fuegt zwischen den Ziffern echte hoerbare
    Pausen (SSML <break>) ein, damit ElevenLabs sie Ziffer fuer Ziffer statt als
    eine grosse Zahl spricht. Kurze Zahlen (< _ID_MIN_LEN Ziffern, z.B. Jahre)
    bleiben unangetastet. Reiner String-Vorgang, idempotent gegenueber Nicht-IDs.

    BLOCKER-FIX (#2): Pro Aeusserung wird MAXIMAL EINE ID ziffernweise pausiert —
    die LAENGSTE (bei Gleichstand die erste). Weitere IDs werden normal gesprochen.
    Grund: mehrere lange IDs in EINEM Turn (malo+melo+marktpartner+zaehler) mit
    Ziffern-Pausen ergaben 16-38s Audio. Eine ID ziffernweise reicht zum Mitschreiben;
    der Rest laeuft am Stueck. So faellt ein 38s-Turn auf <8s."""
    if not text or not any(c.isdigit() for c in text):
        return text
    # Alle ID-Kandidaten finden und entscheiden, WELCHE eine echte ID ist
    # (>= _ID_MIN_LEN Ziffern). Davon nur die laengste ziffernweise pausieren.
    spans: list[tuple[int, int, int]] = []  # (start, end, digit_count)
    for m in _ID_TOKEN.finditer(text):
        digits = sum(c.isdigit() for c in m.group(0))
        if digits >= _ID_MIN_LEN:
            spans.append((m.start(), m.end(), digits))
    if not spans:
        return text
    # Laengste ID (max Ziffern); bei Gleichstand die erste (kleinster Start).
    target = max(spans, key=lambda s: (s[2], -s[0]))
    start, end, _ = target
    return text[:start] + _spell_digits(text[start:end]) + text[end:]


def normalize_umlauts(text: str) -> str:
    """Wandelt kuratierte ASCII-Transliterationen (ae/oe/ue/ss) in echte Umlaute,
    damit ElevenLabs sie korrekt ausspricht. Defensiv & idempotent: nur die
    gelisteten Woerter/Staemme/Endungen (inkl. Compound-Treffer wie
    Baustromzaehler->Baustromzähler, Wiederhoeren->Wiederhören,
    zuruecklesen->zurücklesen) werden angefasst — echte 'ae/oe/ue'-Woerter
    (aktuell, Duell, individuell, Poesie, Koeffizient, Aerodynamik, Israel,
    Vollmacht, manuell, Feuer, teuer, neue, aktuelle) bleiben unveraendert.
    Reiner Sprechtext."""
    if not text:
        return text
    out = text
    for pat, rep in _COMPILED_WORD:
        out = pat.sub(rep, out)
    for pat, rep in _COMPILED_COMPOUND:
        out = pat.sub(rep, out)
    for pat, rep in _COMPILED_SUFFIX:
        out = pat.sub(rep, out)
    return out


@router.get("/tts")
async def tts(text: str, role: str = "agent", dictate: int = 1) -> Any:
    """Synthetisiert EINEN Gespraechs-Turn mit ElevenLabs (zwei Stimmen: agent /
    counterpart) und cached die mp3 unter data/tts_cache/<sha1>.mp3 — Wiederholung
    kostet nichts mehr. Ohne Key -> 503 (Frontend faellt auf die Browserstimme zurueck).

    Query-Param ``dictate`` (Default 1=an): schaltet die ziffernweisen ID-Pausen.
    dictate=0 spricht ID-Nummern normal (kein <break>) — fuer Turns, in denen keine
    Kennung mitgeschrieben werden muss, bleibt das Audio so maximal kurz."""
    t = (text or "").strip()
    if not t:
        return Response(status_code=204)
    # Umlaut-Normalisierung VOR Synthese & Cache-Key, damit ElevenLabs 'ae/oe/ue'
    # nicht buchstabiert und der Cache zum tatsaechlich gesprochenen Text passt.
    t = normalize_umlauts(t)
    # Ziffern-Pausen: ID-Nummern (MaLo/Marktpartner-ID/Zaehlernummer) Ziffer fuer
    # Ziffer mit hoerbaren SSML-<break>-Pausen sprechen statt als eine grosse Zahl.
    # Ebenfalls VOR dem Cache-Key, damit der Cache zum gesprochenen Audio passt.
    # dictate=0 schaltet das ganz ab (Default an).
    if dictate:
        t = insert_digit_pauses(t)
    voice = _COUNTERPART_VOICE if role == "counterpart" else _AGENT_VOICE
    key = hashlib.sha1(f"{voice}|{_TTS_MODEL}|{t}".encode("utf-8")).hexdigest()
    os.makedirs(_TTS_CACHE, exist_ok=True)
    path = os.path.join(_TTS_CACHE, f"{key}.mp3")
    if os.path.exists(path) and os.path.getsize(path) > 0:
        return FileResponse(path, media_type="audio/mpeg")
    if not settings.ELEVENLABS_API_KEY or httpx is None:
        raise HTTPException(status_code=503, detail="ElevenLabs-Schluessel nicht konfiguriert")
    url = f"{_base()}/v1/text-to-speech/{voice}"
    payload = {
        "text": t,
        "model_id": _TTS_MODEL,
        "voice_settings": {"stability": 0.45, "similarity_boost": 0.8, "style": 0.0},
    }
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                url, headers={**_xi_headers(json_body=True), "accept": "audio/mpeg"}, json=payload
            )
        if resp.status_code != 200:
            raise HTTPException(status_code=502, detail=f"ElevenLabs TTS {resp.status_code}: {resp.text[:140]}")
        with open(path, "wb") as f:
            f.write(resp.content)
        return FileResponse(path, media_type="audio/mpeg")
    except HTTPException:
        raise
    except Exception as e:  # pragma: no cover
        raise HTTPException(status_code=502, detail=f"TTS-Fehler: {e}")


# ──────────────────────────── Signed URL (WebSocket) ────────────────────────────


def _dynamic_variables_for(case_id: Optional[str]) -> dict[str, Any]:
    """Liefert die per-call dynamic_variables (Falldaten) fuer eine case_id —
    server-seitig aus build_agent_config() gezogen, damit der Live-Pfad die
    Identifikationsdaten traegt (customer_name/zaehlernummer/vollmacht_ref …).
    Tolerant: ohne case_id oder bei Fehler ein leeres dict."""
    if not case_id:
        return {}
    try:
        cfg = build_agent_config(case_id=case_id)
        agent = (cfg.get("conversation_config") or {}).get("agent") or {}
        dv = agent.get("dynamic_variables") or {}
        return dv if isinstance(dv, dict) else {}
    except Exception:
        return {}


@router.get("/signed-url")
async def get_signed_url(case_id: Optional[str] = None) -> dict[str, Any]:
    """Holt eine Signed URL fuer eine private Agenten-Session.

    Optionaler Query-Param ``case_id``: die zugehoerigen Falldaten werden
    server-seitig ueber build_agent_config(case_id=…) berechnet und als
    ``dynamic_variables`` mit zurueckgegeben, damit der Live-Pfad die
    Identifikationsdaten (customer_name/zaehlernummer/vollmacht_ref …) traegt —
    nicht nur die Frontend-Injektion. Das Frontend reicht sie beim
    Session-Start als overrides/dynamic_variables an ElevenLabs durch.

    Ohne API-Key/Agent-ID -> 200 {signed_url: null, mode: "replay"} (Frontend
    faellt auf den simulierten Anruf / Replay zurueck).
    """
    dynamic_variables = _dynamic_variables_for(case_id)
    if not settings.elevenlabs_enabled or httpx is None:
        return {
            "signed_url": None,
            "mode": "replay",
            "dynamic_variables": dynamic_variables,
            "reason": "ElevenLabs-Schluessel/Agent nicht konfiguriert — Replay-Modus aktiv.",
        }

    url = f"{_base()}/v1/convai/conversation/get-signed-url"
    params = {"agent_id": settings.ELEVENLABS_AGENT_ID}
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.get(url, params=params, headers=_xi_headers())
        if resp.status_code != 200:
            return {
                "signed_url": None,
                "mode": "replay",
                "dynamic_variables": dynamic_variables,
                "reason": f"ElevenLabs antwortete mit {resp.status_code} — Replay-Modus aktiv.",
            }
        data = resp.json()
        signed = data.get("signed_url")
        if not signed:
            return {
                "signed_url": None,
                "mode": "replay",
                "dynamic_variables": dynamic_variables,
                "reason": "Keine signed_url in der Antwort — Replay-Modus aktiv.",
            }
        return {"signed_url": signed, "mode": "live", "dynamic_variables": dynamic_variables}
    except Exception as exc:  # httpx-/Netzwerk-/Parsing-Fehler sauber fangen
        return {
            "signed_url": None,
            "mode": "replay",
            "dynamic_variables": dynamic_variables,
            "reason": f"Verbindung zu ElevenLabs fehlgeschlagen ({type(exc).__name__}) — Replay-Modus aktiv.",
        }


# ──────────────────────────── WebRTC-Token ────────────────────────────


@router.get("/token")
async def get_token() -> dict[str, Any]:
    """Holt ein WebRTC-Conversation-Token (Alternative zur Signed URL).

    Ohne API-Key/Agent-ID -> 200 {token: null, mode: "replay"}.
    """
    if not settings.elevenlabs_enabled or httpx is None:
        return {
            "token": None,
            "mode": "replay",
            "reason": "ElevenLabs-Schluessel/Agent nicht konfiguriert — Replay-Modus aktiv.",
        }

    url = f"{_base()}/v1/convai/conversation/token"
    params = {"agent_id": settings.ELEVENLABS_AGENT_ID}
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.get(url, params=params, headers=_xi_headers())
        if resp.status_code != 200:
            return {
                "token": None,
                "mode": "replay",
                "reason": f"ElevenLabs antwortete mit {resp.status_code} — Replay-Modus aktiv.",
            }
        data = resp.json()
        token = data.get("token")
        if not token:
            return {
                "token": None,
                "mode": "replay",
                "reason": "Kein token in der Antwort — Replay-Modus aktiv.",
            }
        return {"token": token, "mode": "live"}
    except Exception as exc:
        return {
            "token": None,
            "mode": "replay",
            "reason": f"Verbindung zu ElevenLabs fehlgeschlagen ({type(exc).__name__}) — Replay-Modus aktiv.",
        }


# ──────────────────────────── Agent provisionieren ────────────────────────────


@router.post("/provision-agent")
async def provision_agent(case_id: Optional[str] = None) -> Any:
    """Legt den Agenten an (POST /v1/convai/agents/create) mit build_agent_config().

    Optionaler Query-Param ``case_id``: wird an build_agent_config(case_id=…)
    durchgereicht, damit der server-seitig provisionierte Agent die Falldaten
    (dynamic_variables: customer_name/zaehlernummer/vollmacht_ref …) bereits im
    Body traegt — nicht nur ueber die Frontend-Injektion.

    Ohne API-Key -> 503 mit klarer Meldung (kein Live-Agent ohne Schluessel).
    Gibt bei Erfolg {agent_id, status: "created", agent_config} zurueck.
    """
    from fastapi.responses import JSONResponse

    if not settings.ELEVENLABS_API_KEY or httpx is None:
        return JSONResponse(
            status_code=503,
            content={
                "error": "elevenlabs_not_configured",
                "detail": (
                    "ELEVENLABS_API_KEY ist nicht gesetzt. Ohne Schluessel kann kein "
                    "Live-Agent angelegt werden. Die Demo laeuft im Replay-Modus. "
                    "Den vollstaendigen Agent-Body zeigt GET /api/elevenlabs/agent-config."
                ),
            },
        )

    body = build_agent_config(case_id=case_id)
    url = f"{_base()}/v1/convai/agents/create"
    try:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            resp = await client.post(url, json=body, headers=_xi_headers(json_body=True))
        if resp.status_code not in (200, 201):
            detail: Any
            try:
                detail = resp.json()
            except Exception:
                detail = resp.text
            return JSONResponse(
                status_code=502,
                content={
                    "error": "elevenlabs_create_failed",
                    "status_code": resp.status_code,
                    "detail": detail,
                },
            )
        data = resp.json()
        agent_id = data.get("agent_id")
        return {
            "agent_id": agent_id,
            "status": "created",
            "hint": (
                "Setze ELEVENLABS_AGENT_ID auf diesen Wert (und ein VOICE_AGENT_SECRET "
                "im ElevenLabs-Workspace), damit die Tool-Webhooks authentifiziert werden."
            ),
        }
    except Exception as exc:
        return JSONResponse(
            status_code=502,
            content={
                "error": "elevenlabs_request_failed",
                "detail": f"Verbindung zu ElevenLabs fehlgeschlagen: {type(exc).__name__}: {exc}",
            },
        )


# ──────────────────────────── Agent-Config ansehen ────────────────────────────


@router.get("/agent-config")
async def agent_config() -> dict[str, Any]:
    """Gibt den vollstaendigen Agent-Body zurueck (zum Anschauen/Pitch).

    Funktioniert auch ohne API-Key — rein lokale Konstruktion.
    """
    return build_agent_config()
