// StrategyGraphViz — Toggle-Wrapper: sauberer Clarity-SVG-Graph ⇄ cinematischer three.js-Brain.
// Beide Renderer teilen die Props (graphData, activeNodeId, traversedEdge, path, variant, onNodeClick).
// Der Modus wird in localStorage gemerkt. Tabs importieren weiter nur diese Komponente.
import React, { useState } from 'react'
import StrategyGraphSVG from './StrategyGraphSVG.jsx'
import StrategyGraphBrain from './StrategyGraphBrain.jsx'

const KEY = 'vv_graph_mode'

export default function StrategyGraphViz(props) {
  const [mode, setMode] = useState(() => {
    try { return localStorage.getItem(KEY) || 'svg' } catch { return 'svg' }
  })
  const set = (m) => { try { localStorage.setItem(KEY, m) } catch {} ; setMode(m) }

  const brain = mode === 'brain'
  return (
    <div style={{ position: 'relative', height: '100%', width: '100%', borderRadius: 12, overflow: 'hidden', background: brain ? '#080b11' : 'transparent', transition: 'background .2s' }}>
      <div className="subnav" style={{ position: 'absolute', top: 10, left: 10, zIndex: 6, margin: 0 }}>
        <button className={'subtab' + (!brain ? ' on' : '')} onClick={() => set('svg')} title="Gesprächsablauf als Diagramm">▢ Ablauf</button>
        <button className={'subtab' + (brain ? ' on' : '')} onClick={() => set('brain')} title="Räumliche 3D-Ansicht">✦ 3D-Ansicht</button>
      </div>
      {brain ? <StrategyGraphBrain {...props} /> : <StrategyGraphSVG {...props} />}
    </div>
  )
}
