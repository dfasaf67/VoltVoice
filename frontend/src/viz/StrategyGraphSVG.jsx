import React, { useMemo, useRef, useState, useCallback } from 'react'
import { humanMove } from '../lib/labels.js'

// ─────────────────────────────────────────────────────────────────────────
// StrategyGraphSVG — 100% BACKEND-GETRIEBENER SVG-Strategie-Graph.
// KEINE Parallelstruktur: weder hartcodiertes Layout (x/y) noch erfundene
// Fallback-Kanten/Gewichte. Knoten-Positionen kommen aus node.x/node.y
// (vom Backend), Kanten + Gewichte aus graphData.edges (alpha/beta/weight).
// Fehlt graphData/edges (oder fehlen die Positionen), zeigen wir einen
// sauberen Lade-/Leerzustand statt Fake-Daten.
//
// Aktiver Knoten, durchlaufener Pfad, revealed-Knoten und Move-Badge kommen
// AUSSCHLIESSLICH aus Props (vom Replay-Treiber bzw. live_step).
//
// Zoom/Pan: Inhalt liegt in <g transform="translate(panX,panY) scale(k)">.
// Mausrad zoomt am Cursor (k 0.5..3), Ziehen pant, Doppelklick setzt zurück.
//
// Props:
//   graphData     {nodes:[{id,label,type,x,y}], edges:[{id,source,target,move_type,weight,alpha,beta}]}
//   activeNodeId  string|null  — leuchtet auf (nur wenn gesetzt)
//   traversedEdge {source,target}|null  — aktuell gewählte Kante (grüner Puls)
//   path          string[]|null  — Knoten- ODER Kanten-IDs des bisher gelaufenen Pfads
//   revealed      string[]|null  — nur diese Knoten zeigen (mitwachsend); null = alles
//   move          string|null  — aktueller Move → Movebadge (nur wenn gesetzt)
//   variant       'full' | 'mini'  — mini blendet die Movebadge ein
// ─────────────────────────────────────────────────────────────────────────

const TYPE_COL = { intent: '#2B7FEB', action: '#15A37A', gate: '#E08A1E', terminal: '#7C6BE0' }
const TYPE_SOFT = { intent: '#E4EFFC', action: '#E7F4EF', gate: '#FBF0DD', terminal: '#EEEAFB' }
const GOOD = '#15A37A'

// Gewicht einer Backend-Kante: bevorzugt weight, sonst aus alpha/beta.
function edgeWeight(e) {
  if (typeof e.weight === 'number' && Number.isFinite(e.weight)) return e.weight
  const a = Number(e.alpha), b = Number(e.beta)
  return Number.isFinite(a) && Number.isFinite(b) && a + b > 0 ? a / (a + b) : 0.5
}

// Baut die Render-Daten AUSSCHLIESSLICH aus dem Backend-Graphen.
// Liefert { nodes, edges } nur, wenn echte Knoten MIT Positionen vorhanden
// sind; andernfalls null (→ Leer-/Ladezustand). Keine erfundenen Defaults.
function normalize(graphData) {
  const rawNodes = graphData && Array.isArray(graphData.nodes) ? graphData.nodes : null
  if (!rawNodes || !rawNodes.length) return null

  const nodes = {}
  rawNodes.forEach((n) => {
    if (!n || !n.id) return
    const x = Number(n.x), y = Number(n.y)
    if (!Number.isFinite(x) || !Number.isFinite(y)) return // ohne Position kein Knoten
    nodes[n.id] = {
      x, y,
      label: n.label || n.id,
      tooltip: n.tooltip || '',
      type: n.type || 'terminal',
    }
  })
  if (!Object.keys(nodes).length) return null // keine positionierten Knoten → Leerzustand

  const rawEdges = graphData && Array.isArray(graphData.edges) ? graphData.edges : null
  const edges = (rawEdges || [])
    .map((e) => ({
      id: e.id || `${e.source}->${e.target}`,
      source: e.source,
      target: e.target,
      weight: edgeWeight(e),
    }))
    .filter((e) => nodes[e.source] && nodes[e.target])

  return { nodes, edges }
}

