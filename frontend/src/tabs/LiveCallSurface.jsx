// VoltVoice — LiveCallSurface
//
// EINE gemeinsame Live-Fallbearbeitungs-Oberflaeche, herausgezogen aus den drei
// Live-Bereichen des LiveCallTab (.colstack: Steuerung / Transkript / Live-Bewertung)
// plus dem Strategie-Graph (StrategyGraphViz). EINE Quelle — Overlay + Tab koennen
// sie teilen, kein Parallel-Code.
//
// KERN-ENGINE (NEU, graph-getrieben): POST /api/dialogue/next_turn
//   Body  { case_id, history:[{role:'agent'|'counterpart', text, move_type?, state_id?}],
//           counterpart_utterance }
//   -> { agent_text, move_type, state_id, directive, done }
// Stateless: DIESE Komponente haelt die history-Liste und haengt jeden Turn an.
// Die Gegenseite antwortet automatisch (leichte Rollen-Antwort) ODER der Nutzer
// tippt sie — beides geht. Pro Gegenseiten-Turn wird der naechste Agent-Turn geholt,
// gerendert, der Graph waechst (pushLiveStep), Live-Bewertung aktualisiert sich.
//
// DEFENSIV: liefert /api/dialogue/next_turn 404 (parallele Backend-Welle noch nicht
// fertig), faellt die Oberflaeche auf einen kleinen eingebauten Stub-Dialog zurueck
// und crasht NICHT. Ein Hinweis-Chip macht den Fallback sichtbar.
//
// Props:
//   case_id : Fall, fuer den der Dialog laeuft (Pflicht fuer echten Lauf).
//   mode    : optionaler Kontext-Hinweis ('overlay' | 'tab') — rein kosmetisch.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api, getStrategyGraph } from '../lib/api.js'
import { useCallPlayer } from '../lib/useCallPlayer.js'
import { useSpeechRecognition } from '../lib/useSpeechRecognition.js'
import { humanState, humanMove } from '../lib/labels.js'
import StrategyGraphViz from '../viz/StrategyGraphViz.jsx'

// ── Sequenzielle Turn-Takt-Queue (Transkript + Graph + Stimme IM GLEICHTAKT) ──
// KOPPLUNG (Saleem-Fix #1): Pro Turn gehoeren Transkript-Zeile, Graph-Knoten-Aufleuchten
// UND das Sprechen zum SELBEN Takt. Frueher liefen sie entkoppelt (Transkript+Graph
// SOFORT, Stimme async hinterher). Jetzt:
//   • Ein Eintrag traegt seinen Turn + `reveal()` (zeigt Transkript-Zeile + Graph-Schritt).
//   • `reveal()` feuert GENAU dann, wenn der Turn anfaengt zu klingen (Audio onplaying)
//     bzw. — stumm/kein Ton — wenn sein Takt-Slot beginnt.
//   • Der NAECHSTE Eintrag startet erst nach `onended`/Fehler des aktuellen (bzw. nach
//     der getakteten Pause), also nachdem der vorige Turn gesprochen ist.
// Defensiv: 503/kein Key/kein Cache → kein Crash, getakteter Reveal nach Textlaenge.
// Eine Instanz pro Komponenten-Mount.
function createVoiceQueue() {
  let queue = []
  let current = null // aktuelles Audio
  let currentItem = null // aktueller Turn-Eintrag (fuer onDone bei clear())
  let muted = false
  let running = false
  let onState = () => {}

  const ttsUrl = (text, role) =>
    `/api/elevenlabs/tts?role=${role === 'agent' ? 'agent' : 'counterpart'}` +
    `&text=${encodeURIComponent((text || '').slice(0, 600))}`

  // Takt-Dauer fuer stumm/kein-Audio: ~ Lesezeit des Textes (Untergrenze, Obergrenze).
  function beatMs(text) {
    const words = (text || '').split(/\s+/).filter(Boolean).length
    return Math.max(1200, Math.min(9000, words * 360 + 600))
  }
  // FIX #8 (Keyless/503): Im Fehler-/keyless-Pfad NICHT die volle Lesezeit (bis 9s)
  // abwarten — sonst stockt der Loop ohne Key sekundenlang pro Turn. Stattdessen ein
  // kurzer fixer Mini-Beat, damit Reveal + naechster Turn fluessig nachruecken.
  const ERROR_BEAT_MS = 450

  function pump() {
    if (running) return
    const item = queue.shift()
    if (!item) { onState(false); return }
    running = true
    currentItem = item
    onState(true)
    const text = (item.text || '').replace(/\[.*?\]/g, '').trim()

    // REVEAL: Transkript-Zeile + Graph-Knoten erscheinen GENAU im Takt mit dem Turn.
    let revealed = false
    const reveal = () => { if (revealed) return; revealed = true; try { item.reveal && item.reveal() } catch (_) {} }

    // PREFETCH (#1): genau EINMAL pro Turn beim Sprech-Start anstossen — der
    // Aufrufer holt dann WAEHREND des Sprechens den naechsten LLM-Turn (Latenz
    // faellt aus dem kritischen Pfad → back-to-back-Kadenz ohne Luecke).
    let prefetched = false
    const firePrefetch = () => {
      if (prefetched) return; prefetched = true
      try { item.onPlaying && item.onPlaying() } catch (_) {}
    }

    let advanced = false
    const done = () => {
      if (advanced) return
      advanced = true
      reveal() // falls Audio nie ansprang: spaetestens am Turn-Ende sichtbar machen
      if (current) { try { current.pause() } catch (_) {} }
      current = null
      currentItem = null
      running = false
      onState(false)
      try { item.onDone && item.onDone() } catch (_) {} // Turn fertig gesprochen
      // erst nach Abschluss DIESES Turns den naechsten anstossen → echter Gleichtakt
      pump()
    }

    // Kein Text / stumm: KEIN Ton, aber TROTZDEM getaktet — Reveal jetzt, naechster
    // Turn nach beatMs (so eilen Transkript/Graph dem Sprechen nicht voraus).
    // FIX #8: bei stumm KEINE volle Lesezeit, sondern Mini-Beat → Loop bleibt fluessig.
    if (!text || muted) {
      reveal()
      firePrefetch() // Prefetch auch ohne Ton sofort anstossen
      setTimeout(done, text ? ERROR_BEAT_MS : 250)
      return
    }

    try {
      const a = new Audio(ttsUrl(text, item.role))
      current = a
      // Reveal + Prefetch bei tatsaechlichem Klang-Beginn → Wort/Zeile/Knoten zusammen,
      // und der naechste LLM-Turn wird parallel zum Sprechen geholt (#1).
      a.onplaying = () => { reveal(); firePrefetch() }
      a.onended = done
      // 503/kein Key/kein Cache → reveal + Prefetch jetzt, dann KURZER Mini-Beat (#8):
      // ohne Key nicht die volle Lesezeit blockieren, der Loop laeuft fluessig weiter.
      a.onerror = () => { reveal(); firePrefetch(); setTimeout(done, ERROR_BEAT_MS) }
      const p = a.play()
      if (p && p.catch) p.catch(() => { reveal(); firePrefetch(); setTimeout(done, ERROR_BEAT_MS) }) // Autoplay-Block
      // Sicherheits-Reveal/-Prefetch, falls onplaying ausbleibt (nicht haengen lassen).
      setTimeout(() => { if (running && current === a) { reveal(); firePrefetch() } }, 1200)
    } catch (_) { done() }
  }

  return {
    // turn: { role, text, reveal, onPlaying, onDone }
    //   reveal()    — Transkript+Graph im Takt sichtbar machen.
    //   onPlaying() — beim Sprech-Start (#1 Prefetch des naechsten Turns).
    //   onDone()    — Turn fertig gesprochen (loest awaitende Loops auf).
    enqueue(turn) {
      if (!turn) return
      queue.push(turn)
      pump()
    },
    setMuted(m) {
      muted = m
      // Wird mitten im Sprechen gemutet: aktuellen Turn als fertig werten (onDone),
      // damit awaitende Loops weiterlaufen, dann naechsten getaktet starten.
      if (m && (current || currentItem)) {
        if (current) { try { current.pause(); current.currentTime = 0 } catch (_) {} current = null }
        const it = currentItem; currentItem = null; running = false; onState(false)
        try { it && it.onDone && it.onDone() } catch (_) {}
        pump()
      }
    },
    clear() {
      // Wartende Promises (onDone) AUFLOESEN, damit awaitende Loops (A2A/Advance)
      // bei Reset/Unmount nicht haengen bleiben.
      const dropped = currentItem ? [currentItem, ...queue] : [...queue]
      queue = []
      currentItem = null
      if (current) { try { current.pause() } catch (_) {} current = null }
      running = false
      onState(false)
      for (const it of dropped) { try { it.onDone && it.onDone() } catch (_) {} }
    },
    onStateChange(fn) { onState = fn || (() => {}) },
  }
}

