// useCallPlayer — spielt einen simulierten Anruf MIT ECHTER ELEVENLABS-STIMME ab und in
// ECHTER DAUER: synthetisiert jeden Turn über /api/elevenlabs/tts (zwei Stimmen — Agent /
// Sachbearbeiter:in), spielt die mp3 und rückt beim Audio-Ende vor. 1× = reale
// Gesprächsdauer. Browser-Sprachausgabe nur als Notfall (kein Key / Audio-Fehler).
// Drop-in-Ersatz für useReplay (gleiche Felder) + muted/setMuted, speaking.
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { replayTranscript } from './api.js'

const RATE_SS = { 1: 0.98, 2: 1.5, 4: 2.3, 8: 3.0 }   // Browserstimme-Rate (Fallback)
const RATE_PB = { 1: 1, 2: 1.7, 4: 2.5, 8: 3.5 }       // Audio-playbackRate

const ttsUrl = (text, role) =>
  `/api/elevenlabs/tts?role=${role === 'agent' ? 'agent' : 'counterpart'}&text=${encodeURIComponent((text || '').slice(0, 600))}`

// Ordnet jedem Turn die ECHTE Backend-Propagation zu — KEINE proportionale Schätzung.
// Die propagation_events entsprechen den AGENT-Turns in Reihenfolge: der k-te Agent-Turn
// bekommt das Event mit idx==k (state_id/move_type/edge/score). Nicht-Agent-Turns tragen
// den zuletzt gültigen state_id (carry). Trägt ein Turn bereits state_id (showcase),
// wird dieser bevorzugt.
function buildTrack(turns, events) {
  const ts = turns || [], evs = events || []
  const isAgent = (t) => { const r = (t && t.role) || ''; return r === 'agent' || r === 'ai' }

  // Events nach echtem Agent-Ordinal (idx) ansprechbar machen. Fehlt idx, gilt die
  // Reihenfolge in der Liste (k-tes Event = k-ter Agent-Turn).
  const byIdx = new Map()
  evs.forEach((e, j) => {
    const key = Number.isInteger(e?.idx) ? e.idx : j
    if (!byIdx.has(key)) byIdx.set(key, e)
  })

  let carry = null, prev = null, agentK = -1
  return ts.map((t) => {
    const agent = isAgent(t)
    const ev = agent ? byIdx.get(++agentK) : null

    // Turn-eigener state_id (showcase) hat Vorrang; sonst der ECHTE Event-state_id.
    let sid = t.state_id || null
    if (!sid && ev) sid = ev.state_id || ev.to_state || (ev.edge && ev.edge.target) || null
    let mv = t.move_type || (ev ? ev.move_type || null : null)

    if (sid) carry = sid

    // Kante: bevorzugt die ECHTE Backend-Kante des Events, sonst die tatsächlich
    // gegangene Zustandsänderung (prev -> carry).
    let edge = null
    if (ev && ev.edge && ev.edge.source && ev.edge.target) edge = { source: ev.edge.source, target: ev.edge.target }
    else if (prev && carry && prev !== carry) edge = { source: prev, target: carry }
    if (carry) prev = carry

    const score = ev && ev.score != null ? ev.score : null
    return { role: t.role || 'agent', text: t.text || '', state_id: carry, move_type: mv || null, edge, score }
  })
}