function resolvePathEdges(path, edges, traversedEdge) {
  const set = new Set()
  if (Array.isArray(path) && path.length) {
    const ids = new Set(edges.map((e) => e.id))
    const asIds = path.filter((p) => ids.has(p))
    if (asIds.length) asIds.forEach((id) => set.add(id))
    else for (let i = 0; i < path.length - 1; i++) {
      const hit = edges.find((e) => e.source === path[i] && e.target === path[i + 1]); if (hit) set.add(hit.id)
    }
  }
  if (traversedEdge?.source && traversedEdge?.target) {
    const hit = edges.find((e) => e.source === traversedEdge.source && e.target === traversedEdge.target); if (hit) set.add(hit.id)
  }
  return set
}

export const NODE_TYPE_LEGEND = [
  { type: 'intent', label: 'Absicht', color: TYPE_COL.intent },
  { type: 'action', label: 'Aktion', color: TYPE_COL.action },
  { type: 'gate', label: 'Prüfpunkt', color: TYPE_COL.gate },
  { type: 'terminal', label: 'Ende', color: TYPE_COL.terminal },
]

const K_MIN = 0.5, K_MAX = 3
// Fallback-viewBox nur für den Leerzustand (keine Knoten zum Rahmen da).
const EMPTY_VB_W = 800, EMPTY_VB_H = 1060
const PAD = 80 // Luft um die Backend-Knoten herum (für Label-Boxen + Glow).

