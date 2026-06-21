// useReplay — DER Propagations-Treiber. Holt die echten propagation_events eines
// Transkripts (/api/pipeline/replay) und steppt sie über die Zeit durch, sodass der
// Strategie-Graph LIVE propagiert (aktiver Knoten + Pfad + Move + Score wandern mit).
// Genutzt von StrategyTab (Sim-Replay) und LiveCallTab (Replay-Modus). Für den echten
// ElevenLabs-Call schiebt LiveCall einzelne Schritte via pushLiveStep() in denselben State.
import { useCallback, useEffect, useRef, useState } from 'react'
import { replayTranscript } from './api.js'

const STEP_MS = 950

export function useReplay(stepMs = STEP_MS) {
  const [events, setEvents] = useState([])     // echte propagation_events
  const [step, setStep] = useState(-1)         // -1 = idle (nichts aktiv)
  const [playing, setPlaying] = useState(false)
  const [meta, setMeta] = useState({})         // {score, outcome, turns}
  const [error, setError] = useState(null)
  const [speed, setSpeedState] = useState(1)   // 1× / 2× / 4× / 8×
  const timer = useRef(null)
  const speedRef = useRef(1)
  const eventsRef = useRef([])
  eventsRef.current = events

  const clearTimer = () => { if (timer.current) { clearTimeout(timer.current); timer.current = null } }
  useEffect(() => clearTimer, [])
  const setSpeed = useCallback((s) => { speedRef.current = s; setSpeedState(s) }, [])

  // Transkript laden (echte Events) und an den Anfang stellen.
  const load = useCallback(async (transcriptId) => {
    clearTimer(); setPlaying(false); setStep(-1); setError(null)
    if (!transcriptId) { setEvents([]); setMeta({}); return [] }
    try {
      const d = await replayTranscript(transcriptId)
      const evs = d?.propagation_events || d?.events || []
      eventsRef.current = evs   // SYNCHRON: sonst sieht ein direkt nach `await load()`
                                // aufgerufenes play() den Ref noch leer (Race) → kein Abspielen.
      setEvents(evs)
      setMeta({ score: d?.score, outcome: d?.outcome, turns: d?.turns || [] })
      return evs
    } catch (e) {
      setError(e?.message || 'Replay fehlgeschlagen'); setEvents([]); setMeta({}); return []
    }
  }, [])

  // Selbst-planende Schleife: liest speedRef bei jedem Schritt → Speed-Änderung
  // (1×/2×/4×/8×) wirkt sofort, ohne Replay-Neustart.
  const schedule = useCallback(() => {
    clearTimer()
    timer.current = setTimeout(() => {
      setStep((s) => {
        const n = eventsRef.current.length
        if (s >= n - 1) { clearTimer(); setPlaying(false); return s }
        return s + 1
      })
      schedule()
    }, Math.max(120, stepMs / (speedRef.current || 1)))
  }, [stepMs])

  const play = useCallback(() => {
    if (!eventsRef.current.length) return
    clearTimer(); setPlaying(true)
    setStep((s) => (s >= eventsRef.current.length - 1 ? 0 : s + 1))
    schedule()
  }, [schedule])

  const pause = useCallback(() => { clearTimer(); setPlaying(false) }, [])
  const stepNext = useCallback(() => { clearTimer(); setPlaying(false); setStep((s) => Math.min(s + 1, events.length - 1)) }, [events])
  const reset = useCallback(() => { clearTimer(); setPlaying(false); setStep(-1) }, [])

  // Für den echten Live-Call: einen Schritt direkt einspeisen (gleiches State-Shape).
  const pushLiveStep = useCallback((ev) => {
    if (!ev) return
    setEvents((prev) => { const next = [...prev, ev]; setStep(next.length - 1); return next })
  }, [])
  const resetLive = useCallback(() => { clearTimer(); setPlaying(false); setEvents([]); setStep(-1) }, [])

  // ── Abgeleiteter Live-State für den Graphen ──
  const cur = step >= 0 && step < events.length ? events[step] : null
  const edgeOf = (e) => e?.edge || e?.edge_obj || (e?.state_id && e?.to_state ? { source: e.state_id, target: e.to_state } : null)
  const activeNodeId = cur ? (cur.to_state || cur.state_id || null) : null
  const traversedEdge = cur ? edgeOf(cur) : null
  const move = cur ? (cur.move_type || null) : null
  const score = cur ? (cur.score ?? cur.score_detail ?? null) : null
  // Pfad bis zum aktuellen Schritt: Knoten-Sequenz (state_id … to_state).
  const path = step >= 0
    ? (() => {
        const seq = []
        for (let i = 0; i <= step && i < events.length; i++) {
          const e = events[i]
          if (e.state_id && !seq.includes(e.state_id)) seq.push(e.state_id)
          if (e.to_state && !seq.includes(e.to_state)) seq.push(e.to_state)
        }
        return seq
      })()
    : null

  return {
    events, step, playing, meta, error, speed, setSpeed,
    load, play, pause, stepNext, reset, pushLiveStep, resetLive,
    // Graph-Props (live):
    activeNodeId, traversedEdge, move, score, path,
    revealed: step >= 0 ? path : null,   // mitwachsender Graph: nur Besuchtes (idle=alles)
    total: events.length,
    atEnd: step >= 0 && step >= events.length - 1,
    isIdle: step < 0,
  }
}