export function useCallPlayer() {
  const [track, setTrack] = useState([])
  const [meta, setMeta] = useState({})
  const [step, setStep] = useState(-1)
  const [playing, setPlaying] = useState(false)
  const [speaking, setSpeaking] = useState(false)
  const [speed, setSpeedState] = useState(1)
  const [muted, setMutedState] = useState(false)
  const [error, setError] = useState(null)

  const trackRef = useRef([]); trackRef.current = track
  const stepRef = useRef(-1)
  const playingRef = useRef(false)
  const speedRef = useRef(1)
  const mutedRef = useRef(false)
  const fbTimer = useRef(null)
  const audioRef = useRef(null)
  const voicesRef = useRef([])

  const synth = typeof window !== 'undefined' ? window.speechSynthesis : null

  useEffect(() => {
    if (!synth) return
    const load = () => { voicesRef.current = synth.getVoices() || [] }
    load(); synth.addEventListener?.('voiceschanged', load)
    return () => { try { synth.cancel() } catch (_) {} ; synth.removeEventListener?.('voiceschanged', load) }
  }, []) // eslint-disable-line
  useEffect(() => () => { stopAudio(); clearTimers() }, []) // eslint-disable-line

  function pickVoice(role) {
    const all = voicesRef.current
    const de = all.filter((v) => /^de/i.test(v.lang))
    const list = de.length ? de : all
    if (!list.length) return null
    return role === 'agent' ? list[0] : list[1] || list[0]
  }

  const clearTimers = () => { if (fbTimer.current) { clearTimeout(fbTimer.current); fbTimer.current = null } }
  const stopAudio = () => { const a = audioRef.current; if (a) { try { a.pause(); a.removeAttribute('src'); a.load() } catch (_) {} audioRef.current = null } }

  const stopAll = useCallback(() => {
    playingRef.current = false; setPlaying(false); setSpeaking(false)
    if (synth) { try { synth.cancel() } catch (_) {} }
    stopAudio(); clearTimers()
  }, []) // eslint-disable-line

  const load = useCallback(async (tid) => {
    stopAll(); setStep(-1); stepRef.current = -1; setError(null)
    if (!tid) { setTrack([]); setMeta({}); return [] }
    try {
      const d = await replayTranscript(tid)
      const tr = buildTrack(d?.turns || [], d?.propagation_events || [])
      trackRef.current = tr
      setTrack(tr)
      setMeta({ score: d?.score, outcome: d?.outcome, turns: d?.turns || [] })
      return tr
    } catch (e) { setError(e?.message || 'Laden fehlgeschlagen'); return [] }
  }, [stopAll])

  function estimateMs(text) {
    const words = (text || '').split(/\s+/).filter(Boolean).length
    return Math.max(850, words * 360) / (speedRef.current || 1)
  }

  // Nächsten Turn vorab in den Backend-Cache holen (verdeckt die Generierungs-Latenz).
  function prefetch(i) {
    const t = trackRef.current[i]; if (!t) return
    const text = (t.text || '').replace(/\[.*?\]/g, '').trim(); if (!text) return
    try { fetch(ttsUrl(text, t.role)).catch(() => {}) } catch (_) {}
  }

  // Notfall: Browser-Sprachausgabe (kein Key / Audio-Fehler).
  function browserSpeak(text, turn, done) {
    if (synth && !mutedRef.current) {
      try {
        const u = new SpeechSynthesisUtterance(text)
        const v = pickVoice(turn.role); if (v) u.voice = v
        u.lang = 'de-DE'; u.rate = Math.min(3, RATE_SS[speedRef.current] || 1); u.pitch = turn.role === 'agent' ? 1.05 : 0.9
        u.onend = done; u.onerror = () => {}
        setSpeaking(true); synth.speak(u)
        clearTimers(); fbTimer.current = setTimeout(() => { try { synth.cancel() } catch (_) {} done() }, estimateMs(text) * 1.7)
        return
      } catch (_) {}
    }
    clearTimers(); fbTimer.current = setTimeout(done, estimateMs(text))
  }

  const speakStep = useCallback((i) => {
    const tr = trackRef.current
    if (!playingRef.current) return
    if (i >= tr.length) { playingRef.current = false; setPlaying(false); setSpeaking(false); return }
    setStep(i); stepRef.current = i
    const turn = tr[i]
    const text = (turn.text || '').replace(/\[.*?\]/g, '').trim()  // [Musik]/[Tastatur] nicht sprechen
    clearTimers(); stopAudio()
    let advanced = false
    const go = () => { if (advanced) return; advanced = true; clearTimers(); stopAudio(); if (playingRef.current) speakStep(i + 1) }

    if (!text) { fbTimer.current = setTimeout(go, 850 / (speedRef.current || 1)); return }   // Pause-Turn
    prefetch(i + 1)
    if (mutedRef.current) { fbTimer.current = setTimeout(go, estimateMs(text)); return }      // stumm: nur Timing

    try {
      const a = new Audio(ttsUrl(text, turn.role))
      audioRef.current = a
      a.playbackRate = Math.min(4, RATE_PB[speedRef.current] || 1)
      a.onplaying = () => setSpeaking(true)
      a.onended = () => { setSpeaking(false); go() }
      a.onloadedmetadata = () => {
        if (isFinite(a.duration) && a.duration > 0) {
          clearTimers()
          fbTimer.current = setTimeout(go, (a.duration / (a.playbackRate || 1)) * 1000 + 700) // Sicherheit, falls onended ausbleibt
        }
      }
      a.onerror = () => browserSpeak(text, turn, go)
      const p = a.play()
      if (p && p.catch) p.catch(() => browserSpeak(text, turn, go))
    } catch (_) { browserSpeak(text, turn, go) }

    // Globaler Sicherheits-Timer, falls weder Audio lädt noch endet (z.B. ganz ohne Audio).
    if (!fbTimer.current) fbTimer.current = setTimeout(go, estimateMs(text) * 2.5 + 6000)
  }, []) // eslint-disable-line

  const play = useCallback(() => {
    if (!trackRef.current.length) return
    if (synth) { try { synth.cancel() } catch (_) {} }
    playingRef.current = true; setPlaying(true)
    const s = stepRef.current
    const from = s < 0 || s >= trackRef.current.length - 1 ? 0 : s
    speakStep(from)
  }, [speakStep])

  const pause = useCallback(() => { playingRef.current = false; setPlaying(false); setSpeaking(false); if (synth) { try { synth.cancel() } catch (_) {} } stopAudio(); clearTimers() }, [])
  const stepNext = useCallback(() => {
    playingRef.current = false; setPlaying(false); if (synth) { try { synth.cancel() } catch (_) {} } stopAudio(); clearTimers()
    setStep((s) => { const n = Math.min(s + 1, trackRef.current.length - 1); stepRef.current = n; return n })
  }, [])
  const reset = useCallback(() => { stopAll(); setStep(-1); stepRef.current = -1 }, [stopAll])

  const setSpeed = useCallback((sp) => { speedRef.current = sp; setSpeedState(sp); if (audioRef.current) { try { audioRef.current.playbackRate = Math.min(4, RATE_PB[sp] || 1) } catch (_) {} } }, [])
  const setMuted = useCallback((m) => { mutedRef.current = m; setMutedState(m); if (m) { if (synth) { try { synth.cancel() } catch (_) {} } if (audioRef.current) audioRef.current.muted = true } }, [])

  // ── Live-Modus: Schritte direkt einspeisen ──
  // Der Live-Pfad liefert pro Turn nur state_id/move_type (kein fertiges edge).
  // Damit die GEGANGENE Kante im Graph aufleuchtet, leiten wir sie hier — wie in
  // buildTrack — aus dem zuletzt aktiven Zustand ab (prev -> aktuell). So waechst
  // der Graph mit jedem next_turn sichtbar mit (Knoten + Kante), nicht nur die Knoten.
  const pushLiveStep = useCallback((ev) => {
    if (!ev) return
    const sid = ev.to_state || ev.state_id || null
    setTrack((prev) => {
      // letzten gueltigen Zustand der bisherigen Spur finden (carry).
      let prevState = null
      for (let i = prev.length - 1; i >= 0; i--) { if (prev[i].state_id) { prevState = prev[i].state_id; break } }
      let edge = null
      if (ev.edge && ev.edge.source && ev.edge.target) edge = { source: ev.edge.source, target: ev.edge.target }
      else if (prevState && sid && prevState !== sid) edge = { source: prevState, target: sid }
      const item = {
        role: 'system', text: '',
        state_id: sid,
        move_type: ev.move_type || null,
        edge,
        score: ev.score || null,
      }
      const nx = [...prev, item]
      trackRef.current = nx; stepRef.current = nx.length - 1; setStep(nx.length - 1)
      return nx
    })
  }, [])
  const resetLive = useCallback(() => { stopAll(); setTrack([]); trackRef.current = []; setStep(-1); stepRef.current = -1 }, [stopAll])

  // ── Abgeleiteter Graph-/Anzeige-State ──
  const cur = step >= 0 && step < track.length ? track[step] : null
  const activeNodeId = cur ? cur.state_id : null
  const traversedEdge = cur ? cur.edge : null
  const move = cur ? cur.move_type : null
  const score = cur ? cur.score : (meta && meta.score) || null
  const path = useMemo(() => {
    if (step < 0) return null
    const seq = []
    for (let i = 0; i <= step && i < track.length; i++) { const s = track[i].state_id; if (s && !seq.includes(s)) seq.push(s) }
    return seq
  }, [track, step])

  return {
    events: track, step, playing, meta, error, speed, setSpeed,
    load, play, pause, stepNext, reset, pushLiveStep, resetLive,
    activeNodeId, traversedEdge, move, score, path,
    revealed: step >= 0 ? path : null,
    total: track.length,
    atEnd: step >= 0 && step >= track.length - 1,
    isIdle: step < 0,
    speaking, muted, setMuted, audioSupported: true,
  }
}
