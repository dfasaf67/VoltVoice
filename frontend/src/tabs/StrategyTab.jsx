import React, { useEffect, useMemo, useState } from 'react'
import { getStrategyGraph, getPipelineResults } from '../lib/api.js'
import StrategyGraphViz from '../viz/StrategyGraphViz.jsx'
import { useReplay } from '../lib/useReplay.js'
import { humanState, humanMove, humanOutcome, callTitle } from '../lib/labels.js'

// ─────────────────────────────────────────────────────────────────────────
// StrategyTab — Frame 03 „Gesprächsverlauf" (Clarity-Redesign).
//
// LIVE-FIRST, KEINE MOCKS ALS RENDER-QUELLE:
//   • graphData      ← getStrategyGraph()        (Knoten + Kanten, echte Erfolgsquote)
//   • Transkript-Select ← getPipelineResults().outcomes[]  ({transcript_id, outcome_class})
//   • Gesprächsverlauf ← useReplay() (POST /api/pipeline/replay/{tid}) — der EINZIGE
//                      Treiber. play()/stepNext()/pause()/reset() steppen die echten
//                      Schritte durch; der Graph läuft LIVE durch (aktiver Schritt
//                      leuchtet, Pfad wandert, Zug-Badge) und wächst Schritt für
//                      Schritt mit (revealed). Idle = ganzer Graph (kein Fake).
//   • Top-/Alle-Züge ← getStrategyGraph().edges, Erfolgsquote = α/(α+β), sortiert.
//
// KLARTEXT: keine rohen internen IDs in der UI — alles über lib/labels.js.
//
// Liefert NUR den .stage-Inhalt (pagehead + Panels). Die Shell (.app > .rail +
// .main > .top) kommt aus App.jsx.
// ─────────────────────────────────────────────────────────────────────────

// Erfolgsquote = alpha/(alpha+beta), falls nicht schon vom Backend ergaenzt.
function edgeWeight(e) {
  if (typeof e.weight === 'number') return e.weight
  const a = Number(e.alpha)
  const b = Number(e.beta)
  if (Number.isFinite(a) && Number.isFinite(b) && a + b > 0) return a / (a + b)
  return null
}

const fmtPct = (w) => (w == null ? '—' : `${Math.round(w * 100)} %`)

// Balken-Farbe nach Erfolgsquote (Clarity-Toene).
function barColor(w) {
  return w >= 0.6 ? 'var(--good)' : w >= 0.4 ? 'var(--warn)' : 'var(--bad)'
}

// Speed-Stufen für den Regler.
const SPEEDS = [1, 2, 4, 8]