export default function StrategyGraphSVG({ graphData, activeNodeId = null, traversedEdge = null, path = null, move = null, variant = 'full', revealed = null }) {
  // Alle Render-Daten + dynamische viewBox aus den Backend-Knoten.
  const model = useMemo(() => {
    const norm = normalize(graphData)
    if (!norm) return null
    const ps = resolvePathEdges(path, norm.edges, traversedEdge)
    let last = null
    if (traversedEdge?.source && traversedEdge?.target) {
      const hit = norm.edges.find((e) => e.source === traversedEdge.source && e.target === traversedEdge.target); last = hit?.id || null
    }
    // viewBox dynamisch aus min/max der Backend-x/y.
    const xs = Object.values(norm.nodes).map((n) => n.x)
    const ys = Object.values(norm.nodes).map((n) => n.y)
    const minX = Math.min(...xs) - PAD, maxX = Math.max(...xs) + PAD
    const minY = Math.min(...ys) - PAD, maxY = Math.max(...ys) + PAD
    const vb = { x: minX, y: minY, w: Math.max(1, maxX - minX), h: Math.max(1, maxY - minY) }
    return { nodes: norm.nodes, edges: norm.edges, pathSet: ps, lastEdgeId: last, vb }
  }, [graphData, traversedEdge, path])

  const revealedSet = revealed && revealed.length ? new Set(revealed) : null

  // ── Zoom/Pan-State ─────────────────────────────────────────────────────
  const svgRef = useRef(null)
  const [view, setView] = useState({ k: 1, x: 0, y: 0 })
  const drag = useRef(null)

  const vb = model?.vb || { x: 0, y: 0, w: EMPTY_VB_W, h: EMPTY_VB_H }

  // Cursor-Position in viewBox-Koordinaten (vor der g-Transform).
  const toVB = useCallback((clientX, clientY) => {
    const svg = svgRef.current
    if (!svg) return { x: vb.x, y: vb.y }
    const r = svg.getBoundingClientRect()
    // preserveAspectRatio xMidYMid meet: einheitliche Skalierung + Zentrierung.
    const scale = Math.min(r.width / vb.w, r.height / vb.h)
    const offX = (r.width - vb.w * scale) / 2
    const offY = (r.height - vb.h * scale) / 2
    return { x: vb.x + (clientX - r.left - offX) / scale, y: vb.y + (clientY - r.top - offY) / scale }
  }, [vb.x, vb.y, vb.w, vb.h])

  const onWheel = useCallback((ev) => {
    ev.preventDefault()
    const p = toVB(ev.clientX, ev.clientY)
    setView((v) => {
      const factor = ev.deltaY < 0 ? 1.12 : 1 / 1.12
      const k = Math.max(K_MIN, Math.min(K_MAX, v.k * factor))
      // Punkt unter dem Cursor fixieren: world = (p - pan)/k bleibt konstant.
      const x = p.x - (p.x - v.x) * (k / v.k)
      const y = p.y - (p.y - v.y) * (k / v.k)
      return { k, x, y }
    })
  }, [toVB])

  const onPointerDown = useCallback((ev) => {
    if (ev.button !== 0) return
    ev.currentTarget.setPointerCapture?.(ev.pointerId)
    const p = toVB(ev.clientX, ev.clientY)
    drag.current = { startX: p.x, startY: p.y, panX: view.x, panY: view.y }
  }, [toVB, view.x, view.y])

  const onPointerMove = useCallback((ev) => {
    if (!drag.current) return
    const p = toVB(ev.clientX, ev.clientY)
    const d = drag.current
    setView((v) => ({ ...v, x: d.panX + (p.x - d.startX), y: d.panY + (p.y - d.startY) }))
  }, [toVB])

  const endDrag = useCallback((ev) => {
    if (drag.current) { ev.currentTarget?.releasePointerCapture?.(ev.pointerId); drag.current = null }
  }, [])

  const resetView = useCallback(() => setView({ k: 1, x: 0, y: 0 }), [])

  const zoomBy = useCallback((factor) => {
    setView((v) => {
      const k = Math.max(K_MIN, Math.min(K_MAX, v.k * factor))
      // um die viewBox-Mitte zoomen
      const cx = vb.x + vb.w / 2, cy = vb.y + vb.h / 2
      const x = cx - (cx - v.x) * (k / v.k)
      const y = cy - (cy - v.y) * (k / v.k)
      return { k, x, y }
    })
  }, [vb.x, vb.y, vb.w, vb.h])

  // ── Lade-/Leerzustand: kein Backend-Graph → keine Fake-Daten ───────────
  if (!model) {
    const loading = !graphData // noch gar nichts geladen
    return (
      <div className="graphwrap" style={{ height: '100%', flex: 1, position: 'relative', display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <div style={{ textAlign: 'center', color: '#8A8C86', fontFamily: 'Hanken Grotesk, sans-serif' }}>
          <div style={{ fontSize: 15, fontWeight: 700, color: '#5C5E58' }}>
            {loading ? 'Ablauf wird geladen' : 'Ablauf nicht verfügbar'}
          </div>
          <div style={{ fontSize: 12, marginTop: 6 }}>
            {loading ? 'Die Gesprächs-Strategie wird abgerufen …' : 'Keine Schritte erhalten.'}
          </div>
        </div>
      </div>
    )
  }

  const { nodes, edges, pathSet, lastEdgeId } = model

  // Hintergrund-Punktraster über die dynamische viewBox.
  const grid = []
  const gStep = 40
  for (let gx = Math.ceil(vb.x / gStep) * gStep; gx < vb.x + vb.w; gx += gStep)
    for (let gy = Math.ceil(vb.y / gStep) * gStep; gy < vb.y + vb.h; gy += gStep)
      grid.push(<circle key={`g${gx}-${gy}`} cx={gx} cy={gy} r="1" fill="#E2E2DC" />)

  const activeNode = activeNodeId && nodes[activeNodeId] ? activeNodeId : null

  return (
    <div className="graphwrap" style={{ height: '100%', flex: 1, position: 'relative' }}>
      <svg
        ref={svgRef}
        viewBox={`${vb.x} ${vb.y} ${vb.w} ${vb.h}`}
        preserveAspectRatio="xMidYMid meet"
        style={{ touchAction: 'none', cursor: drag.current ? 'grabbing' : 'grab' }}
        onWheel={onWheel}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={endDrag}
        onPointerLeave={endDrag}
        onDoubleClick={resetView}
      >
        <defs><filter id="glowF" x="-60%" y="-60%" width="220%" height="220%"><feGaussianBlur stdDeviation="7" /></filter></defs>
        {/* Hintergrund-Rechteck fängt Wheel/Drag auch in leeren Bereichen. */}
        <rect x={vb.x} y={vb.y} width={vb.w} height={vb.h} fill="transparent" />
        <g transform={`translate(${view.x} ${view.y}) scale(${view.k})`}>
          {grid}
          {edges.map((e) => {
            if (revealedSet && (!revealedSet.has(e.source) || !revealedSet.has(e.target))) return null
            const n1 = nodes[e.source], n2 = nodes[e.target], w = e.weight
            const on = pathSet.has(e.id), isLast = e.id === lastEdgeId
            const mx = (n1.x + n2.x) / 2, my = (n1.y + n2.y) / 2 - 22
            const d = `M${n1.x} ${n1.y} Q ${mx} ${my} ${n2.x} ${n2.y}`
            const col = on ? GOOD : `rgba(140,150,140,${(0.18 + w * 0.5).toFixed(2)})`
            const sw = on ? (isLast ? 3.4 : 2.6) : (0.8 + w * 1.6)
            return (
              <g key={e.id}>
                <path d={d} fill="none" stroke={col} strokeWidth={sw.toFixed(1)} />
                {isLast && <circle r="4" fill={GOOD}><animateMotion dur="1.6s" repeatCount="indefinite" path={d} /></circle>}
              </g>
            )
          })}
          {Object.entries(nodes).map(([id, n]) => {
            if (revealedSet && !revealedSet.has(id)) return null
            const col = TYPE_COL[n.type] || '#7C6BE0', soft = TYPE_SOFT[n.type] || '#EEEAFB'
            const isActive = id === activeNode
            const w = Math.max(104, n.label.length * 6.8 + 28), h = 33, x = n.x - w / 2, y = n.y - h / 2
            return (
              <g key={id}>
                {n.tooltip && <title>{n.tooltip}</title>}
                {isActive && <rect x={x - 5} y={y - 5} width={w + 10} height={h + 10} rx="12" fill={col} opacity="0.25" filter="url(#glowF)"><animate attributeName="opacity" values="0.12;0.36;0.12" dur="1.6s" repeatCount="indefinite" /></rect>}
                <rect x={x} y={y} width={w} height={h} rx="10" fill={isActive ? col : soft} stroke={col} strokeWidth={isActive ? 0 : 1.4} />
                <circle cx={x + 14} cy={n.y} r="4" fill={isActive ? '#fff' : col} />
                <text x={x + 25} y={n.y + 4} fontFamily="Hanken Grotesk, sans-serif" fontSize="11.5" fontWeight="700" fill={isActive ? '#fff' : '#191A18'}>{n.label}</text>
              </g>
            )
          })}
        </g>
      </svg>

      {/* Zoom-Steuerung oben rechts */}
      <div className="gzoom" style={{ position: 'absolute', top: 10, right: 10, display: 'flex', flexDirection: 'column', gap: 4, zIndex: 2 }}>
        <button type="button" className="gzoom-b" title="Vergrößern" onClick={() => zoomBy(1.25)}
          style={zoomBtnStyle}>＋</button>
        <button type="button" className="gzoom-b" title="Verkleinern" onClick={() => zoomBy(1 / 1.25)}
          style={zoomBtnStyle}>−</button>
        <button type="button" className="gzoom-b" title="Zurücksetzen" onClick={resetView}
          style={{ ...zoomBtnStyle, fontSize: 11 }}>⟳</button>
      </div>

      <div className="gleg">
        {NODE_TYPE_LEGEND.map((l) => <span key={l.type} className="glegit"><span className="d" style={{ background: l.color }} />{l.label}</span>)}
      </div>
      {variant === 'mini' && move && (
        <div className="movebadge">
          <div className="mb-k">Aktueller Zug</div>
          <div className="mb-t">{humanMove(move)}</div>
          <div className="mb-d">{activeNode ? <>weiter zu <b>{nodes[activeNode]?.label || activeNode}</b></> : 'läuft…'}</div>
        </div>
      )}
    </div>
  )
}

const zoomBtnStyle = {
  width: 26, height: 26, borderRadius: 8, border: '1px solid #D8D8D2',
  background: '#FFFFFFEE', color: '#191A18', fontSize: 15, fontWeight: 700,
  lineHeight: '1', cursor: 'pointer', display: 'flex', alignItems: 'center',
  justifyContent: 'center', boxShadow: '0 1px 3px rgba(0,0,0,0.12)',
}
