// StrategyGraphBrain — „Neural Geometry"-Renderer (Anthropic-Interpretability-Ästhetik).
// Tiefes Schwarz, feine Partikel-Konstellation, blauer Glow am aktiven Knoten, eine
// fliessende gepunktete Trajektorie entlang des bisher gelaufenen Pfads (wie „State
// becomes a manifold"), UnrealBloom, langsame Rotation. Wächst mit dem Gespräch:
// nur die bis dahin besuchten Knoten/Partikel werden enthüllt.
//
// KEINE Parallelstruktur: Knoten, Kanten und Typen kommen AUSSCHLIESSLICH aus den
// echten Backend-Graphen (graphData.nodes / graphData.edges). Es gibt KEIN hartcodiertes
// LAYOUT, KEINE ORDER-Tabelle und KEINE pos3-Spirale mehr. Die 3D-Positionen werden
// deterministisch aus der echten Graph-Struktur abgeleitet:
//   - Die Gesprächs-Tiefe (y) ist die BFS-Distanz jedes Knotens von der Wurzel
//     (Knoten ohne eingehende Kante) im echten Kantengraphen → tiefere Schritte sinken ab.
//   - Winkel/Radius (x,z) sind eine stabile, deterministische Funktion der Knoten-ID
//     (Hash), terminale Knoten (node.type === 'terminal') stehen weiter aussen.
// Damit ist die Geometrie eine Projektion des echten Graphen, keine separate Layout-Quelle.
//
// Eine HTML-Overlay-Ebene über dem Canvas projiziert in jedem Frame die 3D-Position
// jedes SICHTBAREN Knotens via camera.project() auf 2D-Screenkoordinaten und setzt dort
// ein Klartext-Label (humanState). So sieht man IM 3D-Raum, welcher Gesprächsschritt
// welcher Punkt ist und wie das Gespräch durch die Schritte wandert.
//
// Trajektorie/Glow kommen aus den echten Props (path / activeNodeId) — keine zufällige
// Puls-Simulation.
//
// Props: graphData, activeNodeId, traversedEdge, path (Knoten-Sequenz), revealed (Set/Array
//        von Knoten-IDs; fehlt -> path), move.
import React, { useEffect, useRef } from 'react'
import { humanState, humanMove } from '../lib/labels.js'

const TYPE_RGB = {
  intent: [0.36, 0.62, 1.0], action: [0.20, 0.86, 0.62], gate: [0.95, 0.62, 0.22],
  terminal: [0.62, 0.50, 0.95], default: [0.7, 0.75, 0.85],
}
const ACTIVE_RGB = [0.45, 0.78, 1.0]

function hashOf(id) { let h = 0; for (let k = 0; k < id.length; k++) h = (h * 31 + id.charCodeAt(k)) % 1000; return h }

// BFS-Tiefe jedes Knotens aus dem ECHTEN Kantengraphen: Distanz von den Wurzeln
// (Knoten ohne eingehende Kante). Liefert eine Map id -> Ebene (0 = Einstieg).
function computeDepths(nodeIds, edges) {
  const idSet = new Set(nodeIds)
  const adj = new Map(); nodeIds.forEach((id) => adj.set(id, []))
  const hasIncoming = new Set()
  for (const e of edges || []) {
    if (!idSet.has(e.source) || !idSet.has(e.target)) continue
    if (e.source === e.target) continue // Selbst-Schleife (z.B. WARTESCHLEIFE) zählt nicht als Tiefe
    adj.get(e.source).push(e.target)
    hasIncoming.add(e.target)
  }
  const depth = new Map()
  const roots = nodeIds.filter((id) => !hasIncoming.has(id))
  const queue = (roots.length ? roots : nodeIds.slice(0, 1)).map((id) => { depth.set(id, 0); return id })
  let head = 0
  while (head < queue.length) {
    const cur = queue[head++]; const d = depth.get(cur)
    for (const nxt of adj.get(cur) || []) {
      if (!depth.has(nxt)) { depth.set(nxt, d + 1); queue.push(nxt) }
    }
  }
  // Knoten ohne erreichte Tiefe (isoliert) ans Ende hängen.
  let maxD = 0; depth.forEach((v) => { if (v > maxD) maxD = v })
  nodeIds.forEach((id) => { if (!depth.has(id)) depth.set(id, maxD + 1) })
  return depth
}

