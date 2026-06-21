// VoltVoice — Tab "Live-Call + Propagation" (Clarity-Redesign)
//
// EINE klare State-Machine fuer die Anruf-Steuerung:
//   idle → laufend → beendet
// Pro Zustand GENAU eine primaere Aktion, sekundaer Pause/Stopp/Reset.
// Sichtbarer Fortschritt (Schritt x/n).
//
// DREI gleichwertige Modi (User-Entscheidung) — Umschalter oben:
//   '▶ Simuliert'      sim   — bestehender Replay echter Transkripte (kein Key).
//   '☎ Du ↔ Agent'     duo   — Browser-Live gegen den ECHTEN ElevenLabs-Agenten;
//                              du sprichst, der Agent hat die FALLDATEN als
//                              dynamic_variables (gibt nicht mehr auf).
//   '🤖 Agent ↔ Agent' auto  — der ECHTE Agent telefoniert gegen einen Clerk-Agenten
//                              (Backend: POST /api/dialogue/generate {case_id}),
//                              das erzeugte Transkript wird wie ein Sim abgespielt.
//
// Quelle der Wahrheit ist der Hook useCallPlayer():
//   - sim / auto:  load(tid) + play() steppt die ECHTEN Gespraechsverlauf-Schritte
//                  zeitlich durch. Transkript-Turns erscheinen Schritt-fuer-Schritt
//                  aus r.meta.turns bis zum aktuellen Schritt. Der Strategie-Graph
//                  rechts laeuft mit (activeNodeId / path / traversedEdge / move /
//                  revealed). Live-Scoring aus r.score.
//   - duo (ElevenLabs): useConversation/signed-url-Logik. Jeder Gegenseiten-Turn →
//                  POST live_step → r.pushLiveStep(ev) → derselbe Schritt leuchtet live.
//
// FALL-AUSWAHL: fuer duo + auto ein Case-Picker (getCases() → Name · MaLo · Typ);
//   der Handshake-Pickup (sessionStorage 'vv_pending_live_case' aus FaelleTab)
//   waehlt den Fall vor. Aktiver Fall sichtbar (Kontext-Streifen: Name · MaLo).
//
// KLARTEXT: keine rohen internen IDs in der UI. Gespraechsschritte, Moves,
// Ergebnisse, Folgeaktionen und Einwaende laufen alle durch das zentrale
// Woerterbuch (lib/labels.js).
//
// SPEED: 1×/2×/4×/8×-Regler steuert r.setSpeed fuer sim + auto.
// MITWACHSEN: der rechte Mini-Graph waechst Schritt fuer Schritt (revealed).
// LERNEN-PRO-ANRUF: endet ein Anruf, schickt der Tab EINMALIG (useRef-Guard)
//   POST /api/patterns/learn und zeigt eine dezente Lern-Bestaetigung.
//
// "Ergebnis ansehen" oeffnet das Clarity-Popup aus r.meta.outcome.
// KI-Offenlegung/Consent-Banner bleiben immer sichtbar.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useConversation } from '@elevenlabs/react'
import {
  api,
  getHealth,
  getSignedUrl,
  getPipelineResults,
  getStrategyGraph,
  liveStep,
  getCase,
  getCases,
  patchCase,
} from '../lib/api.js'
import { useCallPlayer } from '../lib/useCallPlayer.js'
import {
  humanState,
  humanMove,
  humanOutcome,
  humanAction,
  humanEinwand,
  humanType,
  outcomeTone,
  callTitle,
} from '../lib/labels.js'
import StrategyGraphViz from '../viz/StrategyGraphViz.jsx'

// ──────────────────────────── Helpers ────────────────────────────

// ElevenLabs liefert source 'user' | 'ai'; wir mappen auf 'user' | 'agent'.
function normRole(source) {
  if (source === 'ai' || source === 'agent') return 'agent'
  return 'user'
}