// ── Klartext fuer Live-Scoring-Dimensionsnamen (rohe Schluessel → menschlich). ──
const DIM_LABELS = {
  konfidenz: 'Sicherheit',
  confidence: 'Sicherheit',
  erfolg: 'Erfolgsquote',
  erfolgsquote: 'Erfolgsquote',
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
  return String(name || '')
    .replace(/[_]+/g, ' ')
    .replace(/\b\w/g, (c) => c.toUpperCase())
    .trim()
}

function dimColor(v) {
  if (v >= 66) return 'var(--good)'
  if (v >= 33) return 'var(--warn)'
  return 'var(--bad)'
}

// r-Score (Zahl 0..1 ODER Objekt) → 0..100-Dims (gleiche Logik wie LiveCallTab).
function scoreToDims(score) {
  if (score == null) return {}
  if (typeof score === 'number') {
    return { Sicherheit: Math.max(0, Math.min(100, Math.round(score * 100))) }
  }
  if (typeof score === 'object') {
    const dims = {}
    if (Array.isArray(score.dims)) {
      for (const d of score.dims) {
        if (d && d.dim) dims[d.dim] = Math.max(0, Math.min(100, Math.round((Number(d.score) || 0) * (Math.abs(d.score) <= 1 ? 100 : 1))))
      }
      if (Object.keys(dims).length) return dims
    }
    for (const [k, v] of Object.entries(score)) {
      if (typeof v === 'number') dims[k] = Math.max(0, Math.min(100, Math.round(Math.abs(v) <= 1 ? v * 100 : v)))
    }
    return dims
  }
  return {}
}

// ── Eingebauter Stub-Dialog (NUR wenn /api/dialogue/next_turn 404 liefert). ──
// Ein kleiner, graph-naher Klaerdialog, damit die Oberflaeche auch ohne fertiges
// Backend lebt (kein Crash, sichtbarer Verlauf). Echt ist das nicht — der
// Fallback-Chip macht das transparent.
const STUB_TURNS = [
  { role: 'agent', text: 'Guten Tag, hier ist der digitale Assistent von Nomos Energie. Ich rufe wegen eines Lieferantenwechsels an.', move_type: 'eroeffnung', state_id: 'begruessung' },
  { role: 'counterpart', text: 'Guten Tag. Worum geht es genau?', move_type: null, state_id: 'identifikation' },
  { role: 'agent', text: 'Es geht um die Marktlokation des Kunden. Die Anmeldung wurde abgelehnt und wir möchten die Ursache klären.', move_type: 'sachverhalt', state_id: 'identifikation' },
  { role: 'counterpart', text: 'Dafür brauche ich erst eine Vollmacht des Kunden.', move_type: null, state_id: 'einwand' },
  { role: 'agent', text: 'Eine Vollmacht liegt uns vor, Referenz ist hinterlegt. Ich kann Ihnen die Daten gerne durchgeben.', move_type: 'einwand_behandeln', state_id: 'einwand' },
  { role: 'counterpart', text: 'In Ordnung, dann nennen Sie mir bitte die Marktlokation.', move_type: null, state_id: 'klaerung' },
  { role: 'agent', text: 'Die MaLo lautet wie im Fall hinterlegt. Können Sie mir den Ablehnungsgrund nennen?', move_type: 'nachfrage', state_id: 'klaerung' },
  { role: 'counterpart', text: 'Die Marktlokation war fehlerhaft zugeordnet. Ich korrigiere das und vergebe eine Vorgangsnummer.', move_type: null, state_id: 'loesung' },
  { role: 'agent', text: 'Vielen Dank, das hilft uns weiter. Ich notiere die Vorgangsnummer und den korrigierten Status.', move_type: 'abschluss', state_id: 'abschluss' },
]

// ── Overlay-Live-State pro Fall in sessionStorage halten ──────────────────────
// Schließen / Tab-Wechsel unmountet die Komponente → ohne Persistenz wäre der
// Stand weg. Wir spiegeln den fachlichen State (history, done, Modus, draft, …)
// pro case_id und stellen ihn beim Wiederöffnen her. "Zurücksetzen" löscht ihn.
const SS_PREFIX = 'voltvoice.lcs.'
const ssKey = (cid) => SS_PREFIX + (cid || '_none')

function loadPersisted(cid) {
  if (typeof window === 'undefined') return null
  try {
    const raw = window.sessionStorage.getItem(ssKey(cid))
    if (!raw) return null
    const o = JSON.parse(raw)
    return o && typeof o === 'object' ? o : null
  } catch (_) { return null }
}
function savePersisted(cid, state) {
  if (typeof window === 'undefined') return
  try { window.sessionStorage.setItem(ssKey(cid), JSON.stringify(state)) } catch (_) {}
}
function clearPersisted(cid) {
  if (typeof window === 'undefined') return
  try { window.sessionStorage.removeItem(ssKey(cid)) } catch (_) {}
}