export default function StrategyGraphBrain({ graphData, activeNodeId = null, traversedEdge = null, path = null, revealed = null, move = null }) {
  const mountRef = useRef(null)
  const labelLayerRef = useRef(null)
  const apiRef = useRef(null)

  useEffect(() => {
    let disposed = false
    let cleanup = () => {}
    const el = mountRef.current
    const labelLayer = labelLayerRef.current
    if (!el) return

    ;(async () => {
      const THREE = await import('three')
      let EffectComposer, RenderPass, UnrealBloomPass
      try {
        ;({ EffectComposer } = await import('three/examples/jsm/postprocessing/EffectComposer.js'))
        ;({ RenderPass } = await import('three/examples/jsm/postprocessing/RenderPass.js'))
        ;({ UnrealBloomPass } = await import('three/examples/jsm/postprocessing/UnrealBloomPass.js'))
      } catch (_) {}
      if (disposed) return

      const W = el.clientWidth || 600, H = el.clientHeight || 500
      const renderer = new THREE.WebGLRenderer({ antialias: true })
      renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2))
      renderer.setSize(W, H)
      renderer.setClearColor(0x05060a, 1)
      el.appendChild(renderer.domElement)

      const scene = new THREE.Scene()
      const camera = new THREE.PerspectiveCamera(54, W / H, 0.1, 100)
      camera.position.set(0, 1.6, 17)
      camera.lookAt(0, 0, 0)

      const cv = document.createElement('canvas'); cv.width = cv.height = 64
      const g = cv.getContext('2d')
      const grd = g.createRadialGradient(32, 32, 0, 32, 32, 32)
      grd.addColorStop(0, 'rgba(255,255,255,1)'); grd.addColorStop(0.25, 'rgba(255,255,255,0.85)')
      grd.addColorStop(0.55, 'rgba(255,255,255,0.25)'); grd.addColorStop(1, 'rgba(255,255,255,0)')
      g.fillStyle = grd; g.fillRect(0, 0, 64, 64)
      const sprite = new THREE.CanvasTexture(cv)

      // ── Knoten/Kanten AUSSCHLIESSLICH aus dem echten Backend-Graphen ──────────
      const liveNodes = (graphData?.nodes || []).filter((n) => n && n.id)
      const nodeIds = liveNodes.map((n) => n.id)
      const typeOf = {}; liveNodes.forEach((n) => { typeOf[n.id] = n.type || 'default' })
      const edges = graphData?.edges || []

      // 3D-Positionen aus echter Graph-Struktur ableiten:
      //   y = invertierte BFS-Tiefe (Einstieg oben, spätere Schritte tiefer)
      //   x/z = deterministische Spirale aus Tiefe + Knoten-Hash (stabil pro id)
      const depth = computeDepths(nodeIds, edges)
      let maxD = 0; depth.forEach((v) => { if (v > maxD) maxD = v })
      const span = maxD > 0 ? maxD : 1
      const nodePos = {}
      nodeIds.forEach((id) => {
        const d = depth.get(id) || 0
        const h = hashOf(id)
        const term = typeOf[id] === 'terminal'
        // Tiefe → Höhe: oben (Einstieg) nach unten (Abschluss/Terminal), zentriert.
        const y = (span * 0.5 - d) * 1.16 + (h % 5) / 5 * 0.4
        // Winkel folgt der Tiefe (Spirale) + stabiler Hash-Offset; Radius aus Hash.
        const ang = d * 0.66 + (h % 100) / 100 * 0.42
        const rad = (term ? 7.0 : 4.3) + (h % 7) / 7 * 0.7
        const x = Math.cos(ang) * rad
        const z = Math.sin(ang) * rad
        nodePos[id] = [x, y, z]
      })

      const N = nodeIds.length

      // ── Ambiente-Partikelwolke je echtem Knoten ──────────────────────────────
      const AMB = N ? 1400 : 0
      const aPos = new Float32Array(AMB * 3), aCol = new Float32Array(AMB * 3), aHome = []
      for (let i = 0; i < AMB; i++) {
        const home = nodeIds[i % N]
        const base = nodePos[home]
        const r = 0.35 + Math.pow((i % 97) / 97, 0.7) * 1.65
        const th = (i * 2.399963) % (Math.PI * 2), ph = Math.acos(1 - 2 * ((i % 71) / 71))
        aPos[i * 3] = base[0] + r * Math.sin(ph) * Math.cos(th)
        aPos[i * 3 + 1] = base[1] + r * Math.cos(ph)
        aPos[i * 3 + 2] = base[2] + r * Math.sin(ph) * Math.sin(th)
        aHome.push(home)
        const c = TYPE_RGB[typeOf[home]] || TYPE_RGB.default
        const dim = 0.30 + ((i % 53) / 53) * 0.25
        aCol[i * 3] = c[0] * dim; aCol[i * 3 + 1] = c[1] * dim; aCol[i * 3 + 2] = c[2] * dim
      }
      const aGeo = new THREE.BufferGeometry()
      aGeo.setAttribute('position', new THREE.BufferAttribute(aPos, 3))
      aGeo.setAttribute('color', new THREE.BufferAttribute(aCol, 3))
      const aMat = new THREE.PointsMaterial({ size: 0.10, map: sprite, vertexColors: true, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending, opacity: 0.9 })
      const ambient = new THREE.Points(aGeo, aMat); scene.add(ambient)

      // ── Knoten-Punkte ─────────────────────────────────────────────────────────
      const nPos = new Float32Array(N * 3), nCol = new Float32Array(N * 3)
      nodeIds.forEach((id, i) => {
        const p = nodePos[id]; nPos[i * 3] = p[0]; nPos[i * 3 + 1] = p[1]; nPos[i * 3 + 2] = p[2]
        const c = TYPE_RGB[typeOf[id]] || TYPE_RGB.default
        nCol[i * 3] = c[0]; nCol[i * 3 + 1] = c[1]; nCol[i * 3 + 2] = c[2]
      })
      const nGeo = new THREE.BufferGeometry()
      nGeo.setAttribute('position', new THREE.BufferAttribute(nPos, 3))
      nGeo.setAttribute('color', new THREE.BufferAttribute(nCol, 3))
      const nMat = new THREE.PointsMaterial({ size: 0.42, map: sprite, vertexColors: true, transparent: true, depthWrite: false, blending: THREE.AdditiveBlending })
      const nodes = new THREE.Points(nGeo, nMat); scene.add(nodes)

      // ── Trajektorie entlang des echten gelaufenen Pfads ──────────────────────
      const trajGeo = new THREE.BufferGeometry()
      const trajMat = new THREE.PointsMaterial({ size: 0.13, map: sprite, color: new THREE.Color(...ACTIVE_RGB), transparent: true, depthWrite: false, blending: THREE.AdditiveBlending })
      const traj = new THREE.Points(trajGeo, trajMat); scene.add(traj)

      const glowMat = new THREE.SpriteMaterial({ map: sprite, color: new THREE.Color(...ACTIVE_RGB), transparent: true, blending: THREE.AdditiveBlending, opacity: 0 })
      const glow = new THREE.Sprite(glowMat); glow.scale.set(2.6, 2.6, 1); scene.add(glow)

      let composer = null
      if (EffectComposer && RenderPass && UnrealBloomPass) {
        composer = new EffectComposer(renderer)
        composer.addPass(new RenderPass(scene, camera))
        composer.addPass(new UnrealBloomPass(new THREE.Vector2(W, H), 0.9, 0.7, 0.0))
      }

      // ---- HTML-Label-Overlay ------------------------------------------------
      // Pro Knoten ein <div>; Position wird pro Frame aus camera.project() gesetzt.
      // Labels nur für sichtbare Knoten; hinter der Kamera (projektion z>1) ausblenden.
      const labelEls = {}
      if (labelLayer) {
        nodeIds.forEach((id) => {
          const d = document.createElement('div')
          d.textContent = humanState(id) || id
          d.style.position = 'absolute'
          d.style.left = '0'
          d.style.top = '0'
          d.style.transformOrigin = 'left center'
          d.style.whiteSpace = 'nowrap'
          d.style.pointerEvents = 'none'
          d.style.fontFamily = 'Inter, system-ui, sans-serif'
          d.style.fontWeight = '600'
          d.style.color = '#cfe0ff'
          d.style.textShadow = '0 1px 6px rgba(0,0,0,.85), 0 0 2px rgba(0,0,0,.9)'
          d.style.willChange = 'transform, opacity'
          d.style.display = 'none'
          labelLayer.appendChild(d)
          labelEls[id] = d
        })
      }
      const _projV = new THREE.Vector3()

      const state = { activeId: null, pathIds: [], revealedSet: null, t0: performance.now() }

      function buildTrajectory() {
        const pts = (state.pathIds || []).map((id) => nodePos[id]).filter(Boolean)
        if (pts.length < 2) { trajGeo.setAttribute('position', new THREE.BufferAttribute(new Float32Array(0), 3)); return }
        const curve = new THREE.CatmullRomCurve3(pts.map((p) => new THREE.Vector3(...p)), false, 'catmullrom', 0.4)
        const dots = Math.max(40, pts.length * 22)
        const arr = new Float32Array(dots * 3)
        for (let i = 0; i < dots; i++) { const v = curve.getPoint(i / (dots - 1)); arr[i * 3] = v.x; arr[i * 3 + 1] = v.y; arr[i * 3 + 2] = v.z }
        trajGeo.setAttribute('position', new THREE.BufferAttribute(arr, 3))
      }
      function applyReveal() {
        const rev = state.revealedSet
        nodeIds.forEach((id, i) => {
          const on = !rev || rev.has(id)
          const c = TYPE_RGB[typeOf[id]] || TYPE_RGB.default
          const k = on ? 1 : 0
          nCol[i * 3] = c[0] * k; nCol[i * 3 + 1] = c[1] * k; nCol[i * 3 + 2] = c[2] * k
        })
        nGeo.getAttribute('color').needsUpdate = true
        for (let i = 0; i < AMB; i++) {
          const on = !rev || rev.has(aHome[i])
          const c = TYPE_RGB[typeOf[aHome[i]]] || TYPE_RGB.default
          const dim = (0.30 + ((i % 53) / 53) * 0.25) * (on ? 1 : 0.05)
          aCol[i * 3] = c[0] * dim; aCol[i * 3 + 1] = c[1] * dim; aCol[i * 3 + 2] = c[2] * dim
        }
        aGeo.getAttribute('color').needsUpdate = true
        // Unsichtbare Knoten-Labels gleich verstecken (Sichtbarkeit final im Frame entschieden).
        nodeIds.forEach((id) => {
          const d = labelEls[id]; if (!d) return
          if (rev && !rev.has(id)) d.style.display = 'none'
        })
      }

      // Projiziert jeden sichtbaren Knoten ins Bild und positioniert das Label dort.
      function updateLabels() {
        const rev = state.revealedSet
        const w = renderer.domElement.clientWidth || el.clientWidth || W
        const h = renderer.domElement.clientHeight || el.clientHeight || H
        for (let i = 0; i < nodeIds.length; i++) {
          const id = nodeIds[i]
          const d = labelEls[id]; if (!d) continue
          const visible = !rev || rev.has(id)
          if (!visible) { if (d.style.display !== 'none') d.style.display = 'none'; continue }
          const p = nodePos[id]; if (!p) { d.style.display = 'none'; continue }
          // Lokale Knotenposition in Weltkoordinaten überführen (Szene rotiert).
          _projV.set(p[0], p[1], p[2]).applyMatrix4(nodes.matrixWorld)
          _projV.project(camera)
          // z > 1 → hinter der Kamera / ausserhalb des Frustums → ausblenden.
          if (_projV.z > 1 || _projV.x < -1.15 || _projV.x > 1.15 || _projV.y < -1.15 || _projV.y > 1.15) {
            if (d.style.display !== 'none') d.style.display = 'none'
            continue
          }
          const sx = (_projV.x * 0.5 + 0.5) * w
          const sy = (-_projV.y * 0.5 + 0.5) * h
          const isActive = id === state.activeId
          // Aktiver Knoten: grösser/heller. Andere: dezent, halbtransparent.
          const size = isActive ? 14 : 10.5
          const opacity = isActive ? 1 : 0.62
          // Tiefe → leichte Abschwächung weit entfernter Labels (z in [-1..1]).
          const depthFade = isActive ? 1 : Math.max(0.4, 1 - (_projV.z * 0.5 + 0.5) * 0.45)
          d.style.display = 'block'
          d.style.fontSize = size + 'px'
          d.style.opacity = String(opacity * depthFade)
          d.style.color = isActive ? '#8fc4ff' : '#bcd0ee'
          d.style.fontWeight = isActive ? '800' : '600'
          d.style.letterSpacing = isActive ? '.01em' : '0'
          d.style.zIndex = isActive ? '5' : '1'
          // Label rechts/oberhalb des Punkts ankern, vertikal zentriert.
          d.style.transform = `translate(${(sx + 9).toFixed(1)}px, ${(sy - size * 0.5).toFixed(1)}px)`
        }
      }

      apiRef.current = {
        set(p) {
          state.activeId = p.activeNodeId || null
          state.pathIds = Array.isArray(p.path) ? p.path.filter((id) => nodePos[id]) : []
          if (!state.pathIds.length && p.activeNodeId && nodePos[p.activeNodeId]) state.pathIds = [p.activeNodeId]
          state.revealedSet = p.revealed ? new Set(p.revealed) : (state.pathIds.length ? new Set(state.pathIds) : null)
          buildTrajectory(); applyReveal()
        },
      }

      let raf = 0
      const animate = () => {
        if (disposed) return
        const t = (performance.now() - state.t0) / 1000
        scene.rotation.y = t * 0.16                       // durchgehende langsame Rotation → klar 3D
        scene.rotation.x = 0.10 + Math.sin(t * 0.18) * 0.05
        scene.updateMatrixWorld()
        const ap = state.activeId && nodePos[state.activeId]
        if (ap) { glow.position.set(...ap); glowMat.opacity = 0.55 + 0.35 * Math.sin(t * 3.2); const s = 2.3 + 0.5 * Math.sin(t * 3.2); glow.scale.set(s, s, 1) }
        else glowMat.opacity = 0
        if (composer) composer.render(); else renderer.render(scene, camera)
        updateLabels()                                    // Labels nach dem Rendern positionieren
        raf = requestAnimationFrame(animate)
      }
      animate()

      const ro = new ResizeObserver(() => {
        const w = el.clientWidth, h = el.clientHeight; if (!w || !h) return
        camera.aspect = w / h; camera.updateProjectionMatrix(); renderer.setSize(w, h); if (composer) composer.setSize(w, h)
      })
      ro.observe(el)
      apiRef.current.set({ activeNodeId, path, revealed })

      cleanup = () => {
        cancelAnimationFrame(raf); ro.disconnect()
        try { el.removeChild(renderer.domElement) } catch (_) {}
        if (labelLayer) { try { labelLayer.innerHTML = '' } catch (_) {} }
        aGeo.dispose(); nGeo.dispose(); trajGeo.dispose(); sprite.dispose(); renderer.dispose()
        apiRef.current = null
      }
    })()

    return () => { disposed = true; cleanup() }
  }, [graphData]) // Re-init wenn sich der echte Graph ändert (Knoten/Kanten).

  useEffect(() => {
    if (apiRef.current) apiRef.current.set({ activeNodeId, path, revealed })
  }, [activeNodeId, traversedEdge, path, revealed])

  return (
    <div style={{ position: 'relative', height: '100%', width: '100%' }}>
      <div ref={mountRef} style={{ position: 'absolute', inset: 0 }} />
      {/* HTML-Label-Ebene über dem Canvas: Klartext-Knoten im 3D-Raum. */}
      <div ref={labelLayerRef} style={{ position: 'absolute', inset: 0, overflow: 'hidden', pointerEvents: 'none' }} />
      {(move || activeNodeId) && (
        <div style={{ position: 'absolute', left: 16, bottom: 14, color: '#cfe0ff', pointerEvents: 'none', textShadow: '0 1px 8px rgba(0,0,0,.6)' }}>
          <div style={{ fontFamily: 'JetBrains Mono, monospace', fontSize: 10, letterSpacing: '.18em', textTransform: 'uppercase', opacity: 0.6 }}>Gerade im Gespräch</div>
          <div style={{ fontSize: 16, fontWeight: 700, marginTop: 2 }}>{humanState(activeNodeId) || '—'}</div>
          {move && <div style={{ fontFamily: 'JetBrains Mono, monospace', fontSize: 11, opacity: 0.7, marginTop: 2 }}>↳ {humanMove(move)}</div>}
        </div>
      )}
    </div>
  )
}