export default function StrategyTab() {
  const [graph, setGraph] = useState(null)        // echter Graph aus getStrategyGraph()
  const [loadingGraph, setLoadingGraph] = useState(true)
  const [graphErr, setGraphErr] = useState('')

  const [transcripts, setTranscripts] = useState([]) // [{id, label, cls}]
  const [selectedTid, setSelectedTid] = useState('')
  const [loadingTids, setLoadingTids] = useState(true)

  const [movesOpen, setMovesOpen] = useState(false)  // Popup „Alle Züge"

  // ── DER Gesprächsverlauf-Treiber ──
  const r = useReplay()

  // ── Strategie-Graph laden (Live; KEIN Mock-Fallback als Render-Quelle) ──
  useEffect(() => {
    let alive = true
    setLoadingGraph(true)
    getStrategyGraph()
      .then((g) => {
        if (!alive) return
        if (g && Array.isArray(g.nodes) && g.nodes.length) {
          setGraph(g)
          setGraphErr('')
        } else {
          setGraph(null)
          setGraphErr('Gesprächsverlauf leer')
        }
      })
      .catch((e) => { if (alive) { setGraph(null); setGraphErr(e?.message || 'Ablauf nicht ladbar') } })
      .finally(() => { if (alive) setLoadingGraph(false) })
    return () => { alive = false }
  }, [])

  // ── Transkript-Liste aus Pipeline-Outcomes ableiten (menschlich beschriftet) ──
  useEffect(() => {
    let alive = true
    setLoadingTids(true)
    getPipelineResults()
      .then((res) => {
        if (!alive) return
        const list = []
        const seen = new Set()
        let n = 0
        for (const o of (res?.outcomes || [])) {
          const tid = o?.transcript_id
          if (!tid || seen.has(tid)) continue
          seen.add(tid)
          n += 1
          const cls = o?.outcome_class || ''
          // Aussagekräftiger Titel: Szenario-Klartext + Ergebnis (nie "Gespräch N").
          const human = cls ? humanOutcome(cls) : 'Ergebnis offen'
          list.push({ id: tid, cls, label: `${callTitle(tid)} · ${human}` })
        }
        // showcase_long (langer, reicher Klärfall) zuerst + als Default.
        list.sort((a, b) => (String(a.id).startsWith('showcase') ? 0 : 1) - (String(b.id).startsWith('showcase') ? 0 : 1))
        setTranscripts(list)
        if (list.length && !selectedTid) setSelectedTid(list[0].id)
      })
      .catch(() => { if (alive) setTranscripts([]) })
      .finally(() => { if (alive) setLoadingTids(false) })
    return () => { alive = false }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // ── Bei Auswahl: echte Gesprächsschritte laden ──
  useEffect(() => {
    if (selectedTid) r.load(selectedTid)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedTid])

  // sortierte Zugliste (Erfolgsquote) aus den ECHTEN Graph-Kanten.
  const moveList = useMemo(() => {
    const edges = graph?.edges || []
    const out = edges.map((e) => ({
      id: e.id || `${e.source}->${e.target}`,
      source: e.source,
      target: e.target,
      move_type: e.move_type || e.type || '',
      weight: edgeWeight(e),
      alpha: e.alpha,
      beta: e.beta,
    }))
    out.sort((a, b) => (b.weight ?? 0) - (a.weight ?? 0))
    return out
  }, [graph])

  // Knoten-Beschriftung: bevorzugt menschlicher State-Klartext, sonst Graph-Label.
  const labelOf = useMemo(() => {
    const map = new Map((graph?.nodes || []).map((n) => [n.id, n]))
    return (id) => {
      const human = humanState(id)
      if (human) return human
      const n = map.get(id)
      return (n && (n.label || n.id)) || id
    }
  }, [graph])

  const nNodes = graph?.nodes?.length ?? 0
  const nEdges = graph?.edges?.length ?? 0
  const topMoves = moveList.slice(0, 8)
  const hasEvents = r.events.length > 0
  const totalSteps = r.total

  // aktive Kante (für Highlight in der Top-Züge-Tabelle): aus traversedEdge.
  const activeEdgeId = useMemo(() => {
    const te = r.traversedEdge
    if (!te?.source || !te?.target) return null
    const hit = (graph?.edges || []).find((e) => e.source === te.source && e.target === te.target)
    return hit ? (hit.id || `${hit.source}->${hit.target}`) : null
  }, [r.traversedEdge, graph])

  // Status-Zeile fürs Graph-Panel (Klartext + Schritt-Fortschritt).
  const graphMeta = r.isIdle
    ? (selectedTid
        ? (hasEvents ? 'bereit — Abspielen drücken' : 'kein Gesprächsverlauf')
        : 'Gespräch wählen')
    : `Schritt ${r.step + 1} / ${totalSteps} · ${humanState(r.activeNodeId) || '—'}`

  return (
    <div className="stage">
      {/* ── Kopf ── */}
      <div className="pagehead">
        <div>
          <div className="eyebrow">Gesprächs-Strategie</div>
          <h2>Gesprächsverlauf</h2>
          <div className="sub">
            Helligkeit der Verbindung = Erfolgsquote ·{' '}
            {loadingGraph ? 'lädt…' : graphErr ? graphErr : `${nNodes} Schritte · ${nEdges} Züge`}
          </div>
        </div>

        {/* Steuerung: Gespräch wählen · Tempo · Abspielen — in einer ruhigen Zeile */}
        <div className="hactions" style={{ flexWrap: 'wrap', justifyContent: 'flex-end', rowGap: 9 }}>
          <select
            className="sel"
            value={selectedTid}
            onChange={(e) => setSelectedTid(e.target.value)}
            disabled={loadingTids}
            style={{ maxWidth: 260 }}
          >
            {loadingTids
              ? <option value="">— lädt… —</option>
              : transcripts.length === 0
                ? <option value="">— keine Gespräche —</option>
                : transcripts.map((t) => <option key={t.id} value={t.id}>{t.label}</option>)}
          </select>

          {/* Tempo-Regler 1× / 2× / 4× / 8× — Pillen-Pattern wie im Live-Tab */}
          <div className="subnav" style={{ margin: 0 }} role="group" aria-label="Abspielgeschwindigkeit">
            {SPEEDS.map((s) => (
              <button
                key={s}
                className={'subtab' + (r.speed === s ? ' on' : '')}
                onClick={() => r.setSpeed(s)}
                aria-pressed={r.speed === s}
                title={`${s}× Geschwindigkeit`}
              >
                {s}×
              </button>
            ))}
          </div>

          {r.playing
            ? <button className="btn sm danger" onClick={r.pause}>Pause</button>
            : <button className="btn primary" onClick={r.play} disabled={!hasEvents}>
                <svg viewBox="0 0 24 24" fill="currentColor"><path d="M8 5v14l11-7z" /></svg>
                Abspielen
              </button>}
          <button className="btn sm" onClick={r.stepNext} disabled={!hasEvents || r.atEnd}>Schritt ›</button>
          <button className="btn sm" onClick={r.reset} disabled={r.isIdle && !r.playing}>Zurücksetzen</button>
        </div>
      </div>

      {/* ── Zwei Spalten ── */}
      <div className="cols2" style={{ gridTemplateColumns: 'minmax(0,1.55fr) minmax(0,1fr)' }}>
        {/* Links: Ablauf-Graph (LIVE via useReplay, wächst mit) */}
        <div className="panel">
          <div className="panel-h">
            <span className="ph-t">Ablauf</span>
            <span className="ph-m">{graphMeta}</span>
          </div>
          <div className="graphwrap">
            <StrategyGraphViz
              variant="full"
              graphData={graph}
              activeNodeId={r.activeNodeId}
              traversedEdge={r.traversedEdge}
              path={r.path}
              move={r.move}
              revealed={r.revealed}
            />
          </div>
        </div>

        {/* Rechts: Top-Züge (aus echten Graph-Kanten) */}
        <div className="panel">
          <div className="panel-h">
            <span className="ph-t">Top-Züge</span>
            <span className="ph-m">Erfolgsquote</span>
          </div>
          <div style={{ flex: 1, overflow: 'hidden' }}>
            <table className="tbl">
              <thead>
                <tr>
                  <th>Zug</th>
                  <th>von → nach</th>
                  <th style={{ textAlign: 'right' }}>Erfolgsquote</th>
                </tr>
              </thead>
              <tbody>
                {topMoves.length === 0 ? (
                  <tr><td colSpan={3} style={{ color: 'var(--ink2)', textAlign: 'center', padding: 18 }}>
                    {loadingGraph ? 'lädt…' : 'keine Züge'}
                  </td></tr>
                ) : topMoves.map((m) => {
                  const onPath = activeEdgeId && m.id === activeEdgeId
                  return (
                    <tr
                      key={m.id}
                      style={onPath ? { background: 'color-mix(in srgb,var(--good) 12%,#fff)' } : undefined}
                    >
                      <td style={{ color: 'var(--ink)' }}>{humanMove(m.move_type) || '—'}</td>
                      <td style={{ fontSize: 11.5, color: 'var(--ink2)' }}>
                        {labelOf(m.source)} → {labelOf(m.target)}
                      </td>
                      <td style={{ textAlign: 'right' }}><WeightBar weight={m.weight} /></td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
          <div style={{ padding: '11px 14px', borderTop: '1px solid var(--line)', flex: 'none' }}>
            <button
              className="btn sm"
              style={{ width: '100%' }}
              onClick={() => setMovesOpen(true)}
              disabled={nEdges === 0}
            >
              Alle {nEdges} Züge ansehen
            </button>
          </div>
        </div>
      </div>

      {/* ── Popup: Alle Züge (inkl. Erfolgsquote-Detail) ── */}
      <div className={`scrim${movesOpen ? ' on' : ''}`} onClick={() => setMovesOpen(false)}>
        <div className="modal" style={{ maxWidth: 620 }} onClick={(e) => e.stopPropagation()}>
          <div className="modal-h">
            <div>
              <div className="eyebrow">Gesprächsverlauf</div>
              <div className="modal-t">Alle Züge · Erfolgsquote</div>
            </div>
            <button className="modal-x" onClick={() => setMovesOpen(false)}>✕</button>
          </div>
          <div className="modal-b" style={{ padding: 0 }}>
            <table className="tbl">
              <thead>
                <tr>
                  <th>Zug</th>
                  <th>von → nach</th>
                  <th style={{ textAlign: 'right' }}>Erfolgsquote</th>
                </tr>
              </thead>
              <tbody>
                {moveList.map((m) => (
                  <tr key={m.id}>
                    <td style={{ color: 'var(--ink)' }}>{humanMove(m.move_type) || '—'}</td>
                    <td style={{ fontSize: 11.5, color: 'var(--ink2)' }}>
                      {labelOf(m.source)} → {labelOf(m.target)}
                    </td>
                    <td style={{ textAlign: 'right' }}><WeightBar weight={m.weight} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="modal-foot">
            <div style={{ flex: 1 }} />
            <button className="btn sm" onClick={() => setMovesOpen(false)}>Schließen</button>
          </div>
        </div>
      </div>
    </div>
  )
}

// ── kleine Erfolgsquoten-Balken-Anzeige (Clarity-Toene) ──
function WeightBar({ weight }) {
  const w = weight == null ? 0 : Math.max(0, Math.min(1, weight))
  return (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 7, justifyContent: 'flex-end' }}>
      <span style={{ width: 46, height: 6, borderRadius: 3, background: 'var(--sunken)', overflow: 'hidden', display: 'inline-block' }}>
        <span style={{ display: 'block', width: `${Math.round(w * 100)}%`, height: '100%', background: barColor(w) }} />
      </span>
      <span className="mono" style={{ minWidth: 30, textAlign: 'right' }}>{fmtPct(weight)}</span>
    </span>
  )
}