// Auftakt-Turns (Verbindungsaufbau / Telefonmenue), die das Backend jetzt vor dem
// eigentlichen Gespraech liefert. Der Showcase markiert sie als 'system'-Turns mit
// einem '[DIALING …]'-Praefix bzw. Wartemusik/Tastendruck. Solange der Anruf in
// dieser Phase steckt, zeigen wir statt des Gespraechs einen ruhigen
// „Verbindung wird aufgebaut"-Indikator.
function isDialingTurn(t) {
  if (!t) return false
  const txt = String(t.text || '')
  if (/\[\s*dialing/i.test(txt)) return true
  // Telefonmenue / Wartemusik / Tastendruck ohne explizites DIALING-Tag.
  if (/\[\s*wartemusik|\[\s*musik\b|tastenfeld|dr(ü|ue)ckt die taste|wartet auf die ansage/i.test(txt)) return true
  return false
}

// Situative Hinweise im Turn-Text (Telefonmenue / Warteschleife / Ziffern-Ruecklesen).
function detectHints(text) {
  const t = (text || '').toLowerCase()
  const hints = []
  if (/dr(ü|ue)cken sie|w(ä|ae)hlen sie eine|taste|tasten auf ihrem telefon|f(ü|ue)r .* die \d/.test(t)) {
    hints.push({ key: 'ivr', label: 'Telefonmenü', tone: 'info' })
  }
  if (/warteschleife|stell.* dich .* in die|halte.* sie|moment mal|\[musik\]|kleinen moment/.test(t)) {
    hints.push({ key: 'hold', label: 'In der Warteschleife', tone: 'warn' })
  }
  const zifferWort = /(null|eins|zwei|drei|vier|f(ü|ue)nf|sechs|sieben|acht|neun)/g
  const zMatches = t.match(zifferWort)
  if (zMatches && zMatches.length >= 3) hints.push({ key: 'digits', label: 'Nummer zurücklesen', tone: 'good' })
  // Einwand-Signale → Klartext-Einwandtyp.
  if (/vollmacht/.test(t)) hints.push({ key: 'einwand', label: humanEinwand('vollmacht'), tone: 'warn' })
  else if (/schriftlich|per (e-?)?mail|per post/.test(t)) hints.push({ key: 'einwand', label: humanEinwand('nur_schriftlich'), tone: 'warn' })
  else if (/datenschutz|dsgvo|daten weiter/.test(t)) hints.push({ key: 'einwand', label: humanEinwand('datenschutz'), tone: 'warn' })
  return hints
}

// Farbe fuer einen Dim-Balken nach Hoehe (0..100).
function dimColor(v) {
  if (v >= 66) return 'var(--good)'
  if (v >= 33) return 'var(--warn)'
  return 'var(--bad)'
}

// Klartext fuer Live-Scoring-Dimensionsnamen (rohe Schluessel → menschlich).
const DIM_LABELS = {
  konfidenz: 'Sicherheit',
  confidence: 'Sicherheit',
  'schritt-konfidenz': 'Sicherheit im Schritt',
  erfolg: 'Erfolgsquote',
  erfolgsquote: 'Erfolgsquote',
  alpha_beta: 'Erfolgsquote',
  'α/(α+β)': 'Erfolgsquote',
  beta: 'Erfolgsquote',
  beta_gewicht: 'Erfolgsquote',
  propagation: 'Gesprächsverlauf',
  klarheit: 'Klarheit',
  hoeflichkeit: 'Höflichkeit',
  rechtssicherheit: 'Rechtssicherheit',
  fortschritt: 'Fortschritt',
  deeskalation: 'Deeskalation',
   identifikation: 'Identifikation',
}
function humanDim(name) {
  const key = String(name || '').toLowerCase().trim()
  if (DIM_LABELS[key]) return DIM_LABELS[key]
  // Fallback: Unterstriche raus, Wortanfaenge gross.
  return String(name || '')
    .replace(/[_]+/g, ' ')
    .replace(/\b\w/g, (c) => c.toUpperCase())
    .trim()
}

// Normalisiert r.score (Zahl 0..1 ODER Objekt {dim:wert}) auf 0..100-Dims.
function scoreToDims(score) {
  if (score == null) return {}
  if (typeof score === 'number') {
    return { Sicherheit: Math.max(0, Math.min(100, Math.round(score * 100))) }
  }
  if (typeof score === 'object') {
    const dims = {}
    // Form A: {dims:[{dim,score}]}
    if (Array.isArray(score.dims)) {
      for (const d of score.dims) {
        if (d && d.dim) dims[d.dim] = Math.max(0, Math.min(100, Math.round((Number(d.score) || 0) * (Math.abs(d.score) <= 1 ? 100 : 1))))
      }
      if (Object.keys(dims).length) return dims
    }
    // Form B: flaches Objekt {name: wert}
    for (const [k, v] of Object.entries(score)) {
      if (typeof v === 'number') {
        dims[k] = Math.max(0, Math.min(100, Math.round(Math.abs(v) <= 1 ? v * 100 : v)))
      }
    }
    return dims
  }
  return {}
}

// Kurzer, ruhiger Waehlton (Web Audio) beim Anruf-/Sim-Start. Best-effort: schlaegt
// die AudioContext-Erstellung fehl (kein User-Gesture / nicht unterstuetzt), passiert
// nichts. Zwei kurze, leise „tuut"-Toene wie ein Freizeichen — bricht nichts.
function playDialTone() {
  try {
    const Ctx = window.AudioContext || window.webkitAudioContext
    if (!Ctx) return
    const ctx = new Ctx()
    const now = ctx.currentTime
    const beep = (start, dur) => {
      const osc = ctx.createOscillator()
      const gain = ctx.createGain()
      osc.type = 'sine'
      osc.frequency.value = 425 // klassisches Freizeichen ~425 Hz
      gain.gain.setValueAtTime(0, start)
      gain.gain.linearRampToValueAtTime(0.12, start + 0.02)
      gain.gain.setValueAtTime(0.12, start + dur - 0.04)
      gain.gain.linearRampToValueAtTime(0, start + dur)
      osc.connect(gain).connect(ctx.destination)
      osc.start(start)
      osc.stop(start + dur)
    }
    beep(now, 0.5)
    beep(now + 0.9, 0.5)
    // Context nach den Toenen schliessen.
    setTimeout(() => { try { ctx.close() } catch (_) {} }, 1700)
  } catch (_) {
    /* Waehlton ist nur Beiwerk — niemals den Anruf stoeren. */
  }
}

// Speed-Stufen fuer den Replay (sim + auto).
const SPEEDS = [1, 2, 4, 8]

// Modi (drei gleichwertige Optionen).
const MODES = [
  { key: 'sim', label: '▶ Simuliert', hint: 'Echtes Gespräch Schritt für Schritt abspielen — ohne Key' },
  { key: 'duo', label: '☎ Du ↔ Agent', hint: 'Browser-Live: du sprichst mit dem echten Agenten (mit Falldaten)' },
  { key: 'auto', label: '🤖 Agent ↔ Agent', hint: 'Der Agent telefoniert automatisch gegen einen Clerk-Agenten' },
]

// Baut aus der getCase-Envelope (customer + clearing + case) die dynamic_variables
// fuer den ElevenLabs-Agenten. Tolerant gegen fehlende Felder; nie undefined senden.
// Die Schluessel entsprechen EXAKT dem bestaetigten Simulate-Conversation-Vertrag.
function buildDynamicVariables(env, fallbackId) {
  const env_ = env || {}
  const c = env_.case || {}
  const cust = env_.customer || {}
  const cl = env_.clearing || {}
  const v = {
    customer_name: cust.name || env_.customer_name || c.customer_name || '',
    birthdate: cust.birthdate || '',
    malo_id: cl.malo_id || c.malo_id || cust.malo_id || '',
    zaehlernummer: cl.zaehlernummer || c.zaehlernummer || cust.meter_number || '',
    contract_account: cust.contract_account || c.contract_account || '',
    lieferstelle: cl.lieferstelle || c.lieferstelle || '',
    vnb_name: cl.vnb_name || c.vnb_name || env_.counterpart?.name || '',
    vollmacht_ref: cust.vollmacht_ref || c.vollmacht_ref || '',
    anmeldung_datum: cl.anmeldung_datum || c.anmeldung_datum || '',
    lieferbeginn: cl.lieferbeginn || c.lieferbeginn || '',
    symptom: cl.symptom || c.symptom || '',
    case_title: cl.case_title || c.case_title || '',
    case_id: c.case_id || env_.case_id || fallbackId || '',
  }
  // Leere Strings raus (ElevenLabs soll nur echte Werte sehen).
  const out = {}
  for (const [k, val] of Object.entries(v)) {
    if (val != null && String(val).trim() !== '') out[k] = String(val)
  }
  return out
}

// Name + MaLo tolerant aus der getCase-Envelope ODER einem Listen-Item ziehen.
function caseLabel(x) {
  const x_ = x || {}
  const c = x_.case || x_
  const cust = x_.customer || {}
  const name = cust.name || x_.customer_name || c.customer_name || null
  const malo = x_.clearing?.malo_id || c.malo_id || cust.malo_id || null
  return { name, malo }
}

// ──────────────────────────── Component ────────────────────────────

export default function LiveCallTab() {
  // Gemeinsamer Kontext
  const [health, setHealth] = useState(null)
  const [healthErr, setHealthErr] = useState(null)
  const [mode, setMode] = useState('sim') // 'sim' | 'duo' | 'auto'
  const [callErr, setCallErr] = useState(null)

  // Graph fuer die eingebettete Viz
  const [graphData, setGraphData] = useState(null)
  const [graphErr, setGraphErr] = useState(null)

  // Transkript-Auswahl (Sim)
  const [transcripts, setTranscripts] = useState([])
  const [selTid, setSelTid] = useState('')
  const [tlLoading, setTlLoading] = useState(true)
  const [tlErr, setTlErr] = useState(null)
  const [simLoaded, setSimLoaded] = useState(false) // ist selTid in den Hook geladen?

  // ── Fall-Auswahl (fuer duo + auto) ──
  const [cases, setCases] = useState([])
  const [casesLoading, setCasesLoading] = useState(true)
  const [casesErr, setCasesErr] = useState(null)
  const [selCaseId, setSelCaseId] = useState('') // gewaehlter Fall fuer Live-Modi

  // Ergebnis-Popup
  const [resultOpen, setResultOpen] = useState(false)

  // ── Handshake-Pickup (aus FaelleTab via sessionStorage) ──
  // Kontext-Streifen oben: fuer welchen Fall wurde der Anruf gestartet.
  const [pickupCase, setPickupCase] = useState(null) // {case_id, customer_name, malo}
  const pickupGuardRef = useRef(false) // Auto-startLive nur EINMAL ausloesen
  const [pickupHint, setPickupHint] = useState(null) // Hinweis-Chip (z.B. kein Key)

  // ── Folgeaktion ausfuehren (aus dem Ergebnis-Popup) ──
  const [actionBusy, setActionBusy] = useState(false)
  const [actionDone, setActionDone] = useState(null) // Klartext-Bestaetigung
  const [actionErr, setActionErr] = useState(null)

  // ── Agent ↔ Agent (auto) ──
  const [autoBusy, setAutoBusy] = useState(false) // Agenten telefonieren…
  const [autoErr, setAutoErr] = useState(null)
  // Haertegrad der Clerk-Persona (nur 'auto'): leicht|mittel|schwer (Default mittel).
  // Wird als 'haerte' an POST /api/dialogue/generate uebergeben. 'schwer' erzeugt ein
  // langes, komplexes Gespraech (dauert laenger in der Generierung).
  const [haerte, setHaerte] = useState('mittel')

  // ── Nachfass-Mail (Mail-Ausgang) — Entwurf aus dem Fall ──
  // Quelle: r.meta.outcome.followup_mail (falls eingebettet) ODER getCase(caseId).
  // .followup_mail. Wird beim Oeffnen des Ergebnis-Popups lazy geladen.
  const [mailDraft, setMailDraft] = useState(null) // {subject, body, to, kind}
  const [mailLoading, setMailLoading] = useState(false)
  const [mailErr, setMailErr] = useState(null)
  const [mailCopied, setMailCopied] = useState(false)

  // DER Anruf-Player (mit Ton + echter Dauer) — einzige Wahrheit fuer Graph +
  // Transkript + Score. Drop-in fuer useReplay, zusaetzlich Sprachausgabe.
  const r = useCallPlayer()

  // Live-Modus (ElevenLabs)
  const liveStateRef = useRef(null) // aktueller state_id im Graphen
  const liveBusyRef = useRef(false) // kein Overlap der live_step-Calls
  const [liveTurns, setLiveTurns] = useState([]) // wachsender Live-Turn-Verlauf
  const liveTurnsRef = useRef([])

  const transcriptScrollRef = useRef(null)

  // ── Lernen-pro-Anruf ──
  // EINMALIG je beendetem Anruf POST /api/patterns/learn. Guard verhindert
  // Mehrfach-Aufrufe im Render-/Effekt-Lauf. Schluessel identifiziert den
  // konkreten Anruf (sim:<tid> | live:<turnsLen>), damit ein neuer Anruf
  // wieder lernen darf.
  const learnedKeyRef = useRef(null)
  const [learning, setLearning] = useState(false)
  const [learnResult, setLearnResult] = useState(null) // {corpus_size, new_states, ...}
  const [learnErr, setLearnErr] = useState(null)

  // ── Health + Graph + Transkriptliste + Faelle laden ──
  useEffect(() => {
    let alive = true
    getHealth()
      .then((h) => {
        if (!alive) return
        setHealth(h)
        // Default = Simulierter Anruf — zeigt SOFORT etwas (keyless, kein Mikro).
        // ABER: einen aktiven Handshake-Pickup (FaelleTab → Live) NICHT ueberschreiben.
        if (!pickupPendingRef.current) setMode('sim')
      })
      .catch((e) => alive && setHealthErr(e.message))

    getStrategyGraph()
      .then((g) => alive && setGraphData(g))
      .catch((e) => alive && setGraphErr(e.message))

    getPipelineResults()
      .then((res) => {
        if (!alive) return
        const list = []
        const seen = new Set()
        for (const o of (res && res.outcomes) || []) {
          const tid = o && o.transcript_id
          if (tid && !seen.has(tid)) {
            seen.add(tid)
            list.push({ tid, won: !!o.won, outcome_class: o.outcome_class, outcome: o })
          }
        }
        // showcase_long (langer, reicher Klärfall) zuerst + als Default-Auswahl.
        list.sort((a, b) => {
          const rank = (t) => (String(t.tid).startsWith('showcase') ? 0 : 1)
          return rank(a) - rank(b) || String(a.tid).localeCompare(String(b.tid))
        })
        setTranscripts(list)
        if (list.length) setSelTid(list[0].tid)
        setTlLoading(false)
      })
      .catch((e) => {
        if (!alive) return
        setTlErr(e.message)
        setTlLoading(false)
      })

    // Fall-Liste fuer den Case-Picker (duo + auto).
    getCases()
      .then((data) => {
        if (!alive) return
        const list = Array.isArray(data) ? data : data?.cases || []
        setCases(list)
        // Vorauswahl: erster Fall, falls noch keiner (Pickup ueberschreibt spaeter).
        if (list.length && !selCaseIdRef.current) {
          const first = list[0]
          const id = first.case_id ?? first.id ?? ''
          if (id) {
            setSelCaseId(id)
            selCaseIdRef.current = id
          }
        }
        setCasesLoading(false)
      })
      .catch((e) => {
        if (!alive) return
        setCasesErr(e.message)
        setCasesLoading(false)
      })

    return () => {
      alive = false
    }
  }, [])

  // Spiegel fuer selCaseId, damit der Lade-Effekt (leeres Dep-Array) den
  // Pickup-Vorrang nicht ueberschreibt.
  const selCaseIdRef = useRef('')
  useEffect(() => {
    selCaseIdRef.current = selCaseId
  }, [selCaseId])

  // ── Handshake-Pickup beim Mount (Vertrag mit FaelleTab), Teil 1: lesen ──
  // sessionStorage('vv_pending_live_case') EINMAL beim Mount lesen → sofort
  // entfernen, in den Live-Modus (duo), Fall laden + vorauswaehlen
  // (Kunde/MaLo als Kontext-Streifen), pendingId merken. Der Auto-Start
  // (key-abhaengig) folgt in Teil 2, weil beim Mount health noch nicht da ist.
  const pickupPendingRef = useRef(undefined) // undefined = noch nicht gelesen
  useEffect(() => {
    let pending = null
    try {
      pending = sessionStorage.getItem('vv_pending_live_case')
      if (pending) sessionStorage.removeItem('vv_pending_live_case')
    } catch {
      pending = null
    }
    pickupPendingRef.current = pending || null
    if (!pending) return
    setMode('duo')
    setSelCaseId(pending)
    selCaseIdRef.current = pending

    let alive = true
    getCase(pending)
      .then((env) => {
        if (!alive || !env) return
        const { name, malo } = caseLabel(env)
        const cid = env.case?.case_id ?? env.case_id ?? pending
        setPickupCase({ case_id: cid, customer_name: name, malo })
      })
      .catch((e) => {
        if (!alive) return
        // Fall-Laden gescheitert: trotzdem Pickup-Kontext mit roher ID zeigen.
        setPickupCase({ case_id: pending, customer_name: null, malo: null })
        setPickupHint(`Fall ${pending} konnte nicht geladen werden: ${e?.message || 'Fehler'}`)
      })
    return () => {
      alive = false
    }
  }, [])

  // ── Sim-Pickup (Handshake-Vertrag mit LernenTab) ──
  // Lernen setzt sessionStorage('vv_pending_sim_transcript', transcript_id) und
  // navigiert hierher (?tab=live). Wir lesen den Key EINMAL beim Mount, entfernen
  // ihn sofort, schalten in den Sim-Modus und laden das Transkript in den Hook
  // (NICHT auto-play) — der Nutzer drueckt selbst „abspielen". Der Live-Case-Pickup
  // (vv_pending_live_case) bleibt davon unberuehrt.
  useEffect(() => {
    let tid = null
    try {
      tid = sessionStorage.getItem('vv_pending_sim_transcript')
      if (tid) sessionStorage.removeItem('vv_pending_sim_transcript')
    } catch {
      tid = null
    }
    if (!tid) return
    setMode('sim')
    setSelTid(tid)
    setSimLoaded(false)
    clearLearn()

    let alive = true
    r.reset()
    r.load(tid)
      .then(() => {
        if (alive) setSimLoaded(true)
      })
      .catch(() => {
        // Laden gescheitert: Auswahl steht, Nutzer kann erneut „abspielen" druecken.
      })
    return () => {
      alive = false
    }
    // EINMALIG beim Mount; r/clearLearn sind stabil. Bewusst leeres Dep-Array.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // ── Handshake-Pickup, Teil 2: Auto-Start sobald health da ist ──
  // Nur wenn ein Pickup ansteht; mit Key EINMALIG startLive(), sonst Hinweis.
  useEffect(() => {
    if (!health) return
    if (!pickupPendingRef.current) return
    if (pickupGuardRef.current) return
    pickupGuardRef.current = true
    if (health.elevenlabs) {
      startLive()
    } else {
      setPickupHint('Kein ElevenLabs-Key — bitte Simuliert oder Agent ↔ Agent nutzen.')
    }
    // startLive ist eine stabile hoisted Funktion; bewusst nur an health gehaengt.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [health])

  // ── Abgeleiteter Anzeige-Zustand (alle Modi in EINER Quelle) ──

  // sim + auto: Transkript-Turns aus r.meta.turns (bis zum aktuellen Schritt).
  // duo: wachsender liveTurns-Verlauf.
  const simTurns = useMemo(() => {
    const all = (r.meta && r.meta.turns) || []
    // bis einschliesslich aktuellem Schritt sichtbar; vor dem Start: nichts.
    const upto = r.step < 0 ? 0 : Math.min(all.length, r.step + 1)
    return all.slice(0, upto).map((t) => ({ role: normRole(t.role), text: t.text || '', state_id: t.state_id }))
  }, [r.meta, r.step])

  const turns = mode === 'duo' ? liveTurns : simTurns

  // Schritt-Fortschritt x/n (1-basiert fuer die Anzeige).
  const total = r.total
  const cur = r.step < 0 ? 0 : Math.min(r.step + 1, total)
  const progressPct = total > 0 ? Math.round((cur / total) * 100) : 0

  // Score-Dims aus r.score (kein Mock).
  const scoreDims = useMemo(() => scoreToDims(r.score), [r.score])
  const dimEntries = useMemo(() => Object.entries(scoreDims), [scoreDims])

  // Schritt-Detail aus r.score: liefert der Player pro Schritt ein Objekt mit
  // overall_risk / einwand_typ, zeigen wir den Einwand (Klartext) + das Risiko
  // zusaetzlich an. scoreToDims bleibt unveraendert die Quelle der Balken.
  const scoreDetail = useMemo(() => {
    const s = r.score
    if (!s || typeof s !== 'object' || Array.isArray(s)) return null
    const hasRisk = s.overall_risk != null
    const hasEinwand = s.einwand_typ != null && String(s.einwand_typ).trim() !== ''
    if (!hasRisk && !hasEinwand) return null
    let riskPct = null
    if (hasRisk) {
      const n = Number(s.overall_risk)
      if (Number.isFinite(n)) riskPct = Math.max(0, Math.min(100, Math.round(Math.abs(n) <= 1 ? n * 100 : n)))
    }
    return {
      einwand: hasEinwand ? humanEinwand(s.einwand_typ) : null,
      riskPct,
    }
  }, [r.score])

  // Outcome fuer das Popup: bevorzugt r.meta.outcome (echtes Replay-Ergebnis),
  // sonst aus der Liste (Vorschau vor dem Abspielen, nur sim).
  const shownOutcome = useMemo(() => {
    if (r.meta && r.meta.outcome) return r.meta.outcome
    const hit = transcripts.find((t) => t.tid === selTid)
    return (hit && hit.outcome) || null
  }, [r.meta, transcripts, selTid])

  // Auto-Scroll Transkript ans Ende
  useEffect(() => {
    const el = transcriptScrollRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [turns])

  // ─────────────────── DU ↔ AGENT (duo, ElevenLabs) ───────────────────

  async function runLiveStep() {
    if (liveBusyRef.current) return
    liveBusyRef.current = true
    try {
      const res = await liveStep({ turns: liveTurnsRef.current, state_id: liveStateRef.current })
      if (!res) return
      // live_step → einheitliches Event-Shape und in den Hook schieben.
      const nextNode = res.next_state_id || res.to_state || res.active_node || null
      const ev = {
        state_id: liveStateRef.current || res.state_id || null,
        to_state: nextNode,
        move_type: res.move_type || null,
        edge: res.edge && res.edge.source && res.edge.target ? { source: res.edge.source, target: res.edge.target } : null,
        score: res.score_snapshot || res.score || null,
      }
      r.pushLiveStep(ev)
      if (nextNode) liveStateRef.current = nextNode
    } catch {
      // Live-Schritt darf den Anruf nie stoeren.
    } finally {
      liveBusyRef.current = false
    }
  }

  const conversation = useConversation({
    onConnect: () => setCallErr(null),
    onDisconnect: () => {
      /* Session beendet — Transkript bleibt stehen. Lern-Trigger laeuft ueber
         den phase==='done'-Effekt unten (ElevenLabs-Status 'disconnected'). */
    },
    onError: (err) => setCallErr(typeof err === 'string' ? err : err?.message || 'Verbindungsfehler'),
    onMessage: (msg) => {
      if (!msg) return
      const text = msg.message ?? msg.text ?? ''
      if (!text) return
      const role = normRole(msg.source)
      setLiveTurns((prev) => [...prev, { role, text }])
      liveTurnsRef.current = [...liveTurnsRef.current, { role, text }]
      // Bei jedem Gegenseiten-Turn den naechsten Strategie-Schritt holen.
      if (role !== 'agent') runLiveStep()
    },
  })

  const elevenStatus = conversation?.status || 'disconnected'
  const liveConnected = elevenStatus === 'connected' || elevenStatus === 'connecting'

  // ── EINE State-Machine: idle | running | done — modus-uebergreifend ──
  const phase = useMemo(() => {
    if (mode === 'duo') {
      // Live endet, wenn ElevenLabs disconnected ist und schon Turns liefen.
      if (liveConnected) return 'running'
      return liveTurns.length ? 'done' : 'idle'
    }
    if (mode === 'auto' && autoBusy) return 'running' // Agenten generieren noch
    // sim + auto (Replay)
    if (r.playing) return 'running'
    if (r.atEnd && total > 0) return 'done'
    return 'idle'
  }, [mode, liveConnected, liveTurns.length, autoBusy, r.playing, r.atEnd, total])

  // ── Dialing-Indikator: „Verbindung wird aufgebaut … / Wählton" ──
  // Aktiv, sobald ein Anruf/Sim losgelaufen ist (oder Agenten gerade generieren),
  // aber noch KEIN echter Gespraechs-Turn sichtbar ist. „Echt" = ein Turn, der KEIN
  // Auftakt-Turn ([DIALING …]/Wartemusik/Tastendruck) ist. Damit liegt der Indikator
  // genau ueber den 'dialing'/'menu'-Auftakt-Turns und verschwindet, sobald die
  // Gegenseite/der Agent wirklich spricht. Bricht bestehende Logik nicht — rein additiv.
  const dialingActive = useMemo(() => {
    if (phase === 'done' || phase === 'idle') {
      // Auch im idle: auto-Generierung zaehlt als Verbindungsaufbau.
      if (!(mode === 'auto' && autoBusy)) return false
    }
    // Agenten generieren noch (auto): klarer Verbindungsaufbau, noch kein Transkript.
    if (mode === 'auto' && autoBusy) return true
    // duo: Verbindung wird aufgebaut, solange ElevenLabs verbindet und noch nichts kam.
    if (mode === 'duo') {
      if (elevenStatus === 'connecting' && liveTurns.length === 0) return true
    }
    if (phase !== 'running') return false
    // Es laeuft — sind alle bisher sichtbaren Turns reine Auftakt-Turns?
    if (turns.length === 0) return true
    return turns.every((t) => isDialingTurn(t))
  }, [phase, mode, autoBusy, elevenStatus, liveTurns.length, turns])

  // ── LERNEN-PRO-ANRUF: einmalig bei Anruf-Ende ──
  // sim/auto: r.atEnd (Replay). duo: elevenStatus 'disconnected' nach Turns.
  // Guard via learnedKeyRef, damit der Effekt-Lauf nicht in Schleife POSTet.
  useEffect(() => {
    if (phase !== 'done') return
    // Anruf-Schluessel + Lern-Body je Modus bestimmen.
    let key = null
    let body = null
    if (mode === 'duo') {
      // Live: echtes Anruf-Ende = disconnected mit gesammelten Turns.
      if (elevenStatus !== 'disconnected') return
      if (!liveTurns.length) return
      key = `live:${liveTurns.length}:${liveTurns[0]?.text?.slice(0, 24) || ''}`
      body = { turns: liveTurns.map((t) => ({ role: t.role, text: t.text })), scenario: 'live' }
    } else {
      // sim + auto: beide spielen ein echtes Transkript ab.
      if (!selTid || total === 0) return
      key = `sim:${selTid}`
      body = { transcript_id: selTid }
    }
    if (!key || learnedKeyRef.current === key) return
    learnedKeyRef.current = key

    let alive = true
    setLearning(true)
    setLearnErr(null)
    api('/api/patterns/learn', { method: 'POST', body: JSON.stringify(body) })
      .then((res) => {
        if (!alive) return
        setLearnResult(res || null)
      })
      .catch((e) => {
        if (!alive) return
        setLearnErr(e?.message || 'Lernen fehlgeschlagen')
      })
      .finally(() => {
        if (alive) setLearning(false)
      })
    return () => {
      alive = false
    }
  }, [phase, mode, selTid, total, elevenStatus, liveTurns])

  // Bei Reset / Transkriptwechsel / Modus-Wechsel die Lern-Anzeige zuruecksetzen,
  // sodass ein neuer Anruf wieder lernen darf.
  const clearLearn = useCallback(() => {
    learnedKeyRef.current = null
    setLearnResult(null)
    setLearnErr(null)
    setLearning(false)
  }, [])

  // ─────────────────── Aktionen Sim ───────────────────

  // Sicherstellen, dass selTid im Hook geladen ist; dann play().
  const startSim = useCallback(async () => {
    setCallErr(null)
    if (!selTid) return
    // Ruhiger Waehlton (Web Audio) zum Anruf-Start — User-Gesture vorhanden (Klick).
    playDialTone()
    // Erneutes Abspielen: Lern-Anzeige des vorigen Laufs verwerfen.
    clearLearn()
    let evs = r.events
    if (!simLoaded || !evs.length) {
      evs = await r.load(selTid)
      setSimLoaded(true)
    }
    if (!evs || !evs.length) {
      setCallErr('Keine Schritte für dieses Gespräch.')
      return
    }
    r.play()
  }, [selTid, simLoaded, r, clearLearn])

  const pauseSim = useCallback(() => r.pause(), [r])
  const resumeSim = useCallback(() => r.play(), [r])
  const stepSim = useCallback(() => r.stepNext(), [r])

  const resetCall = useCallback(() => {
    if (mode === 'duo') {
      liveStateRef.current = null
      liveTurnsRef.current = []
      liveBusyRef.current = false
      setLiveTurns([])
      r.resetLive()
    } else {
      r.reset()
    }
    setCallErr(null)
    setAutoErr(null)
    clearLearn()
  }, [mode, r, clearLearn])

  // Transkript wechseln → Hook neu laden, Anzeige zuruecksetzen.
  const onSelectTid = useCallback(
    (tid) => {
      setSelTid(tid)
      setSimLoaded(false)
      r.reset()
      clearLearn()
    },
    [r, clearLearn],
  )

  // ─────────────────── DU ↔ AGENT: Live starten/stoppen ───────────────────

  // startLive() laedt den gewaehlten Fall, baut die dynamic_variables und uebergibt
  // sie an den echten ElevenLabs-Agenten — so hat der Agent die ECHTEN Falldaten
  // (MaLo/Zaehler/Vollmacht …) und gibt nicht mehr auf.
  async function startLive() {
    setCallErr(null)
    // Mikrofon braucht einen sicheren Kontext (HTTPS oder localhost) — sonst ist
    // navigator.mediaDevices undefined und der ElevenLabs-Client wirft
    // "Cannot read properties of undefined (reading 'getUserMedia')". Klar melden
    // + auf den simulierten Anruf zurueckfallen statt zu crashen.
    const micOk = typeof navigator !== 'undefined' && navigator.mediaDevices &&
      typeof navigator.mediaDevices.getUserMedia === 'function' &&
      (typeof window === 'undefined' || window.isSecureContext)
    if (!micOk) {
      setCallErr('Der Live-Anruf braucht Mikrofon-Zugriff über eine sichere Verbindung (HTTPS oder 127.0.0.1) — '
        + 'bitte die App über die HTTPS-Adresse oder localhost öffnen. Der simulierte Anruf läuft auch ohne Mikrofon.')
      setMode('sim')
      return
    }
    playDialTone()
    clearLearn()
    liveStateRef.current = null
    liveTurnsRef.current = []
    liveBusyRef.current = false
    setLiveTurns([])
    r.resetLive()

    // Fall-Daten holen (Pickup-Vorauswahl ODER manuell gewaehlter Fall ODER Default-Fall).
    // Live darf NIE datenlos starten: ohne Auswahl den ersten verfuegbaren Fall nehmen, sonst
    // hat der Agent leere {{customer_name}}/{{malo_id}} und kann sich nicht identifizieren (gibt auf).
    let caseId = selCaseIdRef.current || selCaseId || (pickupCase && pickupCase.case_id) || null
    if (!caseId) {
      caseId = (Array.isArray(cases) && cases.length ? (cases[0].case_id ?? cases[0].id) : null) || 'CASE-A'
    }
    let dynamicVariables = {}
    if (caseId) {
      try {
        const env = await getCase(caseId)
        dynamicVariables = buildDynamicVariables(env, caseId)
        // Kontext-Streifen aktualisieren (Name · MaLo).
        const { name, malo } = caseLabel(env)
        setPickupCase({ case_id: env?.case?.case_id ?? caseId, customer_name: name, malo })
      } catch (e) {
        // Fall nicht ladbar: Live trotzdem versuchen, aber Hinweis zeigen.
        setCallErr(`Falldaten für ${caseId} nicht ladbar (${e?.message || 'Fehler'}) — Agent ohne Kontext.`)
      }
    }

    try {
      const res = await getSignedUrl()
      if (!res || !res.signed_url) {
        setMode('sim')
        setCallErr('Keine Verbindungsfreigabe vom Server — Live nicht möglich. Auf Simuliert umgeschaltet.')
        return
      }
      await conversation.startSession({ signedUrl: res.signed_url, dynamicVariables })
    } catch (e) {
      setCallErr(e.message || 'Live-Session konnte nicht gestartet werden.')
      setMode('sim')
    }
  }

  async function stopLive() {
    try {
      await conversation.endSession()
    } catch {
      /* ignore */
    }
  }

  // ─────────────────── AGENT ↔ AGENT (auto) ───────────────────

  // Der echte Agent telefoniert gegen einen Clerk-Agenten (Backend generiert das
  // Dialog-Transkript). Ergebnis = transcript_id → wie ein Sim abspielen, der Graph
  // waechst genauso mit.
  const startAutoDialogue = useCallback(async () => {
    setAutoErr(null)
    setCallErr(null)
    playDialTone()
    clearLearn()
    const caseId = selCaseIdRef.current || selCaseId || (pickupCase && pickupCase.case_id) || null
    if (!caseId) {
      setAutoErr('Kein Fall gewählt — bitte oben einen Fall wählen.')
      return
    }
    setAutoBusy(true)
    r.reset()
    setSimLoaded(false)
    try {
      const res = await api('/api/dialogue/generate', {
        method: 'POST',
        body: JSON.stringify({ case_id: caseId, haerte }),
      })
      if (!res || res.ok === false || !res.transcript_id) {
        setAutoErr(res?.error || 'Agent-Dialog konnte nicht erzeugt werden.')
        return
      }
      const tid = res.transcript_id
      setSelTid(tid)
      const evs = await r.load(tid)
      setSimLoaded(true)
      if (!evs || !evs.length) {
        setAutoErr('Dialog erzeugt, aber keine Schritte zum Abspielen.')
        return
      }
      r.play()
    } catch (e) {
      setAutoErr(e?.message || 'Agent-Dialog fehlgeschlagen.')
    } finally {
      setAutoBusy(false)
    }
  }, [selCaseId, pickupCase, r, clearLearn, haerte])

  // ── Modus umschalten (laufenden Anruf vorher sauber beenden) ──
  const switchMode = useCallback(
    async (next) => {
      if (next === mode) return
      if (mode === 'duo' && liveConnected) await stopLive()
      if (mode !== 'duo' && r.playing) r.pause()
      resetCall()
      setMode(next)
    },
    [mode, liveConnected, r, resetCall],
  )

  // ─────────────────── Folgeaktion ausfuehren ───────────────────
  // Die next_action des Outcomes WIRKLICH ausfuehren: patchCase(caseId, patch).
  const runFollowUpAction = useCallback(async () => {
    setActionErr(null)
    setActionDone(null)
    if (!shownOutcome) {
      setActionErr('Kein Ergebnis vorhanden.')
      return
    }
    // caseId bestimmen: bevorzugt am Outcome, sonst aus dem gewaehlten
    // Transkript-Outcome, sonst aus dem gewaehlten/Pickup-Fall.
    const selOutcome = (transcripts.find((t) => t.tid === selTid) || {}).outcome
    const caseId =
      shownOutcome.case_id ??
      (selOutcome && selOutcome.case_id) ??
      selCaseId ??
      (pickupCase && pickupCase.case_id) ??
      null
    if (caseId == null || caseId === '') {
      setActionErr('Kein Fall zur Folgeaktion gefunden.')
      return
    }

    const na = shownOutcome.next_action || 'none'
    // Notiztext: Back-Office-Notiz bevorzugt, sonst der naechste Schritt.
    const note = shownOutcome.plain_note || shownOutcome.next_step || ''

    // Mapping next_action → Status + Notiz.
    let patch
    if (na === 'malo_korrigiert' || na === 'write_malo') {
      patch = { status: 'identifiziert', notes: note }
    } else if (na === 'create_new_anlage' || na === 'email_customer') {
      patch = { status: 'human_review', notes: note }
    } else if (na === 'in_bearbeitung_vorgangsnummer' || na === 'log_and_wait') {
      patch = { status: 'in_arbeit', notes: note }
    } else {
      patch = { notes: note }
    }

    setActionBusy(true)
    try {
      await patchCase(caseId, patch)
      setActionDone(`Folgeaktion ausgeführt — ${humanAction(na)}`)
      setResultOpen(false)
    } catch (e) {
      setActionErr(e?.message || 'Folgeaktion fehlgeschlagen')
    } finally {
      setActionBusy(false)
    }
  }, [shownOutcome, transcripts, selTid, selCaseId, pickupCase])

  // ─────────────────── Nachfass-Mail (Mail-Ausgang) laden ───────────────────
  // caseId fuer die Mail bestimmen — dieselbe Aufloesung wie die Folgeaktion.
  const mailCaseId = useMemo(() => {
    const selOutcome = (transcripts.find((t) => t.tid === selTid) || {}).outcome
    return (
      (shownOutcome && shownOutcome.case_id) ??
      (selOutcome && selOutcome.case_id) ??
      selCaseId ??
      (pickupCase && pickupCase.case_id) ??
      null
    )
  }, [shownOutcome, transcripts, selTid, selCaseId, pickupCase])

  // Beim Oeffnen des Ergebnis-Popups die entworfene Nachfass-Mail beschaffen:
  // 1) bereits am Outcome eingebettet (r.meta.outcome.followup_mail)? -> direkt nehmen.
  // 2) sonst aus dem Fall holen (getCase(caseId).followup_mail) — der Pipeline-Entwurf.
  // Es wird NICHT echt versendet; der Versand laeuft ueber das Lieferanten-System.
  useEffect(() => {
    if (!resultOpen) return
    setMailCopied(false)
    setMailErr(null)

    // a) Eingebettete Mail am Outcome (vorwaertskompatibel).
    const embedded = shownOutcome && shownOutcome.followup_mail
    if (embedded && (embedded.subject || embedded.body)) {
      setMailDraft(embedded)
      return
    }

    // b) Aus dem Fall nachladen.
    if (!mailCaseId) {
      setMailDraft(null)
      return
    }
    let alive = true
    setMailLoading(true)
    setMailDraft(null)
    getCase(mailCaseId)
      .then((env) => {
        if (!alive) return
        const fm = (env && env.followup_mail) || null
        setMailDraft(fm && (fm.subject || fm.body) ? fm : null)
      })
      .catch((e) => {
        if (!alive) return
        setMailErr(e?.message || 'Mail-Entwurf konnte nicht geladen werden')
        setMailDraft(null)
      })
      .finally(() => {
        if (alive) setMailLoading(false)
      })
    return () => {
      alive = false
    }
  }, [resultOpen, shownOutcome, mailCaseId])

  // Kopieren-Knopf: Betreff + Text der Mail in die Zwischenablage.
  const copyMail = useCallback(async () => {
    if (!mailDraft) return
    const text = `Betreff: ${mailDraft.subject || ''}\n\n${mailDraft.body || ''}`.trim()
    try {
      await navigator.clipboard.writeText(text)
      setMailCopied(true)
      setTimeout(() => setMailCopied(false), 2000)
    } catch {
      setMailErr('Kopieren nicht möglich — bitte Text manuell markieren.')
    }
  }, [mailDraft])

  // ─────────────────── Abgeleitetes fuer Render ───────────────────

  const canLive = !!(health && health.elevenlabs)
  const keyAbsent = health && !health.elevenlabs
  const stepLabel = total > 0 ? `Schritt ${cur}/${total}` : '—'
  const isLiveModi = mode === 'duo' || mode === 'auto'

  // Hat der Anruf/Sim begonnen? Idle = noch kein Schritt abgespielt, keine Turns,
  // nichts revealed. Erst wenn begonnen, erscheint rechts der Strategie-Graph;
  // davor (und nach Reset) ein ruhiger Platzhalter. Modus-uebergreifend:
  // sim/auto → r.step>=0; duo → liveTurns wachsen (auch via pushLiveStep r.step>=0).
  const hasStarted = r.step >= 0 || turns.length > 0

  // Aktiver Fall (Kontext-Streifen) — Pickup ODER manuell gewaehlter Fall.
  const activeCase = useMemo(() => {
    if (pickupCase) return pickupCase
    if (!selCaseId) return null
    const hit = cases.find((c) => (c.case_id ?? c.id) === selCaseId)
    if (!hit) return { case_id: selCaseId, customer_name: null, malo: null }
    return { case_id: selCaseId, customer_name: hit.customer_name || null, malo: hit.malo_id || null }
  }, [pickupCase, selCaseId, cases])

  // Klartext fuer aktiven Gespraechsschritt + Move + Ergebnis.
  const activeStateLabel = r.activeNodeId ? humanState(r.activeNodeId) : null
  const moveLabel = r.move ? humanMove(r.move) : null
  const ocClass = shownOutcome && shownOutcome.outcome_class
  const ocLabel = ocClass ? humanOutcome(ocClass) : null
  const ocTone = ocClass ? outcomeTone(ocClass) : ''

  // outcome.path → Move-Sequenz in Klartext (humanMove je Element).
  const outcomePath = useMemo(() => {
    const p = shownOutcome && shownOutcome.path
    if (!Array.isArray(p) || !p.length) return []
    return p.map((m) => humanMove(m)).filter((s) => s && String(s).trim() !== '')
  }, [shownOutcome])

  // success_edges / failure_edges als kurze Zaehler (bestaetigte / kritische Zuege).
  const edgeCounts = useMemo(() => {
    if (!shownOutcome) return null
    const cnt = (x) => (Array.isArray(x) ? x.length : typeof x === 'number' ? x : 0)
    const good = cnt(shownOutcome.success_edges)
    const bad = cnt(shownOutcome.failure_edges)
    if (good === 0 && bad === 0) return null
    return { good, bad }
  }, [shownOutcome])

  const mailRequired = !!(shownOutcome && shownOutcome.mail_required)

  // Kopfzeilen-Titel je Modus.
  const headTitle = mode === 'duo' ? 'Du ↔ Agent' : mode === 'auto' ? 'Agent ↔ Agent' : 'Simulierter Anruf'

  // ──────────────────────────── Render ────────────────────────────

  return (
    <div className="stage">
      {/* ── Tab-lokale Stile (kompakte Steuerung + Dialing-Indikator) ──
          Nur auf diesen Tab gescoped (.vv-ctrl / .dialing), damit andere Tabs
          unberuehrt bleiben und EIN Bildschirm (overflow 0) erhalten bleibt. */}
      <style>{`
        /* Kompakte Steuerleiste: kleinere Knoepfe, engere Abstaende, ruhiger. */
        .vv-ctrl .panel-b { padding: 11px 13px; }
        .vv-ctrl .subnav { padding: 2px; gap: 2px; border-radius: 9px; margin: 0; }
        .vv-ctrl .subtab { padding: 5px 10px; font-size: 11.5px; border-radius: 7px; }
        .vv-ctrl .sel { height: 30px; font-size: 11.5px; padding: 0 28px 0 10px; }
        .vv-ctrl .btn { height: 30px; padding: 0 11px; font-size: 12px; gap: 6px; }
        .vv-ctrl .btn.sm { height: 27px; padding: 0 10px; font-size: 11.5px; }
        .vv-ctrl .btn svg { width: 13px; height: 13px; }
        .vv-ctrl .chip { height: 22px; font-size: 11px; }
        .vv-ctrl .chip.sm { height: 19px; font-size: 10px; }

        /* Dialing-Indikator: ruhiger Verbindungsaufbau, zentriert im Transkript. */
        .dialing { height: 100%; min-height: 130px; display: flex; flex-direction: column;
          align-items: center; justify-content: center; gap: 11px; text-align: center;
          color: var(--ink3); padding: 18px; }
        .dialing-ring { position: relative; width: 46px; height: 46px; display: grid;
          place-items: center; color: var(--accent); }
        .dialing-ring svg { width: 22px; height: 22px; position: relative; z-index: 1; }
        .dr-pulse { position: absolute; inset: 0; border-radius: 50%;
          background: color-mix(in srgb, var(--accent) 16%, transparent);
          animation: vvDial 1.4s ease-out infinite; }
        @keyframes vvDial {
          0% { transform: scale(0.65); opacity: 0.9; }
          100% { transform: scale(1.5); opacity: 0; }
        }
        .dialing-t { font-size: 14px; font-weight: 700; color: var(--ink); display: inline-flex;
          align-items: baseline; }
        .dialing-dots { display: inline-flex; gap: 3px; margin-left: 4px; }
        .dialing-dots i { width: 4px; height: 4px; border-radius: 50%; background: var(--accent);
          display: inline-block; animation: vvDot 1s infinite ease-in-out; }
        .dialing-dots i:nth-child(2) { animation-delay: 0.18s; }
        .dialing-dots i:nth-child(3) { animation-delay: 0.36s; }
        @keyframes vvDot { 0%,80%,100% { opacity: 0.25; } 40% { opacity: 1; } }
        .dialing-s { font-size: 12px; line-height: 1.5; max-width: 300px; }
        @media (prefers-reduced-motion: reduce) {
          .dr-pulse, .dialing-dots i { animation: none; }
        }
      `}</style>

      {/* ── Kopfzeile ── */}
      <div className="pagehead">
        <div>
          <div className="eyebrow">Live-Anruf &amp; Gesprächsverlauf</div>
          <h2>{headTitle}</h2>
          <div className="sub">
            Gespräch abspielen &amp; mitverfolgen · MaLo{' '}
            <span style={{ fontFamily: 'var(--mono)' }}>
              {(activeCase && activeCase.malo) || '5031 2478 901'}
            </span>
          </div>
        </div>
        <div className="hactions">
          {healthErr && <span className="chip bad">Health-Fehler</span>}
          <span className="chip">
            <span
              className="led"
              style={{ background: mode === 'sim' ? 'var(--ink3)' : 'var(--good)' }}
            />
            {mode === 'duo' ? 'DU↔AGENT' : mode === 'auto' ? 'AGENT↔AGENT' : 'SIM'}
          </span>
          <span className={`chip ${phase === 'running' ? 'info' : phase === 'done' ? 'good' : ''}`}>
            {phase === 'running' ? 'läuft' : phase === 'done' ? 'beendet' : 'bereit'}
          </span>
          <button className="btn primary" onClick={() => setResultOpen(true)} disabled={!shownOutcome}>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              <path d="M20 6L9 17l-5-5" />
            </svg>
            Ergebnis ansehen
          </button>
        </div>
      </div>


      {/* ── Banner: ohne Key ── */}
      {keyAbsent && (
        <div
          className="statusstrip"
          style={{
            background: 'color-mix(in srgb, var(--warn) 11%, #fff)',
            color: 'var(--warn-ink)',
            border: '1px solid color-mix(in srgb, var(--warn) 38%, var(--line2))',
            marginBottom: 14,
            flex: 'none',
          }}
        >
          <span>
            Voice-Sim — kein ElevenLabs-Key aktiv. „Du ↔ Agent" ist deaktiviert; „Simuliert" und
            „Agent ↔ Agent" laufen funktionsfaehig.
          </span>
        </div>
      )}

      {/* ── Aktiver-Fall-Kontext-Streifen (Pickup ODER manuell gewaehlt) ── */}
      {(isLiveModi && activeCase) && (
        <div
          className="statusstrip"
          style={{
            background: 'color-mix(in srgb, var(--accent) 9%, #fff)',
            color: 'var(--ink)',
            border: '1px solid color-mix(in srgb, var(--accent) 32%, var(--line2))',
            marginBottom: 14,
            flex: 'none',
            display: 'flex',
            alignItems: 'center',
            gap: 10,
            flexWrap: 'wrap',
          }}
        >
          <span className="chip info sm">Anruf für</span>
          <span style={{ fontWeight: 600 }}>
            {activeCase.customer_name || `Fall ${activeCase.case_id}`}
          </span>
          {activeCase.malo && (
            <span style={{ color: 'var(--ink2)' }}>
              · MaLo <span style={{ fontFamily: 'var(--mono)' }}>{activeCase.malo}</span>
            </span>
          )}
          {pickupHint && <span className="chip warn sm">{pickupHint}</span>}
        </div>
      )}
      {!(isLiveModi && activeCase) && pickupHint && (
        <div className="statusstrip" style={{ marginBottom: 14, flex: 'none' }}>
          <span className="chip warn sm">{pickupHint}</span>
        </div>
      )}

      {/* ── Zwei Spalten: links Steuerung/Transkript/Score, rechts Graph ── */}
      <div className="cols2" style={{ gridTemplateColumns: 'minmax(0,1fr) minmax(0,1.08fr)' }}>
        {/* ── Linke Spalte ── */}
        <div className="colstack">
          {/* Steuerung — klare State-Machine (kompakt: ruhige, schlanke Leiste) */}
          <div className="panel vv-ctrl" style={{ flex: 'none' }}>
            <div className="panel-h">
              <span className="ph-t">Steuerung</span>
              <span className="ph-m">
                {mode === 'duo' ? 'ElevenLabs · Browser-Live' : mode === 'auto' ? 'Agent gegen Agent' : 'Gespräch abspielen'}
              </span>
            </div>
            <div className="panel-b" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              {/* Modus-Umschalter — drei gleichwertige Optionen */}
              <div className="subnav" style={{ margin: 0 }}>
                {MODES.map((m) => {
                  const disabled = m.key === 'duo' && !canLive
                  return (
                    <button
                      key={m.key}
                      className={'subtab' + (mode === m.key ? ' on' : '')}
                      onClick={() => switchMode(m.key)}
                      disabled={disabled}
                      title={disabled ? 'Kein ElevenLabs-Key aktiv' : m.hint}
                    >
                      {m.label}
                    </button>
                  )
                })}
              </div>

              {/* Sim: Transkript-Auswahl (humanisiert) */}
              {mode === 'sim' &&
                (tlLoading ? (
                  <span style={{ color: 'var(--ink3)', fontSize: 12.5 }}>Gespräche werden geladen…</span>
                ) : tlErr ? (
                  <span className="chip bad">Liste-Fehler: {tlErr}</span>
                ) : transcripts.length === 0 ? (
                  <span className="chip warn">Keine Gespräche — zuerst die Bearbeitung laufen lassen.</span>
                ) : (
                  <select
                    className="sel"
                    style={{ width: '100%' }}
                    value={selTid}
                    onChange={(e) => onSelectTid(e.target.value)}
                    disabled={phase === 'running'}
                  >
                    {transcripts.map((t) => {
                      // Menschlicher Optionstext: Szenario-Titel + Ergebnis-Klartext,
                      // nie die rohe transcript_id/outcome_class.
                      const oc = t.outcome_class ? humanOutcome(t.outcome_class) : 'Ergebnis offen'
                      return (
                        <option key={t.tid} value={t.tid}>
                          {`${callTitle(t.tid)} · ${oc}`}
                        </option>
                      )
                    })}
                  </select>
                ))}

              {/* duo + auto: Fall-Picker (Name · MaLo · Typ) */}
              {isLiveModi &&
                (casesLoading ? (
                  <span style={{ color: 'var(--ink3)', fontSize: 12.5 }}>Fälle werden geladen…</span>
                ) : casesErr ? (
                  <span className="chip bad">Fälle-Fehler: {casesErr}</span>
                ) : cases.length === 0 ? (
                  <span className="chip warn">Keine Fälle — zuerst die Bearbeitung laufen lassen.</span>
                ) : (
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
                    <span style={{ fontSize: 11.5, color: 'var(--ink3)' }}>
                      Fall für den Anruf — der Agent bekommt die echten Falldaten
                    </span>
                    <select
                      className="sel"
                      style={{ width: '100%' }}
                      value={selCaseId}
                      onChange={(e) => {
                        setSelCaseId(e.target.value)
                        selCaseIdRef.current = e.target.value
                        setPickupCase(null) // manuelle Wahl ueberschreibt Pickup-Kontext
                        setPickupHint(null)
                      }}
                      disabled={phase === 'running'}
                    >
                      {cases.map((c) => {
                        const id = c.case_id ?? c.id
                        const name = c.customer_name || `Fall ${id}`
                        const malo = c.malo_id ? ` · MaLo ${c.malo_id}` : ''
                        const typ = c.type ? ` · ${humanType(c.type)}` : ''
                        return (
                          <option key={id} value={id}>
                            {`${name}${malo}${typ}`}
                          </option>
                        )
                      })}
                    </select>
                  </div>
                ))}

              {/* sim + auto: Sprechtempo 1×/2×/4×/8× + Ton an/aus (Replay) */}
              {mode !== 'duo' && (
                <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                  <span style={{ fontSize: 11.5, color: 'var(--ink3)' }}>Tempo</span>
                  <div className="subnav" style={{ margin: 0 }}>
                    {SPEEDS.map((s) => (
                      <button
                        key={s}
                        className={'subtab' + (r.speed === s ? ' on' : '')}
                        onClick={() => r.setSpeed(s)}
                        title={`${s}× Sprechtempo`}
                      >
                        {s}×
                      </button>
                    ))}
                  </div>
                  <button
                    className={'subtab' + (r.muted ? '' : ' on')}
                    onClick={() => r.setMuted(!r.muted)}
                    title={r.muted ? 'Ton einschalten' : 'Ton ausschalten'}
                    style={{ borderRadius: 8 }}
                  >
                    {r.muted ? '🔇 Ton aus' : '🔊 Ton an'}
                  </button>
                  {r.speaking && <span className="chip info sm">spricht…</span>}
                </div>
              )}

              {/* auto: Haertegrad der Gegenseite — leicht | mittel | schwer */}
              {mode === 'auto' && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
                  <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                    <span style={{ fontSize: 11.5, color: 'var(--ink3)' }}>Härte</span>
                    <div className="subnav" style={{ margin: 0 }}>
                      {[
                        { key: 'leicht', label: 'leicht', title: 'Kooperative Gegenseite, kurzes Gespräch' },
                        { key: 'mittel', label: 'mittel', title: 'Skeptisch, mehrere Einwände (Standard)' },
                        { key: 'schwer', label: 'schwer', title: 'Sehr störrisch, langes & komplexes Gespräch — Generierung dauert länger' },
                      ].map((h) => (
                        <button
                          key={h.key}
                          className={'subtab' + (haerte === h.key ? ' on' : '')}
                          onClick={() => setHaerte(h.key)}
                          disabled={phase === 'running' || autoBusy}
                          title={h.title}
                        >
                          {h.label}
                        </button>
                      ))}
                    </div>
                  </div>
                  {haerte === 'schwer' && (
                    <span style={{ fontSize: 11, color: 'var(--ink3)' }}>
                      „schwer" erzeugt ein langes, komplexes Gespräch — die Generierung dauert dadurch länger.
                    </span>
                  )}
                </div>
              )}

              {/* Primaere Aktion je Zustand — genau EINE pro Modus */}
              <div style={{ display: 'flex', gap: 9, flexWrap: 'wrap', alignItems: 'center' }}>
                {mode === 'sim' && (
                  <>
                    {phase === 'idle' && (
                      <button
                        className="btn primary sm"
                        onClick={startSim}
                        disabled={!selTid || transcripts.length === 0}
                      >
                        <svg viewBox="0 0 24 24" fill="currentColor">
                          <path d="M8 5v14l11-7z" />
                        </svg>
                        Simulierten Anruf abspielen
                      </button>
                    )}
                    {phase === 'running' && (
                      <button className="btn primary sm" onClick={pauseSim}>
                        <svg viewBox="0 0 24 24" fill="currentColor">
                          <path d="M6 4h4v16H6zM14 4h4v16h-4z" />
                        </svg>
                        Pause
                      </button>
                    )}
                    {phase === 'done' && (
                      <button className="btn primary sm" onClick={startSim}>
                        <svg viewBox="0 0 24 24" fill="currentColor">
                          <path d="M8 5v14l11-7z" />
                        </svg>
                        Erneut abspielen
                      </button>
                    )}

                    {/* Sekundaer */}
                    {phase === 'running' ? null : !r.isIdle && !r.atEnd ? (
                      <button className="btn ghost sm" onClick={resumeSim} disabled={!selTid}>
                        Fortsetzen
                      </button>
                    ) : null}
                    <button className="btn sm" onClick={stepSim} disabled={!simLoaded || r.atEnd || total === 0}>
                      Schritt ›
                    </button>
                    <button className="btn sm" onClick={resetCall} disabled={r.isIdle && total === 0}>
                      Zurücksetzen
                    </button>
                  </>
                )}

                {mode === 'duo' && (
                  <>
                    {phase === 'idle' && (
                      <button className="btn primary sm" onClick={startLive} disabled={!canLive}>
                        <svg viewBox="0 0 24 24" fill="currentColor">
                          <path d="M6.6 10.8a15 15 0 006.6 6.6l2.2-2.2a1 1 0 011-.24 11 11 0 003.5.56 1 1 0 011 1V20a1 1 0 01-1 1A17 17 0 013 4a1 1 0 011-1h3.7a1 1 0 011 1 11 11 0 00.56 3.5 1 1 0 01-.24 1z" />
                        </svg>
                        Anruf starten
                      </button>
                    )}
                    {phase === 'running' && (
                      <button className="btn danger sm" onClick={stopLive}>
                        <svg viewBox="0 0 24 24" fill="currentColor">
                          <path d="M6 6h12v12H6z" />
                        </svg>
                        Anruf beenden
                      </button>
                    )}
                    {phase === 'done' && (
                      <button className="btn primary sm" onClick={startLive} disabled={!canLive}>
                        Neuer Anruf
                      </button>
                    )}
                    <button className="btn sm" onClick={resetCall} disabled={phase === 'idle'}>
                      Zurücksetzen
                    </button>
                  </>
                )}

                {mode === 'auto' && (
                  <>
                    {(phase === 'idle' || phase === 'done') && !autoBusy && (
                      <button
                        className="btn primary sm"
                        onClick={startAutoDialogue}
                        disabled={cases.length === 0 || !selCaseId}
                      >
                        <svg viewBox="0 0 24 24" fill="currentColor">
                          <path d="M8 5v14l11-7z" />
                        </svg>
                        {phase === 'done' ? 'Neuen Agent-Dialog starten' : 'Agent-gegen-Agent starten'}
                      </button>
                    )}
                    {autoBusy && (
                      <span className="chip info">Agenten führen das Gespräch (wird erzeugt, ~1–2 Min)…</span>
                    )}
                    {phase === 'running' && !autoBusy && (
                      <button className="btn primary sm" onClick={pauseSim}>
                        <svg viewBox="0 0 24 24" fill="currentColor">
                          <path d="M6 4h4v16H6zM14 4h4v16h-4z" />
                        </svg>
                        Pause
                      </button>
                    )}
                    {/* Sekundaer: Schritt/Reset wie beim Replay */}
                    {!autoBusy && phase !== 'idle' && (
                      <>
                        {phase !== 'running' && !r.isIdle && !r.atEnd && (
                          <button className="btn ghost sm" onClick={resumeSim}>
                            Fortsetzen
                          </button>
                        )}
                        <button className="btn sm" onClick={stepSim} disabled={!simLoaded || r.atEnd || total === 0}>
                          Schritt ›
                        </button>
                      </>
                    )}
                    <button className="btn sm" onClick={resetCall} disabled={autoBusy || (r.isIdle && total === 0)}>
                      Zurücksetzen
                    </button>
                  </>
                )}
              </div>

              {/* Fortschritt x/n — sichtbarer Schritt {step+1}/{total} */}
              {total > 0 && (
                <div style={{ display: 'flex', flexDirection: 'column', gap: 5 }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11.5, color: 'var(--ink3)' }}>
                    <span>Fortschritt</span>
                    <span style={{ fontFamily: 'var(--mono)' }}>{stepLabel}</span>
                  </div>
                  <div
                    style={{
                      height: 6,
                      borderRadius: 3,
                      background: 'var(--sunken)',
                      overflow: 'hidden',
                    }}
                  >
                    <div
                      style={{
                        width: `${progressPct}%`,
                        height: '100%',
                        background: phase === 'done' ? 'var(--good)' : 'var(--accent)',
                        transition: 'width .25s',
                      }}
                    />
                  </div>
                </div>
              )}

              {callErr && <span className="chip bad">{callErr}</span>}
              {autoErr && <span className="chip bad">{autoErr}</span>}
              {r.error && <span className="chip bad">{r.error}</span>}
              {actionDone && <span className="chip good">{actionDone}</span>}
              {phase === 'done' && (
                <span className="chip good">
                  Beendet: {total} Schritt(e)
                  {r.meta && typeof r.meta.score === 'number' ? ` · Erfolgsquote ${Math.round(r.meta.score * 100)}%` : ''}
                </span>
              )}

              {/* Lern-Bestaetigung (dezent) — aus diesem Gespraech gelernt */}
              {learning && (
                <span className="chip info">Lerne aus diesem Gespräch…</span>
              )}
              {learnErr && !learning && (
                <span className="chip warn">Lernen nicht möglich: {learnErr}</span>
              )}
              {learnResult && !learning && (
                <span
                  className="chip good"
                  title="Der Korpus aller Gespräche wurde mit diesem Anruf neu ausgewertet."
                >
                  Aus diesem Gespräch gelernt — Korpus: {learnResult.corpus_size ?? '—'} Gespräche
                  {typeof learnResult.new_states === 'number' && learnResult.new_states > 0
                    ? ` (+${learnResult.new_states} neue Schritte)`
                    : ''}
                </span>
              )}
            </div>
          </div>

          {/* Transkript */}
          <div className="panel" style={{ flex: 1.3 }}>
            <div className="panel-h">
              <span className="ph-t">Transkript</span>
              <span className="ph-m">{turns.length} Turns</span>
            </div>
            <div className="tr scrolly" ref={transcriptScrollRef}>
              {dialingActive ? (
                // ── Verbindungsaufbau-Indikator (vor dem sichtbaren Gespräch) ──
                <div className="dialing">
                  <div className="dialing-ring" aria-hidden="true">
                    <span className="dr-pulse" />
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
                      <path d="M6.6 10.8a15 15 0 006.6 6.6l2.2-2.2a1 1 0 011-.24 11 11 0 003.5.56 1 1 0 011 1V20a1 1 0 01-1 1A17 17 0 013 4a1 1 0 011-1h3.7a1 1 0 011 1 11 11 0 00.56 3.5 1 1 0 01-.24 1z" />
                    </svg>
                  </div>
                  <div className="dialing-t">
                    Verbindung wird aufgebaut<span className="dialing-dots"><i /><i /><i /></span>
                  </div>
                  <div className="dialing-s">
                    {mode === 'auto' && autoBusy
                      ? 'Die Agenten verbinden sich — das Gespräch wird gleich erzeugt.'
                      : mode === 'duo'
                        ? 'Wählton … die Leitung zur Gegenseite wird hergestellt.'
                        : 'Wählton … Freizeichen … die Servicenummer wird gewählt.'}
                  </div>
                </div>
              ) : turns.length === 0 ? (
                <span style={{ color: 'var(--ink3)', fontSize: 12.5 }}>
                  {phase === 'running'
                    ? mode === 'auto' && autoBusy
                      ? 'Agenten telefonieren…'
                      : 'Warte auf erste Äußerung…'
                    : mode === 'duo'
                      ? 'Noch kein Anruf gestartet — Fall wählen und starten.'
                      : mode === 'auto'
                        ? 'Fall wählen und „Agent-gegen-Agent starten".'
                        : 'Gespräch wählen und abspielen.'}
                </span>
              ) : (
                turns.map((t, i) => {
                  const hints = detectHints(t.text)
                  const isAgent = t.role === 'agent'
                  // Gespraechsschritt in Klartext statt roher state_id.
                  const stepName = t.state_id ? humanState(t.state_id) : null
                  // In duo ist die Gegenseite "Du", sonst die Sachbearbeitung.
                  const counterLabel = mode === 'duo' ? 'Du' : 'Gegenseite'
                  return (
                    <div key={i} className={`turn ${isAgent ? 'agent' : 'geg'}`}>
                      <span className="who2">
                        {isAgent ? 'Agent' : counterLabel}
                        {stepName ? ` · ${stepName}` : ''}
                        {hints.map((h) => (
                          <span key={h.key} className={`chip ${h.tone} sm`} style={{ marginLeft: 6 }}>
                            {h.label}
                          </span>
                        ))}
                      </span>
                      <span className="bub">{t.text}</span>
                    </div>
                  )
                })
              )}
            </div>
          </div>

          {/* Live-Scoring */}
          <div className="panel" style={{ flex: 'none' }}>
            <div className="panel-h">
              <span className="ph-t">Live-Bewertung</span>
              <span className="ph-m">{stepLabel}</span>
            </div>
            <div className="panel-b" style={{ display: 'flex', flexDirection: 'column', gap: 11 }}>
              <div style={{ display: 'flex', alignItems: 'center', gap: 7, flexWrap: 'wrap' }}>
                <span style={{ fontSize: 11.5, color: 'var(--ink3)' }}>Gesprächsschritt:</span>
                {activeStateLabel ? (
                  <span className="chip info">{activeStateLabel}</span>
                ) : (
                  <span className="chip">inaktiv</span>
                )}
                {moveLabel && <span className="chip">Zug: {moveLabel}</span>}
              </div>

              {/* Schritt-Detail (score_detail): Einwand-Klartext + Risiko-Prozent */}
              {scoreDetail && (scoreDetail.einwand || scoreDetail.riskPct != null) && (
                <div style={{ display: 'flex', alignItems: 'center', gap: 7, flexWrap: 'wrap' }}>
                  {scoreDetail.einwand && (
                    <span className="chip warn sm">Einwand: {scoreDetail.einwand}</span>
                  )}
                  {scoreDetail.riskPct != null && (
                    <span
                      className={`chip sm ${scoreDetail.riskPct >= 66 ? 'bad' : scoreDetail.riskPct >= 33 ? 'warn' : 'good'}`}
                    >
                      Risiko {scoreDetail.riskPct}%
                    </span>
                  )}
                </div>
              )}

              {dimEntries.length === 0 ? (
                <span style={{ color: 'var(--ink3)', fontSize: 12.5 }}>
                  Noch keine Bewertung — erscheint sobald der Anruf läuft.
                </span>
              ) : (
                <div className="dims">
                  {dimEntries.map(([name, val]) => {
                    const v = Math.max(0, Math.min(100, Number(val) || 0))
                    return (
                      <div className="dim" key={name}>
                        <div className="dl">
                          <span>{humanDim(name)}</span>
                          <span className="dv">{(v / 100).toFixed(2)}</span>
                        </div>
                        <div className="dbar">
                          <i style={{ width: `${v}%`, background: dimColor(v) }} />
                        </div>
                      </div>
                    )
                  })}
                </div>
              )}
            </div>
          </div>
        </div>

        {/* ── Rechte Spalte: Strategie-Graph (mitwachsend via revealed) ── */}
        <div className="panel">
          <div className="panel-h">
            <span className="ph-t">Gesprächsverlauf{phase === 'running' ? ' · LIVE' : ''}</span>
            <span className="ph-m">{activeStateLabel ? `aktiv: ${activeStateLabel}` : 'wartet'}</span>
          </div>
          <div className="graphwrap">
            {!hasStarted ? (
              // IDLE: noch nichts abgespielt → ruhiger Platzhalter statt voller Graph.
              <div
                style={{
                  height: '100%',
                  display: 'flex',
                  flexDirection: 'column',
                  alignItems: 'center',
                  justifyContent: 'center',
                  gap: 12,
                  padding: 24,
                  textAlign: 'center',
                  color: 'var(--ink3)',
                }}
              >
                <svg
                  viewBox="0 0 24 24"
                  width="34"
                  height="34"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="1.6"
                  style={{ opacity: 0.55 }}
                >
                  <circle cx="5" cy="6" r="2" />
                  <circle cx="12" cy="12" r="2" />
                  <circle cx="19" cy="18" r="2" />
                  <path d="M6.7 7.2L10.3 10.8M13.7 13.2L17.3 16.8" />
                </svg>
                <div style={{ fontSize: 13.5, fontWeight: 600, color: 'var(--ink2)' }}>
                  Noch kein Gesprächsverlauf
                </div>
                <div style={{ fontSize: 12.5, lineHeight: 1.5, maxWidth: 300 }}>
                  Starte den Anruf, um den Gesprächsverlauf hier Schritt für Schritt
                  live wachsen zu sehen.
                </div>
              </div>
            ) : graphErr ? (
              <span className="chip bad" style={{ margin: 16 }}>
                Graph-Fehler: {graphErr}
              </span>
            ) : !graphData ? (
              <span style={{ padding: 16, color: 'var(--ink3)', fontSize: 12.5 }}>Graph wird geladen…</span>
            ) : (graphData.nodes || []).length === 0 ? (
              <span className="chip warn" style={{ margin: 16 }}>
                Gesprächsverlauf ist leer.
              </span>
            ) : (
              <StrategyGraphViz
                variant="mini"
                graphData={graphData}
                activeNodeId={r.activeNodeId}
                traversedEdge={r.traversedEdge}
                path={r.path}
                move={r.move}
                revealed={r.revealed}
              />
            )}
          </div>
        </div>
      </div>

      {/* ── Ergebnis-Popup (Clarity .scrim/.modal) aus r.meta.outcome ── */}
      {resultOpen && (
        <div
          className="scrim on"
          onClick={(e) => {
            if (e.target === e.currentTarget) setResultOpen(false)
          }}
        >
          <div className="modal" style={{ maxWidth: 560 }}>
            <div className="modal-h">
              <div>
                <div className="eyebrow">Ergebnis des Anrufs</div>
                <div className="modal-t">
                  {shownOutcome
                    ? shownOutcome.won
                      ? `Geklärt — ${ocLabel || ''}`
                      : `Protokolliert — ${ocLabel || ''}`
                    : 'Kein Ergebnis vorhanden'}
                </div>
              </div>
              <button className="modal-x" onClick={() => setResultOpen(false)}>
                ✕
              </button>
            </div>

            <div className="modal-b">
              {!shownOutcome ? (
                <span style={{ color: 'var(--ink3)', fontSize: 13 }}>
                  Für dieses Gespräch liegt noch kein Ergebnis vor — erst abspielen.
                </span>
              ) : (
                <div className="msec">
                  {/* Outcome-Chips — Klartext + Ampelfarbe */}
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                    <span className={`chip ${ocTone || (shownOutcome.won ? 'good' : 'warn')}`}>
                      {ocLabel || 'unbekannt'}
                    </span>
                    <span className={`chip ${shownOutcome.won ? 'good' : ''}`}>
                      {shownOutcome.won ? 'geklärt' : 'offen'}
                    </span>
                    {typeof shownOutcome.score === 'number' && (
                      <span className="chip">Erfolgsquote {Math.round(shownOutcome.score * 100)}%</span>
                    )}
                    {mailRequired && <span className="chip warn">Mail erforderlich</span>}
                    {edgeCounts && (
                      <span
                        className="chip"
                        title="Bestätigte vs. kritische Züge im Gesprächsverlauf"
                      >
                        {edgeCounts.good} bestätigte / {edgeCounts.bad} kritische Züge
                      </span>
                    )}
                  </div>

                  {/* Move-Sequenz aus outcome.path (Klartext via humanMove) */}
                  {outcomePath.length > 0 && (
                    <div className="kv">
                      <span className="kvl">Zug-Verlauf</span>
                      <span className="kvv" style={{ display: 'flex', flexWrap: 'wrap', gap: 6, alignItems: 'center' }}>
                        {outcomePath.map((m, i) => (
                          <span key={i} style={{ display: 'inline-flex', alignItems: 'center', gap: 6 }}>
                            <span className="chip sm">{m}</span>
                            {i < outcomePath.length - 1 && (
                              <span style={{ color: 'var(--ink3)' }}>→</span>
                            )}
                          </span>
                        ))}
                      </span>
                    </div>
                  )}

                  {/* Diagnose */}
                  <div className="kv">
                    <span className="kvl">Diagnose</span>
                    <span className="kvv">{shownOutcome.diagnosis || '— keine Diagnose extrahiert'}</span>
                  </div>

                  {/* Naechster Schritt */}
                  <div className="kv">
                    <span className="kvl">Nächster Schritt</span>
                    <span className="kvv">{shownOutcome.next_step || '— kein nächster Schritt vereinbart'}</span>
                  </div>

                  {/* Folgeaktion — Klartext via humanAction */}
                  <div className="kv">
                    <span className="kvl">Folgeaktion</span>
                    <span className="kvv">
                      <span className={`chip ${shownOutcome.won ? 'good' : ''}`}>
                        → {shownOutcome.next_action ? humanAction(shownOutcome.next_action) : 'Keine Folgeaktion'}
                      </span>
                    </span>
                  </div>

                  {/* Vorgangsnummer + korrigierte MaLo */}
                  {shownOutcome.vorgangsnummer && (
                    <div className="kv">
                      <span className="kvl">Vorgangsnr.</span>
                      <span className="kvv mono">{shownOutcome.vorgangsnummer}</span>
                    </div>
                  )}
                  {shownOutcome.corrected_malo && (
                    <div className="kv">
                      <span className="kvl">Korr. MaLo</span>
                      <span className="kvv mono">{shownOutcome.corrected_malo}</span>
                    </div>
                  )}

                  {/* Back-Office-Notiz (plain_note) */}
                  {shownOutcome.plain_note && (
                    <div
                      style={{
                        fontSize: 12.5,
                        lineHeight: 1.5,
                        color: 'var(--ink2)',
                        padding: '11px 13px',
                        borderRadius: 10,
                        background: 'var(--sunken)',
                        borderLeft: '3px solid var(--accent)',
                      }}
                    >
                      <b style={{ color: 'var(--ink)' }}>Back-Office-Notiz:</b> {shownOutcome.plain_note}
                    </div>
                  )}

                  {/* ── Mail-Ausgang / Nachfass-Mail (Entwurf) ── */}
                  {/* Zeigt die entworfene Nachfass-Mail (Betreff + Text). Klar gelabelt als
                      Entwurf; der Versand laeuft ueber das Lieferanten-System — hier wird
                      NICHTS echt versendet. Mit Kopieren-Knopf. */}
                  <div
                    style={{
                      border: '1px solid var(--line2)',
                      borderRadius: 12,
                      overflow: 'hidden',
                    }}
                  >
                    <div
                      style={{
                        display: 'flex',
                        alignItems: 'center',
                        gap: 8,
                        flexWrap: 'wrap',
                        padding: '9px 13px',
                        background: 'var(--sunken)',
                        borderBottom: '1px solid var(--line2)',
                      }}
                    >
                      <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" strokeWidth="2">
                        <rect x="3" y="5" width="18" height="14" rx="2" />
                        <path d="M3 7l9 6 9-6" />
                      </svg>
                      <b style={{ fontSize: 12.5, color: 'var(--ink)' }}>Mail-Ausgang · Nachfass-Mail</b>
                      <span className="chip warn sm" title="Es wird hier nichts versendet.">
                        Entwurf — Versand über das Lieferanten-System
                      </span>
                      <div style={{ flex: 1 }} />
                      {mailDraft && (mailDraft.subject || mailDraft.body) && (
                        <button className="btn sm" onClick={copyMail} title="Betreff + Text kopieren">
                          {mailCopied ? '✓ Kopiert' : 'Kopieren'}
                        </button>
                      )}
                    </div>
                    <div style={{ padding: '11px 13px' }}>
                      {mailLoading ? (
                        <span style={{ color: 'var(--ink3)', fontSize: 12.5 }}>Mail-Entwurf wird geladen…</span>
                      ) : mailErr ? (
                        <span className="chip bad sm">{mailErr}</span>
                      ) : mailDraft && (mailDraft.subject || mailDraft.body) ? (
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                          <div className="kv">
                            <span className="kvl">Betreff</span>
                            <span className="kvv" style={{ fontWeight: 600 }}>
                              {mailDraft.subject || '— kein Betreff —'}
                            </span>
                          </div>
                          <div
                            style={{
                              fontSize: 12.5,
                              lineHeight: 1.55,
                              color: 'var(--ink2)',
                              whiteSpace: 'pre-wrap',
                              padding: '10px 12px',
                              borderRadius: 8,
                              background: 'var(--sunken)',
                              maxHeight: 240,
                              overflowY: 'auto',
                            }}
                          >
                            {mailDraft.body || '— kein Mailtext entworfen —'}
                          </div>
                        </div>
                      ) : (
                        <span style={{ color: 'var(--ink3)', fontSize: 12.5 }}>
                          {mailRequired
                            ? 'Für diesen Fall ist eine Nachfass-Mail vorgesehen, aber noch kein Entwurf hinterlegt.'
                            : 'Keine Nachfass-Mail nötig — der Vorgang wurde direkt bestätigt.'}
                        </span>
                      )}
                    </div>
                  </div>
                </div>
              )}
              {actionErr && (
                <span className="chip bad" style={{ marginTop: 10 }}>
                  Folgeaktion fehlgeschlagen: {actionErr}
                </span>
              )}
            </div>

            <div className="modal-foot">
              <div style={{ flex: 1 }} />
              <button className="btn sm" onClick={() => setResultOpen(false)}>
                Schließen
              </button>
              {shownOutcome && (
                <button className="btn primary sm" onClick={runFollowUpAction} disabled={actionBusy}>
                  {actionBusy ? 'Führe aus…' : 'Folgeaktion ausführen'}
                </button>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