export default function LiveCallSurface({ case_id, mode = 'overlay' }) {
  // Persistierten Stand für diesen Fall EINMALIG beim Mount lesen (Lazy-Init der
  // useState), damit Schließen + Wiederöffnen nicht bei null startet.
  const persisted0 = useMemo(() => loadPersisted(case_id) || {}, [case_id])
  // Der Player ist hier NUR die Quelle fuer den mitwachsenden Graph + Live-Score
  // (pushLiveStep/resetLive). Den Transkript-Text rendern wir aus history selbst,
  // weil die neue Engine den Agent-Text Turn fuer Turn liefert.
  const r = useCallPlayer()

  const [graphData, setGraphData] = useState(null)
  const [graphErr, setGraphErr] = useState(null)

  // history = der geteilte Engine-Vertrag (role 'agent'|'counterpart').
  const [history, setHistory] = useState(() => (Array.isArray(persisted0.history) ? persisted0.history : []))
  const historyRef = useRef(Array.isArray(persisted0.history) ? persisted0.history : [])
  // running NIE persistieren: ein laufender Turn-Zyklus überlebt den Unmount nicht.
  const [running, setRunning] = useState(false) // ein Turn-Zyklus laeuft
  const [done, setDone] = useState(!!persisted0.done) // Engine meldete done:true
  const [directive, setDirective] = useState(persisted0.directive || null) // letzte Engine-Direktive (Hinweis)
  const [err, setErr] = useState(null)
  const [usingFallback, setUsingFallback] = useState(!!persisted0.usingFallback) // 404 → Stub
  const stubIdxRef = useRef(Number.isInteger(persisted0.stubIdx) ? persisted0.stubIdx : 0)

  // freie Gegenseiten-Eingabe (tippbar) — leer => Auto-Antwort der Rolle.
  const [draft, setDraft] = useState(typeof persisted0.draft === 'string' ? persisted0.draft : '')
  // A2M ist ein ECHTER Tipp-Dialog: Default = der Nutzer tippt die Gegenseite selbst
  // (autoCounter=false). „Gegenseite automatisch" bleibt als opt-in erhalten.
  const [autoCounter, setAutoCounter] = useState(
    typeof persisted0.autoCounter === 'boolean' ? persisted0.autoCounter : false,
  ) // Gegenseite automatisch

  // ── Mikrofon (A2M): Freisprech-Loop-Toggle ──
  // handsFree: nach jeder Agent-Antwort automatisch wieder zuhören (sonst Push-to-talk).
  const [handsFree, setHandsFree] = useState(
    typeof persisted0.handsFree === 'boolean' ? persisted0.handsFree : false,
  )

  // ── Voiceover ──
  // Sequenzielle Audio-Queue (überlappt nie). Eine Instanz pro Mount.
  const voiceRef = useRef(null)
  if (voiceRef.current == null) voiceRef.current = createVoiceQueue()
  const [muted, setMuted] = useState(false)
  const [speaking, setSpeaking] = useState(false)

  // ── MODUS-Wahl im Steuerungs-Menü ──
  //   'a2m' = Mensch ↔ Agent: die Gegenseite tippt/antwortet der Nutzer,
  //           der Agent zieht über /api/dialogue/next_turn (turn-by-turn).
  //   'a2a' = Agent ↔ Agent: BEIDE Seiten Engine (Gegenseite = Rollen-Clerk),
  //           läuft über /api/dialogue/generate (Kern) und wird Zug für Zug
  //           in Transkript + Graph abgespielt.
  const [convMode, setConvMode] = useState(persisted0.convMode === 'a2a' ? 'a2a' : 'a2m') // 'a2m' | 'a2a'
  const [a2aHaerte, setA2aHaerte] = useState(
    ['leicht', 'mittel', 'schwer'].includes(persisted0.a2aHaerte) ? persisted0.a2aHaerte : 'mittel',
  ) // leicht|mittel|schwer
  const a2aTimerRef = useRef(null)
  const a2aStopRef = useRef(false) // stoppt den A2A-Stream-Loop (Reset/Unmount)

  const transcriptScrollRef = useRef(null)
  const busyRef = useRef(false)

  // ── Peekahead-Puffer (Fix #1) ──
  // Haelt das Promise des SCHON ANGESTOSSENEN naechsten Turns (Agent bzw. Clerk),
  // damit er nach `onended` des aktuellen sofort aus dem Puffer abgespielt werden
  // kann statt erst dann den LLM zu rufen. Pro Loop genau ein Eintrag in Flugbahn.
  const peekAgentRef = useRef(null) // Promise<rawAgentTurn|null>
  const peekClerkRef = useRef(null) // Promise<string> (Clerk-Utterance)

  // ── Graph laden ──
  useEffect(() => {
    let alive = true
    getStrategyGraph()
      .then((g) => alive && setGraphData(g))
      .catch((e) => alive && setGraphErr(e?.message || 'Graph-Fehler'))
    return () => { alive = false }
  }, [])

  // ── Reset bei ECHTEM Fallwechsel ──
  // NICHT beim Erst-Mount feuern (sonst würde der gerade aus sessionStorage
  // wiederhergestellte Stand sofort überschrieben). Nur wenn case_id sich
  // nachträglich ändert, wird die Oberfläche frisch aufgesetzt — und der neue
  // Fall lädt seinen eigenen persistierten Stand (falls vorhanden).
  const lastCaseRef = useRef(case_id)
  useEffect(() => {
    if (lastCaseRef.current === case_id) return // Erst-Mount: nichts überschreiben
    lastCaseRef.current = case_id
    a2aStopRef.current = true // laufenden A2A-Stream-Loop beim Fall-Wechsel stoppen
    if (a2aTimerRef.current) {
      clearTimeout(a2aTimerRef.current)
      a2aTimerRef.current = null
    }
    voiceRef.current?.clear()
    const p = loadPersisted(case_id) || {}
    const h = Array.isArray(p.history) ? p.history : []
    historyRef.current = h
    stubIdxRef.current = Number.isInteger(p.stubIdx) ? p.stubIdx : 0
    setHistory(h)
    setRunning(false)
    setDone(!!p.done)
    setDirective(p.directive || null)
    setErr(null)
    setUsingFallback(!!p.usingFallback)
    setDraft(typeof p.draft === 'string' ? p.draft : '')
    setConvMode(p.convMode === 'a2a' ? 'a2a' : 'a2m')
    setA2aHaerte(['leicht', 'mittel', 'schwer'].includes(p.a2aHaerte) ? p.a2aHaerte : 'mittel')
    setAutoCounter(typeof p.autoCounter === 'boolean' ? p.autoCounter : false)
    setHandsFree(typeof p.handsFree === 'boolean' ? p.handsFree : false)
    r.resetLive()
    rebuildGraphFromHistory(h)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [case_id])

  // ── Graph-Spur (Player) aus der history nachbauen ──
  // useCallPlayer lebt ebenfalls nur im Mount; nach einem Wiederöffnen ist seine
  // Spur leer. Wir speisen die wiederhergestellten Turns erneut über pushLiveStep
  // ein, damit der mitwachsende Graph + Live-Score den Stand zeigen statt bei null.
  const rebuildGraphFromHistory = useCallback((h) => {
    r.resetLive()
    for (const turn of h || []) {
      if (turn && (turn.state_id || turn.move_type)) {
        r.pushLiveStep({
          to_state: turn.state_id || null,
          state_id: turn.state_id || null,
          move_type: turn.move_type || null,
        })
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // Beim Erst-Mount: Graph aus dem evtl. wiederhergestellten Stand aufbauen.
  // (Voiceover NICHT nachspielen — der Stand ist Historie, kein neuer Turn.)
  useEffect(() => {
    if (historyRef.current.length > 0) rebuildGraphFromHistory(historyRef.current)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // ── Voiceover-Zustand verdrahten (sprechend ↔ UI) ──
  useEffect(() => {
    const v = voiceRef.current
    if (v) v.onStateChange(setSpeaking)
    return () => { try { voiceRef.current?.clear() } catch (_) {} }
  }, [])
  useEffect(() => { voiceRef.current?.setMuted(muted) }, [muted])

  // ── Stand pro Fall in sessionStorage spiegeln ──
  useEffect(() => {
    savePersisted(case_id, {
      history,
      done,
      directive,
      usingFallback,
      stubIdx: stubIdxRef.current,
      draft,
      convMode,
      a2aHaerte,
      autoCounter,
      handsFree,
    })
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [case_id, history, done, directive, usingFallback, draft, convMode, a2aHaerte, autoCounter, handsFree])

  // Beim Unmount A2A-Stream + Takt + Audio stoppen.
  useEffect(() => {
    return () => {
      a2aStopRef.current = true
      if (a2aTimerRef.current) clearTimeout(a2aTimerRef.current)
      try { voiceRef.current?.clear() } catch (_) {}
    }
  }, [])

  // Auto-Scroll Transkript ans Ende.
  useEffect(() => {
    const el = transcriptScrollRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [history])

  // ── RAW-Fetch eines Agent-Turns (NUR Netzwerk, KEIN Append/Voiceover). ──
  // Trennung von Speak (Fix #1): so kann der Turn WAEHREND des laufenden Audios
  // geholt und in einem Peekahead-Puffer gehalten werden. counterpartUtterance =
  // letzte Gegenseiten-Aeusserung (bei Erstaufschlag ''). historySnapshot = die
  // logische Historie, gegen die gerechnet werden soll (default: aktueller Stand).
  const fetchAgentRaw = useCallback(
    async (counterpartUtterance, historySnapshot) => {
      const hist = historySnapshot || historyRef.current
      const res = await api('/api/dialogue/next_turn', {
        method: 'POST',
        body: JSON.stringify({
          case_id: case_id || '',
          history: hist.map((t) => ({
            role: t.role,
            text: t.text,
            move_type: t.move_type ?? undefined,
            state_id: t.state_id ?? undefined,
          })),
          counterpart_utterance: counterpartUtterance || '',
        }),
      })
      if (!res || typeof res !== 'object') throw new Error('Leere Antwort der Engine')
      return {
        turn: {
          role: 'agent',
          text: res.agent_text || '',
          move_type: res.move_type || null,
          state_id: res.state_id || null,
        },
        directive: res.directive || null,
        done: !!res.done,
      }
    },
    [case_id],
  )

  // ── Einen Agent-Turn holen + abspielen (defensiv mit Stub-Fallback). ──
  // Unterstuetzt PREFETCH (Fix #1):
  //   • opts.prefetched : Promise<rawAgentTurn|null> — schon angestossener Turn aus
  //     dem Peekahead-Puffer (dann KEIN neuer Netzwerk-Call, nur abspielen).
  //   • opts.onPlaying  : () => void — feuert beim Sprech-Start dieses Turns, damit
  //     der Aufrufer den NAECHSTEN Turn parallel anstossen kann.
  const fetchAgentTurn = useCallback(
    async (counterpartUtterance, opts = {}) => {
      // Stub-Pfad: kennt next_turn bereits als 404 → eingebauter Dialog.
      if (usingFallback) return stepStub('agent', opts)

      try {
        const raw = opts.prefetched
          ? await opts.prefetched
          : await fetchAgentRaw(counterpartUtterance)
        if (!raw) throw new Error('Leere Antwort der Engine')
        setDirective(raw.directive || null)
        // GEKOPPELT: warten bis der Agent-Turn fertig gesprochen (+ sichtbar) ist —
        // ABER onPlaying feuert schon beim Sprech-Start (Prefetch des naechsten Turns).
        await appendTurn(raw.turn, { onPlaying: opts.onPlaying })
        if (raw.done) setDone(true)
        return { turn: raw.turn, done: raw.done }
      } catch (e) {
        // 404 → parallele Welle noch nicht da: EINMAL auf Stub umschalten, nicht crashen.
        const msg = String(e?.message || '')
        if (/\b404\b/.test(msg)) {
          setUsingFallback(true)
          return stepStub('agent', opts)
        }
        setErr(msg || 'Engine-Fehler')
        return null
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [case_id, usingFallback, fetchAgentRaw],
  )

  // Stub: liefert den naechsten Turn der erwarteten Rolle aus STUB_TURNS.
  // GEKOPPELT: await appendTurn → der Aufrufer wartet, bis der Turn gesprochen ist.
  // opts.onPlaying wird beim Sprech-Start durchgereicht (Prefetch-Symmetrie #1).
  async function stepStub(expectRole, opts = {}) {
    const i = stubIdxRef.current
    if (i >= STUB_TURNS.length) {
      setDone(true)
      return { turn: null, done: true }
    }
    const t = STUB_TURNS[i]
    // Rolle passt nicht (z.B. Nutzer tippte selbst): trotzdem den Agent-Turn liefern.
    if (t.role !== expectRole && expectRole === 'agent') {
      // suche den naechsten Agent-Turn
      let j = i
      while (j < STUB_TURNS.length && STUB_TURNS[j].role !== 'agent') j++
      if (j >= STUB_TURNS.length) { setDone(true); return { turn: null, done: true } }
      stubIdxRef.current = j + 1
      const at = STUB_TURNS[j]
      const turn = { role: 'agent', text: at.text, move_type: at.move_type || null, state_id: at.state_id || null }
      await appendTurn(turn, { onPlaying: opts.onPlaying })
      if (j + 1 >= STUB_TURNS.length) setDone(true)
      return { turn, done: stubIdxRef.current >= STUB_TURNS.length }
    }
    stubIdxRef.current = i + 1
    const turn = { role: t.role, text: t.text, move_type: t.move_type || null, state_id: t.state_id || null }
    await appendTurn(turn, { onPlaying: opts.onPlaying })
    if (stubIdxRef.current >= STUB_TURNS.length) setDone(true)
    return { turn, done: stubIdxRef.current >= STUB_TURNS.length }
  }

  // Auto-Antwort der Gegenseite (Stub-Quelle ODER kleine Rollen-Phrase),
  // wenn der Nutzer nicht selbst tippt.
  function nextCounterUtterance() {
    if (usingFallback) {
      const i = stubIdxRef.current
      // naechster counterpart-Turn im Stub
      let j = i
      while (j < STUB_TURNS.length && STUB_TURNS[j].role !== 'counterpart') j++
      if (j < STUB_TURNS.length) return STUB_TURNS[j].text
      return ''
    }
    // ohne Stub: generische, kooperative Rueckfrage je nach Fortschritt
    const n = historyRef.current.length
    const phrases = [
      'Worum geht es genau?',
      'Dafür brauche ich erst eine Berechtigung.',
      'In Ordnung, nennen Sie mir bitte die Details.',
      'Ich prüfe das und gebe Ihnen eine Vorgangsnummer.',
    ]
    return phrases[Math.min(phrases.length - 1, Math.floor(n / 2))]
  }

  // Turn anhaengen — GEKOPPELT im Takt, ABER mit PREFETCH-Fenster (Fix #1).
  // historyRef wird SOFORT aktualisiert (damit der naechste Engine-Fetch die volle
  // logische Historie sieht). Die SICHTBARE Wirkung — Transkript-Zeile (setHistory)
  // + Graph-Knoten (pushLiveStep) — feuert erst im Takt der Stimme (reveal bei
  // Klang-Beginn). NEU: `onPlaying` feuert beim Sprech-Start dieses Turns — so kann
  // der Aufrufer den NAECHSTEN LLM-Turn schon WAEHREND des Sprechens holen
  // (Latenz faellt aus dem kritischen Pfad). Das zurueckgegebene Promise loest weiter
  // erst bei onended/onDone auf (Audio-Kadenz back-to-back, kein Ueberlappen).
  //   opts.onPlaying : () => void — beim Klang-Beginn dieses Turns.
  function appendTurn(turn, opts = {}) {
    const nx = [...historyRef.current, turn]
    historyRef.current = nx // logische Wahrheit sofort (Fetch-Korrektheit)

    const reveal = () => {
      // Transkript bis einschliesslich dieses Turns sichtbar machen.
      setHistory((prev) => (prev.length >= nx.length ? prev : nx))
      // Graph-Knoten + Live-Bewertung dieses Turns aufleuchten — im selben Takt.
      if (turn.state_id || turn.move_type) {
        r.pushLiveStep({
          to_state: turn.state_id || null,
          state_id: turn.state_id || null,
          move_type: turn.move_type || null,
        })
      }
    }

    const onPlaying = () => { try { opts.onPlaying && opts.onPlaying() } catch (_) {} }

    // Fix #4: explizit stiller Turn (echte Nutzereingabe) — SOFORT sichtbar, KEIN
    // TTS-Enqueue, kein Warten. Der Nutzer hat den Satz selbst gesprochen/getippt.
    if (opts.silent) {
      reveal()
      onPlaying()
      return Promise.resolve()
    }

    // Sprechende Turns (Agent ODER Gegenseite/A2A) laufen durch die Takt-Queue;
    // sie tragen ihren reveal() + onPlaying() und werden Zug fuer Zug abgespielt.
    // Stille/leere Turns sofort sichtbar (kein Takt-Slot noetig) — onPlaying jetzt.
    // Rueckgabe: Promise, das aufloest, sobald DIESER Turn fertig gesprochen ist.
    if ((turn.role === 'agent' || turn.role === 'counterpart') && (turn.text || '').trim()) {
      return new Promise((resolve) => {
        voiceRef.current?.enqueue({ role: turn.role, text: turn.text, reveal, onPlaying, onDone: resolve })
      })
    }
    reveal()
    onPlaying()
    return Promise.resolve()
  }

  // ── Dialog starten / weiterfuehren ──
  // Erstaufschlag: Agent eroeffnet (counterpart_utterance '').
  const start = useCallback(async () => {
    if (busyRef.current || done) return
    busyRef.current = true
    setRunning(true)
    setErr(null)
    try {
      await fetchAgentTurn('')
    } finally {
      busyRef.current = false
      setRunning(false)
    }
  }, [done, fetchAgentTurn])

  // EIN Gegenseiten-Turn + darauf der naechste Agent-Turn.
  // Fix #4: Bei ECHTER Nutzereingabe (utteranceArg gesetzt, also Tippen/Mikrofon)
  // wird die Gegenseiten-Zeile SOFORT sichtbar gemacht OHNE Audio-Enqueue — der
  // Nutzer hat seinen eigenen Satz gerade selbst gesprochen/getippt; ihn vom TTS
  // vorlesen zu lassen waere Echo + verzoegert den LLM-Call. Nur fuer die
  // AUTO-generierte Gegenseite (advance() ohne Arg) wird counterpart-TTS gesprochen.
  const advance = useCallback(
    async (utteranceArg) => {
      if (busyRef.current || done) return
      busyRef.current = true
      setRunning(true)
      setErr(null)
      try {
        const isUserInput = utteranceArg != null && String(utteranceArg).trim() !== ''
        const utterance = isUserInput ? String(utteranceArg).trim() : nextCounterUtterance()
        setDraft('')
        let agentPrefetch = null
        if (utterance) {
          if (isUserInput) {
            // SOFORT sichtbar, KEIN TTS, KEIN Warten — LLM-Fetch direkt im Anschluss.
            appendTurn({ role: 'counterpart', text: utterance, move_type: null, state_id: null }, { silent: true })
          } else {
            // Auto-Gegenseite: gesprochen + getaktet. PREFETCH (#1): waehrend die
            // Auto-Gegenseite spricht, schon den Agent-Turn holen (kein Stub-Pfad).
            await appendTurn(
              { role: 'counterpart', text: utterance, move_type: null, state_id: null },
              {
                onPlaying: () => {
                  if (!usingFallback) agentPrefetch = fetchAgentRaw(utterance, historyRef.current).catch(() => null)
                },
              },
            )
          }
        }
        await fetchAgentTurn(utterance, agentPrefetch ? { prefetched: agentPrefetch } : undefined)
      } finally {
        busyRef.current = false
        setRunning(false)
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [done, fetchAgentTurn, fetchAgentRaw, usingFallback],
  )

  // ── MIKROFON (A2M): Browser-Spracherkennung → advance(text) ──
  // Du sprichst → erkannter Text wird zur Gegenseite-Äußerung → der Agent zieht
  // next_turn, antwortet UND spricht (gekoppelte Reveal/Voiceover-Logik). KEINE
  // neue Backend-Infra: Web Speech API direkt im Browser.
  // advance per Ref ansprechen (immer die frischeste Version, kein Stale-Closure
  // und keine Hook-Ordnungs-Probleme).
  const advanceRef = useRef(advance)
  advanceRef.current = advance
  // Freisprech-Loop: nach Agent-Antwort wieder zuhören. Über Ref, damit der stabile
  // onFinal-Callback den aktuellen Wert sieht.
  const handsFreeRef = useRef(handsFree)
  handsFreeRef.current = handsFree
  const wantListenAfterSpeakRef = useRef(false)

  const onSpeechFinal = useCallback((text) => {
    const t = (text || '').trim()
    if (!t) return
    // Nur im A2M-Tipp-Modus und solange der Dialog läuft: wie getipptes Senden.
    setDraft('')
    // Fix #5: Freisprech-Loop nach der Agent-Antwort wieder zuhören — wantListen
    // wird VOR advance gesetzt, abgeleitet aus handsFree, damit der Loop ohne
    // erneuten Klick weiterlaeuft.
    wantListenAfterSpeakRef.current = handsFreeRef.current
    advanceRef.current && advanceRef.current(t)
  }, [])

  const sr = useSpeechRecognition({ lang: 'de-DE', onFinal: onSpeechFinal })

  // Fix #3 (Mikro-Gate): Mikro NUR stoppen, wenn der Agent KLINGT (speaking) — NICHT
  // mehr fuer den ganzen running-Zyklus. So kann der Nutzer waehrend der LLM-Latenz
  // schon sprechen (Barge-in). Stoppt der Agent zu sprechen, im Freisprech-Loop
  // sofort wieder zuhoeren — entkoppelt von running.
  useEffect(() => {
    if (speaking) {
      if (sr.listening) sr.stop()
      return
    }
    // Agent fertig (oder gar nicht am Sprechen) + Loop angefordert + richtiger Modus
    // + nicht beendet → wieder zuhören. running ist hier KEIN Gate mehr (#3/#5).
    if (
      wantListenAfterSpeakRef.current &&
      handsFree &&
      sr.supported &&
      convMode === 'a2m' &&
      !autoCounter &&
      !done &&
      !sr.listening
    ) {
      wantListenAfterSpeakRef.current = false
      sr.start()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [speaking, running, handsFree, convMode, autoCounter, done])

  // Fix #3 (Barge-in): Spricht der Nutzer waehrend der Agent klingt (Interim-Text
  // erkannt + speaking), das laufende Agent-Audio SOFORT abbrechen (voiceRef.clear)
  // — der Nutzer unterbricht den Agenten, statt warten zu muessen.
  useEffect(() => {
    if (speaking && sr.listening && (sr.interim || '').trim()) {
      try { voiceRef.current?.clear() } catch (_) {}
    }
  }, [speaking, sr.listening, sr.interim])

  // Fix #5: handsFree eingeschaltet → sofort wantListen=true und zuhoeren (kein
  // separater Vorab-Klick noetig). Nur im passenden Modus und solange nichts klingt.
  useEffect(() => {
    if (!handsFree) return
    if (convMode !== 'a2m' || autoCounter || done || !sr.supported) return
    wantListenAfterSpeakRef.current = true
    if (!sr.listening && !speaking) sr.start()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [handsFree, convMode, autoCounter, done, sr.supported])

  // Mikro hart stoppen bei Modus-Wechsel / Auto-Counter / Dialog-Ende / Fallwechsel.
  useEffect(() => {
    if (convMode !== 'a2m' || autoCounter || done) {
      wantListenAfterSpeakRef.current = false
      if (sr.listening) sr.abort()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [convMode, autoCounter, done, case_id])

  // Mikro-Knopf: Push-to-talk-Toggle.
  // Fix #3: NICHT mehr an running gekoppelt — der Nutzer darf waehrend der LLM-Latenz
  // schon zuhoeren lassen (Barge-in). Spricht der Agent gerade (speaking), brechen wir
  // sein Audio ab (voiceRef.clear) und hoeren sofort zu.
  const toggleMic = useCallback(() => {
    if (!sr.supported) return
    if (sr.listening) {
      wantListenAfterSpeakRef.current = false
      sr.stop()
    } else if (!done) {
      if (speaking) { try { voiceRef.current?.clear() } catch (_) {} } // Barge-in
      if (handsFree) wantListenAfterSpeakRef.current = true
      sr.start()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sr.supported, sr.listening, speaking, done, handsFree])

  // ── A2A: beide Seiten Engine (Gegenseite Rollen-Clerk) über /api/dialogue/generate ──
  // Der Kern erzeugt ein vollständiges Transkript; wir holen die Turns und spielen sie
  // Zug für Zug ab — history wächst, der Graph wächst über pushLiveStep (appendTurn).
  // RAW-Fetch eines Clerk-Turns (NUR Netzwerk, KEIN Append) — fuer Prefetch (#1).
  const fetchClerkRaw = useCallback(async (historySnapshot) => {
    const hist = historySnapshot || historyRef.current
    try {
      const res = await api('/api/dialogue/clerk_turn', {
        method: 'POST',
        body: JSON.stringify({
          case_id: case_id || '',
          history: hist.map((t) => ({ role: t.role, text: t.text })),
          counterpart_utterance: '',
        }),
      })
      return res && res.text ? String(res.text) : ''
    } catch {
      return ''
    }
  }, [case_id])

  // EIN Gegenseite-(Clerk)-Turn über /api/dialogue/clerk_turn — appended + Voiceover.
  // opts.prefetched : Promise<string> aus dem Peekahead-Puffer (kein neuer Call).
  // opts.onPlaying  : () => void — beim Sprech-Start (Prefetch des naechsten Turns).
  const fetchClerkTurn = useCallback(async (opts = {}) => {
    try {
      const text = opts.prefetched != null ? await opts.prefetched : await fetchClerkRaw()
      // GEKOPPELT: warten bis der Clerk-Turn fertig gesprochen (+ sichtbar) ist —
      // onPlaying feuert schon beim Sprech-Start (Prefetch des naechsten Agent-Turns).
      if (text) await appendTurn({ role: 'counterpart', text, move_type: null, state_id: null }, { onPlaying: opts.onPlaying })
      return text
    } catch {
      return ''
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fetchClerkRaw])

  // ── A2A: Client-seitiger Turn-für-Turn-STREAM ──
  // WURZELFIX gegen „startet nicht": der alte One-Shot (/api/dialogue/generate +
  // replay) lief ~40-60s server-seitig durch, BEVOR ein Turn erschien. Jetzt streamt
  // der Client: Agent (next_turn) → Clerk (clerk_turn) → Agent → … — JEDER Turn
  // erscheint sofort (~1-2s), Graph wächst + Voiceover pro Turn.
  const runA2A = useCallback(
    async () => {
      // Fix #7: Guard auf (busy || done) reduziert — NICHT mehr an history.length>0,
      // damit ein Resume nach Reopen den Stream sauber wieder aufnimmt.
      if (busyRef.current || done) return
      a2aStopRef.current = false
      busyRef.current = true
      setRunning(true)
      setErr(null)
      peekAgentRef.current = null
      peekClerkRef.current = null
      try {
        const MAX = a2aHaerte === 'schwer' ? 22 : a2aHaerte === 'mittel' ? 14 : 8
        // Resume (#7): bei vorhandener Historie dort fortsetzen statt neu eroeffnen.
        // Endete der letzte Turn beim Agenten, ist die naechste Aktion der Clerk;
        // sonst eroeffnet/zieht der Agent. Zaehler nur fuer die Agent-Zuege.
        const h0 = historyRef.current
        const last = h0.length ? h0[h0.length - 1] : null
        let utt = '' // letzte Clerk-Aeusserung fuer den naechsten Agent-Fetch
        // Steht der Clerk als naechstes an (letzter Turn war Agent), erst Clerk holen.
        if (last && last.role === 'agent') {
          utt = await fetchClerkTurn()
          if (!utt || a2aStopRef.current) { if (!a2aStopRef.current) setDone(true); return }
        }
        for (let i = 0; i < MAX; i++) {
          if (a2aStopRef.current) break
          // PREFETCH (#1): WAEHREND der Agent spricht (onPlaying) schon den naechsten
          // Clerk-Turn holen → nach onended sofort aus dem Puffer abspielen, keine Luecke.
          const ag = await fetchAgentTurn(utt, {
            prefetched: peekAgentRef.current,
            onPlaying: () => {
              if (a2aStopRef.current) return
              peekClerkRef.current = fetchClerkRaw(historyRef.current)
            },
          })
          peekAgentRef.current = null
          if (!ag || ag.done || a2aStopRef.current) break
          // Clerk-Turn aus dem Puffer (oder frisch). WAEHREND der Clerk spricht den
          // naechsten Agent-Turn vorholen → wieder back-to-back ohne Wartezeit.
          const clerkPrefetch = peekClerkRef.current
          peekClerkRef.current = null
          utt = await fetchClerkTurn({
            prefetched: clerkPrefetch,
            onPlaying: () => {
              if (a2aStopRef.current) return
              peekAgentRef.current = fetchAgentRaw('', historyRef.current).catch(() => null)
            },
          })
          if (!utt || a2aStopRef.current) break
        }
        if (!a2aStopRef.current) setDone(true)
      } catch (e) {
        setErr('A2A-Dialog fehlgeschlagen: ' + (e?.message || String(e)))
      } finally {
        peekAgentRef.current = null
        peekClerkRef.current = null
        busyRef.current = false
        setRunning(false)
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [case_id, a2aHaerte, done, fetchAgentTurn, fetchClerkTurn, fetchAgentRaw, fetchClerkRaw],
  )

  const reset = useCallback(() => {
    a2aStopRef.current = true // laufenden A2A-Stream-Loop stoppen
    if (a2aTimerRef.current) {
      clearTimeout(a2aTimerRef.current)
      a2aTimerRef.current = null
    }
    voiceRef.current?.clear()
    wantListenAfterSpeakRef.current = false
    try { sr.abort() } catch (_) {} // laufende Mikrofon-Erkennung hart stoppen
    historyRef.current = []
    stubIdxRef.current = 0
    setHistory([])
    setDone(false)
    setDirective(null)
    setErr(null)
    setUsingFallback(false)
    setDraft('')
    r.resetLive()
    clearPersisted(case_id) // "Zurücksetzen" leert den Stand bewusst
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [case_id])

  // ── Abgeleiteter Anzeige-State ──
  const scoreDims = useMemo(() => scoreToDims(r.score), [r.score])
  const dimEntries = useMemo(() => Object.entries(scoreDims), [scoreDims])
  const hasStarted = history.length > 0
  const activeStateLabel = r.activeNodeId ? humanState(r.activeNodeId) : null
  const moveLabel = r.move ? humanMove(r.move) : null
  const stepCount = history.filter((t) => t.role === 'agent').length

  const phaseLabel = done ? 'beendet' : running ? 'läuft' : hasStarted ? 'pausiert' : 'bereit'

  const overlay = mode === 'overlay'

  return (
    <div className={'lcs' + (overlay ? ' lcs-overlay' : '')}>
      <style>{`
        .lcs { display: flex; flex-direction: column; gap: 14px; min-height: 0; }
        /* Overlay: LINKS die 3 Bereiche (Steuerung/Transkript/Live-Bewertung), innen
           scrollbar; RECHTS der mitwachsende Graph (volle Höhe). */
        .lcs.lcs-overlay { display: grid; grid-template-columns: minmax(0,1fr) minmax(0,1fr);
          gap: 18px; height: 100%; min-height: 0; }
        .lcs.lcs-overlay .lcs-left { display: flex; flex-direction: column; gap: 14px;
          min-height: 0; overflow-y: auto; padding-right: 6px; }
        .lcs.lcs-overlay .lcs-right { min-height: 0; display: flex; flex-direction: column; }
        .lcs.lcs-overlay .lcs-right .panel { flex: 1; min-height: 0; }
        .lcs .panel-b { padding: 12px 14px; }
        .lcs .lcs-ctrl { display: flex; flex-direction: column; gap: 9px; }
        .lcs .lcs-row { display: flex; gap: 8px; flex-wrap: wrap; align-items: center; }
        .lcs .subtab { padding: 5px 10px; font-size: 11.5px; border-radius: 7px; }
        .lcs .btn { height: 30px; padding: 0 11px; font-size: 12px; }
        .lcs .btn.sm { height: 27px; padding: 0 10px; font-size: 11.5px; }
        .lcs .lcs-mode { display: inline-flex; gap: 3px; padding: 3px; background: var(--sunken);
          border: 1px solid var(--line); border-radius: 9px; }
        .lcs .lcs-input { flex: 1; min-width: 160px; height: 30px; font: inherit; font-size: 12.5px;
          padding: 0 11px; border-radius: 9px; border: 1px solid var(--line2); background: var(--surface); color: var(--ink); }
        .lcs .lcs-input:focus { outline: 2px solid color-mix(in srgb, var(--accent) 45%, transparent); }
        .lcs .lcs-sel { height: 27px; font: inherit; font-size: 11.5px; padding: 0 8px; border-radius: 8px;
          border: 1px solid var(--line2); background: var(--surface); color: var(--ink); }
      `}</style>

      {/* LINKS: Steuerung / Transkript / Live-Bewertung (scrollbar im Overlay) */}
      <div className={overlay ? 'lcs-left' : undefined} style={overlay ? undefined : { display: 'contents' }}>

      {/* ── Steuerung ── */}
      <div className="panel" style={{ flex: 'none' }}>
        <div className="panel-h">
          <span className="ph-t">Steuerung</span>
          <span className="ph-m">{usingFallback ? 'Stub' : 'Kern-Engine'}</span>
        </div>
        <div className="panel-b lcs-ctrl">
          {/* ── MODUS-Wahl: Agent ↔ Agent  /  Mensch ↔ Agent ── */}
          <div className="lcs-row">
            <span style={{ fontSize: 11.5, color: 'var(--ink3)' }}>Modus:</span>
            <div className="lcs-mode" role="group" aria-label="Dialog-Modus">
              <button
                className={'subtab' + (convMode === 'a2a' ? ' on' : '')}
                onClick={() => setConvMode('a2a')}
                disabled={hasStarted}
                title="Beide Seiten Engine — Gegenseite als Rollen-Clerk (über /api/dialogue/generate)"
              >
                Agent ↔ Agent
              </button>
              <button
                className={'subtab' + (convMode === 'a2m' ? ' on' : '')}
                onClick={() => setConvMode('a2m')}
                disabled={hasStarted}
                title="Mensch ↔ Agent — du tippst die Gegenseite, der Agent zieht über /api/dialogue/next_turn"
              >
                Mensch ↔ Agent
              </button>
            </div>
            {convMode === 'a2a' && (
              <select
                className="lcs-sel"
                value={a2aHaerte}
                onChange={(e) => setA2aHaerte(e.target.value)}
                disabled={hasStarted}
                title="Härtegrad der Gegenseite (Rollen-Clerk)"
              >
                <option value="leicht">Gegenseite: leicht</option>
                <option value="mittel">Gegenseite: mittel</option>
                <option value="schwer">Gegenseite: schwer</option>
              </select>
            )}
          </div>

          <div className="lcs-row">
            {!hasStarted ? (
              convMode === 'a2a' ? (
                <button className="btn primary sm" onClick={runA2A} disabled={running || !case_id}>
                  <svg viewBox="0 0 24 24" width="13" height="13" fill="currentColor"><path d="M8 5v14l11-7z" /></svg>
                  Agent-↔-Agent-Dialog starten
                </button>
              ) : (
                <button className="btn primary sm" onClick={start} disabled={running || !case_id}>
                  <svg viewBox="0 0 24 24" width="13" height="13" fill="currentColor"><path d="M8 5v14l11-7z" /></svg>
                  Live-Fallbearbeitung starten
                </button>
              )
            ) : convMode === 'a2a' ? (
              // Fix #7: pausierter A2A-Stream (z.B. nach Reopen) laesst sich fortsetzen.
              running ? (
                <span className="chip info sm">Agenten sprechen…</span>
              ) : done ? (
                <span className="chip good sm">Dialog beendet</span>
              ) : (
                <button className="btn primary sm" onClick={runA2A} disabled={!case_id}>
                  <svg viewBox="0 0 24 24" width="13" height="13" fill="currentColor"><path d="M8 5v14l11-7z" /></svg>
                  Agent-↔-Agent-Dialog fortsetzen
                </button>
              )
            ) : autoCounter ? (
              // A2M automatisch: ein Klick zieht Gegenseite (auto) + Agent-Antwort.
              <button className="btn primary sm" onClick={() => advance()} disabled={running || done}>
                {running ? 'Agent antwortet…' : 'Nächster Zug ›'}
              </button>
            ) : (
              // A2M manuell: Eingabefeld unten ist die Steuerung — hier nur Status.
              <span className="chip info sm">
                {running ? 'Agent antwortet…' : done ? 'Dialog beendet' : 'Du bist die Gegenseite — tippe deine Antwort ↓'}
              </span>
            )}
            <button className="btn sm" onClick={reset} disabled={running || !hasStarted}>
              Zurücksetzen
            </button>
            {/* Voiceover-Stumm-Schalter — der Live-Anruf „spricht" die Turns über
                den TTS-Endpunkt; hier abschaltbar. */}
            <button
              className={'subtab' + (!muted ? ' on' : '')}
              onClick={() => setMuted((v) => !v)}
              title={muted ? 'Voiceover einschalten' : 'Voiceover stummschalten'}
              aria-pressed={!muted}
            >
              {muted ? '🔇 Ton aus' : speaking ? '🔊 spricht…' : '🔊 Ton an'}
            </button>
            {convMode === 'a2m' && (
              <button
                className={'subtab' + (autoCounter ? ' on' : '')}
                onClick={() => setAutoCounter((v) => !v)}
                title="Gegenseite automatisch antworten lassen — oder selbst tippen"
              >
                {autoCounter ? 'Gegenseite automatisch' : 'Gegenseite tippen'}
              </button>
            )}
          </div>

          {/* Gegenseite tippbar (Mensch↔Agent, manuell): DU bist die Gegenseite —
              tippen + Enter/Senden → Agent zieht next_turn, antwortet + spricht (im Takt). */}
          {convMode === 'a2m' && hasStarted && !autoCounter && !done && (
            <>
              <div className="lcs-row">
                {/* MIKROFON-KNOPF (Push-to-talk-Toggle): du sprichst → erkannter Text
                    geht wie getipptes Senden an advance() → Agent antwortet + spricht.
                    Kein Mikro ohne Chrome/Edge + HTTPS → Knopf disabled + Guard-Meldung. */}
                <button
                  className={'btn sm' + (sr.listening ? ' primary' : '')}
                  data-testid="a2m-mic"
                  onClick={toggleMic}
                  disabled={!sr.supported || done}
                  title={
                    !sr.supported
                      ? sr.reason || 'Mikrofon nicht verfügbar'
                      : sr.listening
                      ? 'Zuhören stoppen'
                      : 'Per Mikrofon sprechen'
                  }
                  aria-pressed={sr.listening}
                >
                  <svg viewBox="0 0 24 24" width="13" height="13" fill="currentColor" style={{ marginRight: 5, verticalAlign: '-2px' }}>
                    <path d="M12 14a3 3 0 0 0 3-3V5a3 3 0 0 0-6 0v6a3 3 0 0 0 3 3zm5-3a5 5 0 0 1-10 0H5a7 7 0 0 0 6 6.9V21h2v-3.1A7 7 0 0 0 19 11h-2z" />
                  </svg>
                  {sr.listening ? 'Höre zu… (Stopp)' : 'Mikrofon'}
                </button>
                <input
                  className="lcs-input"
                  data-testid="a2m-input"
                  placeholder={sr.listening ? 'Sprich jetzt…' : 'Du bist die Gegenseite — Antwort eingeben und Enter…'}
                  value={sr.listening && sr.interim ? sr.interim : draft}
                  onChange={(e) => setDraft(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' && draft.trim() && !running) advance(draft)
                  }}
                  disabled={running || sr.listening}
                  autoFocus
                />
                <button
                  className="btn primary sm"
                  data-testid="a2m-send"
                  onClick={() => advance(draft)}
                  disabled={running || sr.listening || !draft.trim()}
                >
                  Senden ›
                </button>
                {/* Freisprech-Loop: nach der Agent-Antwort automatisch wieder zuhören. */}
                {sr.supported && (
                  <button
                    className={'subtab' + (handsFree ? ' on' : '')}
                    data-testid="a2m-handsfree"
                    onClick={() => setHandsFree((v) => !v)}
                    title="Nach der Agent-Antwort automatisch wieder zuhören (Freisprech-Loop)"
                  >
                    {handsFree ? '🔁 Freisprechen an' : '🔁 Freisprechen aus'}
                  </button>
                )}
              </div>
              {/* GUARD-MELDUNG: kein SpeechRecognition / unsicherer Kontext. Tippen bleibt voll funktional. */}
              {!sr.supported && (
                <span className="chip warn sm" data-testid="a2m-mic-guard" title={sr.reason || ''}>
                  {sr.reason || 'Mikrofon nicht verfügbar — bitte tippen.'}
                </span>
              )}
            </>
          )}

          {/* Status + Direktive + Fehler */}
          <div className="lcs-row">
            <span className={`chip ${phaseLabel === 'läuft' ? 'info' : phaseLabel === 'beendet' ? 'good' : ''}`}>
              {phaseLabel}
            </span>
            {stepCount > 0 && <span className="chip sm">Agent-Züge: {stepCount}</span>}
            {usingFallback && (
              <span className="chip warn sm" title="POST /api/dialogue/next_turn lieferte 404 — eingebauter Beispiel-Dialog.">
                Engine noch nicht verfügbar — Beispiel-Dialog
              </span>
            )}
          </div>
          {directive && (
            <span style={{ fontSize: 11.5, color: 'var(--ink3)', lineHeight: 1.5 }}>
              Hinweis: {directive}
            </span>
          )}
          {/* Mensch↔Agent: tippen ODER per Mikrofon sprechen (Browser-Web-Speech-API,
              nur Chrome/Edge + HTTPS). Du sprichst → erkannter Text → Agent antwortet +
              spricht im Gleichtakt. Während der Agent spricht, pausiert das Mikro. */}
          {convMode === 'a2m' && !autoCounter && (
            <span style={{ fontSize: 11, color: 'var(--ink3)', lineHeight: 1.5 }}>
              {sr.supported
                ? 'Tippen ODER Mikrofon: du sprichst/tippst die Gegenseite, der Agent antwortet + spricht. (Echtes Sprechen nur in Chrome/Edge über HTTPS.)'
                : 'Tipp-Dialog: du tippst die Gegenseite, der Agent antwortet + spricht. (Mikrofon braucht Chrome/Edge + HTTPS.)'}
            </span>
          )}
          {err && <span className="chip bad sm">{err}</span>}
          {graphErr && <span className="chip warn sm">Graph: {graphErr}</span>}
        </div>
      </div>

      {/* ── Transkript ── */}
      <div className="panel" style={{ flex: '1 1 auto', minHeight: 160 }}>
        <div className="panel-h">
          <span className="ph-t">Transkript</span>
          <span className="ph-m">{history.length} Turns</span>
        </div>
        <div className="tr scrolly" ref={transcriptScrollRef}>
          {history.length === 0 ? (
            <span style={{ color: 'var(--ink3)', fontSize: 12.5 }}>
              {case_id
                ? 'Starte die Live-Fallbearbeitung — der Agent eröffnet das Gespräch.'
                : 'Kein Fall gewählt.'}
            </span>
          ) : (
            history.map((t, i) => {
              const isAgent = t.role === 'agent'
              const stepName = t.state_id ? humanState(t.state_id) : null
              return (
                <div key={i} className={`turn ${isAgent ? 'agent' : 'geg'}`}>
                  <span className="who2">
                    {isAgent ? 'Agent' : 'Gegenseite'}
                    {stepName ? ` · ${stepName}` : ''}
                  </span>
                  <span className="bub">{t.text}</span>
                </div>
              )
            })
          )}
        </div>
      </div>

      {/* ── Live-Bewertung ── */}
      <div className="panel" style={{ flex: 'none' }}>
        <div className="panel-h">
          <span className="ph-t">Live-Bewertung</span>
          <span className="ph-m">{activeStateLabel ? `aktiv: ${activeStateLabel}` : 'wartet'}</span>
        </div>
        <div className="panel-b" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: 7, flexWrap: 'wrap' }}>
            <span style={{ fontSize: 11.5, color: 'var(--ink3)' }}>Gesprächsschritt:</span>
            {activeStateLabel ? (
              <span className="chip info">{activeStateLabel}</span>
            ) : (
              <span className="chip">inaktiv</span>
            )}
            {moveLabel && <span className="chip">Zug: {moveLabel}</span>}
          </div>
          {dimEntries.length === 0 ? (
            <span style={{ color: 'var(--ink3)', fontSize: 12.5 }}>
              Noch keine Bewertung — erscheint sobald der Dialog läuft.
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

      </div>{/* /lcs-left */}

      {/* RECHTS: der mitwachsende Strategie-Graph (volle Höhe im Overlay) */}
      <div className={overlay ? 'lcs-right' : undefined} style={overlay ? undefined : { display: 'contents' }}>

      {/* ── Strategie-Graph (mitwachsend via revealed) ── */}
      <div className="panel" style={{ flex: '1 1 auto', minHeight: 220 }}>
        <div className="panel-h">
          <span className="ph-t">Gesprächsverlauf{running ? ' · LIVE' : ''}</span>
          <span className="ph-m">{activeStateLabel ? `aktiv: ${activeStateLabel}` : 'wartet'}</span>
        </div>
        <div className="graphwrap">
          {!hasStarted ? (
            <div
              style={{
                height: '100%', display: 'flex', flexDirection: 'column', alignItems: 'center',
                justifyContent: 'center', gap: 12, padding: 24, textAlign: 'center', color: 'var(--ink3)',
              }}
            >
              <svg viewBox="0 0 24 24" width="32" height="32" fill="none" stroke="currentColor" strokeWidth="1.6" style={{ opacity: 0.55 }}>
                <circle cx="5" cy="6" r="2" /><circle cx="12" cy="12" r="2" /><circle cx="19" cy="18" r="2" />
                <path d="M6.7 7.2L10.3 10.8M13.7 13.2L17.3 16.8" />
              </svg>
              <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink2)' }}>Noch kein Gesprächsverlauf</div>
              <div style={{ fontSize: 12.5, lineHeight: 1.5, maxWidth: 280 }}>
                Starte die Live-Fallbearbeitung, um den Gesprächsverlauf hier Schritt für Schritt wachsen zu sehen.
              </div>
            </div>
          ) : graphErr ? (
            <span className="chip bad" style={{ margin: 16 }}>Graph-Fehler: {graphErr}</span>
          ) : !graphData ? (
            <span style={{ padding: 16, color: 'var(--ink3)', fontSize: 12.5 }}>Graph wird geladen…</span>
          ) : (graphData.nodes || []).length === 0 ? (
            <span className="chip warn" style={{ margin: 16 }}>Gesprächsverlauf ist leer.</span>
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

      </div>{/* /lcs-right */}
    </div>
  )
}
