// labels.js — Klartext statt Fachchinesisch. Interne IDs (state/move/outcome/einwand/typ)
// → menschenlesbare deutsche Beschriftungen. ÜBERALL in der UI nutzen, nie die rohen IDs zeigen.

const STATE = {
  IVR_MENU: 'Telefonmenü', BEGRUESSUNG: 'Begrüßung', KI_OFFENLEGUNG: 'KI-Offenlegung',
  ANLIEGEN_NENNEN: 'Anliegen schildern', IDENT_VERIFIKATION: 'Identifikation',
  NUMMER_RUECKLESEN: 'Nummer zurücklesen', WARTESCHLEIFE: 'In der Warteschleife',
  RECHTSGRUNDLAGE: 'Rechtsgrundlage nennen', EINWAND_BEHANDLUNG: 'Einwand behandeln',
  VOLLMACHT_NACHWEIS: 'Vollmacht nachweisen', BESTAETIGUNG_ERFRAGEN: 'Bestätigung erfragen',
  MAIL_ZUSAGE: 'Mail-Zusage', ABSCHLUSS_ERFOLG: 'Abschluss', DIAGNOSE: 'Diagnose',
  ESKALATION_MENSCH: 'An Kolleg:in eskaliert', ABBRUCH: 'Abbruch',
}
const MOVE = {
  taste_druecken: 'Taste drücken', begruessen: 'Begrüßen', offenlegen: 'Als KI offenlegen',
  anliegen_schildern: 'Anliegen schildern', stammdaten_nennen: 'Stammdaten nennen',
  fakten_anbieten: 'Fakten anbieten', ziffern_ruecklesen: 'Nummer zurücklesen',
  geduld_warten: 'Geduldig warten', norm_zitieren: 'Rechtsgrundlage nennen',
  einwand_entkraeften: 'Einwand entkräften', vollmacht_referenzieren: 'Vollmacht nennen',
  diagnose_aufnehmen: 'Diagnose aufnehmen', vorgangsnummer_aufnehmen: 'Vorgangsnummer notieren',
  bestaetigung_bitten: 'Um Bestätigung bitten', mail_zusagen: 'Mail zusagen',
  naechsten_schritt_vereinbaren: 'Nächsten Schritt vereinbaren', eskalieren: 'Eskalieren',
  eskalation_akzeptieren: 'Eskalation annehmen', hoeflich_beenden: 'Höflich beenden',
}
const OUTCOME = {
  diagnose_neue_anlage: 'Geklärt: neue Anlage nötig', malo_korrigiert: 'Korrekte MaLo erhalten',
  in_bearbeitung_vorgangsnummer: 'In Bearbeitung · Vorgangsnummer', eskaliert_warten: 'Eskaliert · Rückmeldung folgt',
  ergebnisoffen: 'Noch offen', bestaetigt: 'Bestätigt', vollmacht_verlangt: 'Vollmacht verlangt',
  nur_schriftlich: 'Nur schriftlich', identifikation_gescheitert: 'Nicht identifiziert',
  abgelehnt: 'Abgelehnt', human_review: 'Zur manuellen Prüfung',
}
const EINWAND = {
  keiner: 'kein Einwand', vollmacht: 'Vollmacht verlangt', nur_schriftlich: 'nur schriftlich',
  datenschutz: 'Datenschutz', identitaet_unklar: 'Identität unklar', zustaendigkeit: 'nicht zuständig',
  grundsaetzliche_ablehnung: 'grundsätzliche Ablehnung',
}
const TYPE = {
  netzanmeldung: 'Netzanmeldung', kundenidentifikation: 'Kundenidentifikation',
  maluident_fallback: 'MaLo-Identifikation', kuendigungsbestaetigung: 'Kündigungsbestätigung',
}
const NEXT_ACTION = {
  write_malo: 'Korrigierte MaLo eintragen', resubmit_registration: 'Anmeldung neu senden',
  create_new_anlage: 'Neue Anlage anlegen', email_customer: 'Kunde kontaktieren (E-Mail)',
  log_and_wait: 'Notieren & abwarten', human_review: 'Manuell prüfen', none: '—',
}
const STATUS = {
  neu: 'Neu', in_arbeit: 'In Arbeit', identifiziert: 'Identifiziert', bestaetigt: 'Bestätigt',
  human_review: 'Manuelle Prüfung', abgebrochen: 'Abgebrochen', dropped: 'Verworfen',
}

const titleCase = (s) =>
  String(s || '').replace(/[_]+/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase()).trim()

const make = (map) => (id) => (id == null ? '' : (map[id] || titleCase(id)))

export const humanState = make(STATE)
export const humanMove = make(MOVE)
export const humanOutcome = make(OUTCOME)
export const humanEinwand = make(EINWAND)
export const humanType = make(TYPE)
export const humanAction = make(NEXT_ACTION)
export const humanStatus = make(STATUS)

// Aussagekräftiger Anruf-Titel aus der transcript_id (Szenario), nie "Gespräch N".
const SCENARIO = [
  [/^showcase_long/, 'Langer Klärfall · Anlage ausgebaut'],
  [/^wrong_malo/, 'Falsche MaLo → Korrektur'],
  [/^bounced_marktlokation/, 'Anmeldung abgewiesen · MaLo nimmt nicht teil'],
  [/^silent_aperak/, 'APERAK ohne Begründung'],
  [/^altlieferant_kooperativ/, 'Altlieferant-Klärung · kooperativ'],
  [/^altlieferant_vollmacht/, 'Altlieferant · Vollmacht verlangt'],
  [/^altlieferant/, 'Altlieferant-Klärung'],
  [/^maluident/, 'MaLo-Identifikation'],
  [/^netzanmeldung/, 'Netzanmeldung'],
  [/^kuendigung/, 'Kündigungsbestätigung'],
  [/^live_/, 'Echter Live-Anruf'],
  [/^seed|^example/, 'Referenz-Gespräch (echt)'],
]
export function callTitle(tid) {
  const s = String(tid || '')
  for (const [re, label] of SCENARIO) if (re.test(s)) return label
  return titleCase(s)
}

// Outcome-Ampel (gut/warn/schlecht) für Chip-Farbe.
export function outcomeTone(oc) {
  if (['diagnose_neue_anlage', 'malo_korrigiert', 'in_bearbeitung_vorgangsnummer', 'bestaetigt'].includes(oc)) return 'good'
  if (['eskaliert_warten', 'nur_schriftlich', 'vollmacht_verlangt', 'ergebnisoffen', 'human_review'].includes(oc)) return 'warn'
  if (['identifikation_gescheitert', 'abgelehnt'].includes(oc)) return 'bad'
  return ''
}

export default { humanState, humanMove, humanOutcome, humanEinwand, humanType, humanAction, humanStatus, outcomeTone }
