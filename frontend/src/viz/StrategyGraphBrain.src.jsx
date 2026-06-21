import React, { useEffect, useRef } from 'react'
import * as THREE from 'three'
import { OrbitControls } from 'three/addons/controls/OrbitControls.js'
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js'
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js'
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js'
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js'
import PropagationEngine from './PropagationEngine.js'

// ─────────────────────────────────────────────────────────────────────────
// StrategyGraphViz.jsx — three.js-Renderer fuer den Strategie-Graphen.
//
// Props:
//   graphData     { nodes:[{id,label,type,lifecycle}], edges:[{id,source,target,
//                   move_type,weight,alpha,beta}] }
//   activeNodeId  string|null  — aktiver Strategie-Schritt (leuchtet auf, Fokus)
//   traversedEdge {source,target}|null — gerade gewaehlte Kante (Puls + Highlight)
//   onNodeClick   (nodeId) => void  — Klick auf einen Knoten
//
// Renderfundament portiert aus internem Design-System/src/cc3/brainviz-graph.jsx
// (Mount-Lifecycle, ResizeObserver, sauberes dispose) + sadiq/brainviz/src/main.js
// (Shader aPulse/aFocus, UnrealBloom, Spark-Sprites). Statt 15k-Gehirn-Layout
// ein klares hierarchisches 2D-Layout im 3D-Raum (kein Force noetig bei ~12-20
// Knoten) — der Graph liest als Ablauf-Diagramm, der Puls als Entscheidungspfad.
// ─────────────────────────────────────────────────────────────────────────

// Typ-zu-Farbe (CC-tauglich, kraeftige Akzente fuer dunklen Hintergrund).
const TYPE_COLOR = {
  intent: '#7fd8ff',   // hellblau
  action: '#5cffb0',   // gruen
  gate: '#ffd166',     // amber (Verzweigung/Pruefung)
  terminal: '#ff8fab', // rosa (Endzustand)
}
const FALLBACK_COLOR = '#9d8bff'

export const NODE_TYPE_LEGEND = [
  { type: 'intent', label: 'Absicht', color: TYPE_COLOR.intent },
  { type: 'action', label: 'Aktion', color: TYPE_COLOR.action },
  { type: 'gate', label: 'Gate / Prüfung', color: TYPE_COLOR.gate },
  { type: 'terminal', label: 'Endzustand', color: TYPE_COLOR.terminal },
]

const MAX_SPARKS = 600

// ── Hierarchisches Layout ─────────────────────────────────────────────────
// Tiefe je Knoten = laengster Pfad von einer Wurzel (Knoten ohne eingehende
// Kante). Knoten gleicher Tiefe werden horizontal gespreizt. Terminals werden
// nach unten/aussen gezogen, damit Erfolg/Eskalation/Abbruch lesbar trennen.
function computeLayout(nodes, edges) {
  const N = nodes.length
  const idIndex = new Map()
  nodes.forEach((n, i) => idIndex.set(n.id, i))

  const outgoing = Array.from({ length: N }, () => [])
  const indeg = new Array(N).fill(0)
  const adjForDepth = Array.from({ length: N }, () => [])

  edges.forEach((e, ei) => {
    const a = idIndex.get(e.source)
    const b = idIndex.get(e.target)
    if (a === undefined || b === undefined) return
    outgoing[a].push({ to: b, edgeIdx: ei })
    adjForDepth[a].push(b)
    indeg[b] += 1
  })

  // Tiefe per BFS von allen Wurzeln (indeg 0). Zyklen-robust: besuchte Knoten
  // bekommen die maximale erreichte Tiefe, kein Endlos-Loop.
  const depth = new Array(N).fill(0)
  const roots = []
  for (let i = 0; i < N; i++) if (indeg[i] === 0) roots.push(i)
  if (!roots.length && N) roots.push(0) // reiner Zyklus: irgendwo starten

  const visitedDepth = new Array(N).fill(-1)
  const queue = roots.map((r) => [r, 0])
  let guard = 0
  while (queue.length && guard < N * N + 10) {
    guard++
    const [node, d] = queue.shift()
    if (d <= visitedDepth[node]) continue
    visitedDepth[node] = d
    depth[node] = d
    for (const nb of adjForDepth[node]) {
      if (d + 1 > visitedDepth[nb]) queue.push([nb, d + 1])
    }
  }

  // Terminals (kein Ausgang) an das untere Ende setzen, falls sie sonst flach lägen.
  const maxDepth = Math.max(1, ...depth)
  for (let i = 0; i < N; i++) {
    if (outgoing[i].length === 0 && nodes[i].type === 'terminal') {
      depth[i] = Math.max(depth[i], maxDepth)
    }
  }

  // Knoten je Tiefe gruppieren + horizontal verteilen.
  const byDepth = new Map()
  for (let i = 0; i < N; i++) {
    const d = depth[i]
    if (!byDepth.has(d)) byDepth.set(d, [])
    byDepth.get(d).push(i)
  }

  const positions = new Float32Array(N * 3)
  const ROW_GAP = 6.0
  const COL_GAP = 7.0
  const sortedDepths = [...byDepth.keys()].sort((a, b) => a - b)
  const depthCount = sortedDepths.length

  sortedDepths.forEach((d, rowIdx) => {
    const row = byDepth.get(d)
    const m = row.length
    const y = (depthCount - 1) / 2 * ROW_GAP - rowIdx * ROW_GAP
    row.forEach((nodeIdx, colIdx) => {
      const x = (colIdx - (m - 1) / 2) * COL_GAP
      // leichte z-Staffelung je Reihe gibt Tiefe ohne das Diagramm zu verbiegen.
      const z = (rowIdx % 2 === 0 ? 1 : -1) * 1.2
      positions[nodeIdx * 3] = x
      positions[nodeIdx * 3 + 1] = y
      positions[nodeIdx * 3 + 2] = z
    })
  })

  return { idIndex, outgoing, positions, depth }
}

export default function StrategyGraphViz({ graphData, activeNodeId, traversedEdge, onNodeClick }) {
  const mountRef = useRef(null)
  const apiRef = useRef(null) // { activate, traverse, idIndex, dispose }
  const onNodeClickRef = useRef(onNodeClick)
  onNodeClickRef.current = onNodeClick

  const nodes = (graphData && Array.isArray(graphData.nodes)) ? graphData.nodes : null
  const edges = (graphData && Array.isArray(graphData.edges)) ? graphData.edges : []
  const nodeKey = nodes ? nodes.map((n) => n.id).join('|') : ''

  // ── Szene aufbauen (bei Mount / wenn sich die Knotenmenge aendert) ──
  useEffect(() => {
    const host = mountRef.current
    if (!host || !nodes || !nodes.length) return undefined

    let alive = true
    const disposables = []
    const N = nodes.length

    const layout = computeLayout(nodes, edges)
    const engine = new PropagationEngine(layout, N)

    const width = host.clientWidth || 640
    const height = host.clientHeight || 480

    const renderer = new THREE.WebGLRenderer({ antialias: true, powerPreference: 'high-performance' })
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2))
    renderer.setSize(width, height)
    renderer.setClearColor(0x05060d, 1)
    renderer.toneMapping = THREE.ACESFilmicToneMapping
    renderer.toneMappingExposure = 0.92
    renderer.domElement.style.display = 'block'
    host.appendChild(renderer.domElement)

    const scene = new THREE.Scene()
    scene.fog = new THREE.FogExp2(0x05060d, 0.012)
    const camera = new THREE.PerspectiveCamera(46, width / height, 0.1, 400)

    // Kamera so setzen, dass der ganze Graph ins Bild passt.
    let maxR = 8
    for (let i = 0; i < N; i++) {
      const r = Math.hypot(layout.positions[i * 3], layout.positions[i * 3 + 1])
      if (r > maxR) maxR = r
    }
    const camZ = maxR * 1.9 + 14
    camera.position.set(0, 0, camZ)

    const controls = new OrbitControls(camera, renderer.domElement)
    controls.enableDamping = true
    controls.dampingFactor = 0.08
    controls.minDistance = 10
    controls.maxDistance = camZ * 2.2
    controls.target.set(0, 0, 0)

    // ── Knoten-Geometrie (Points + Shader) ──
    const pointsGeo = new THREE.BufferGeometry()
    pointsGeo.setAttribute('position', new THREE.BufferAttribute(layout.positions, 3))
    const aColor = new Float32Array(N * 3)
    const aSize = new Float32Array(N)
    const aFocus = new Float32Array(N)
    const aSeed = new Float32Array(N)
    const col = new THREE.Color()
    for (let i = 0; i < N; i++) {
      col.set(TYPE_COLOR[nodes[i].type] || FALLBACK_COLOR)
      aColor[i * 3] = col.r
      aColor[i * 3 + 1] = col.g
      aColor[i * 3 + 2] = col.b
      const deg = layout.outgoing[i].length
      aSize[i] = 16 + Math.min(deg, 4) * 3
      aSeed[i] = Math.random() * 6.2831853
    }
    pointsGeo.setAttribute('aColor', new THREE.BufferAttribute(aColor, 3))
    pointsGeo.setAttribute('aSize', new THREE.BufferAttribute(aSize, 1))
    pointsGeo.setAttribute('aPulse', new THREE.BufferAttribute(engine.aPulse, 1))
    pointsGeo.setAttribute('aFocus', new THREE.BufferAttribute(aFocus, 1))
    pointsGeo.setAttribute('aSeed', new THREE.BufferAttribute(aSeed, 1))
    disposables.push(pointsGeo)

    const pointsMat = new THREE.ShaderMaterial({
      uniforms: {
        uTime: { value: 0 },
        uPixelRatio: { value: renderer.getPixelRatio() },
      },
      transparent: true,
      depthWrite: false,
      blending: THREE.AdditiveBlending,
      vertexShader: /* glsl */ `
        attribute vec3 aColor;
        attribute float aSize;
        attribute float aPulse;
        attribute float aFocus;
        attribute float aSeed;
        uniform float uTime;
        uniform float uPixelRatio;
        varying vec3 vColor;
        varying float vGlow;
        void main() {
          vec3 c = aColor;
          float size = aSize;
          // ruhiges Eigenleuchten (per-Knoten-Phase bricht Gleichtakt).
          float tw = 0.88 + 0.12 * sin(uTime * 1.4 + aSeed);
          size *= tw;
          // Propagations-Puls: kurzes blau-weisses Aufleuchten + Schwellung.
          c += vec3(0.55, 0.75, 1.0) * aPulse;
          size *= (1.0 + aPulse * 0.5);
          // Fokus (aktiver Schritt): warm-orange steady glow + Atem.
          float focusBreath = aFocus * (0.75 + 0.25 * sin(uTime * 2.2));
          c += vec3(1.0, 0.78, 0.34) * focusBreath;
          size *= (1.0 + aFocus * 0.9);
          vColor = c;
          vGlow = aPulse + aFocus * 0.9;
          vec4 mv = modelViewMatrix * vec4(position, 1.0);
          gl_PointSize = size * uPixelRatio * (300.0 / -mv.z);
          gl_Position = projectionMatrix * mv;
        }
      `,
      fragmentShader: /* glsl */ `
        precision highp float;
        varying vec3 vColor;
        varying float vGlow;
        void main() {
          vec2 uv = gl_PointCoord - 0.5;
          float r = length(uv);
          if (r > 0.5) discard;
          float core = smoothstep(0.5, 0.0, r);
          float halo = pow(core, 2.2);
          float a = halo * (0.85 + 0.15 * vGlow);
          vec3 c = vColor * (0.5 + 0.5 * halo + 0.6 * vGlow);
          gl_FragColor = vec4(c, a);
        }
      `,
    })
    disposables.push(pointsMat)
    const points = new THREE.Points(pointsGeo, pointsMat)
    points.frustumCulled = false
    scene.add(points)

    // ── Kanten-Geometrie (LineSegments, Opacity = weight) ──
    // Eine vertexColors-Linie pro Kante; Grund-Alpha aus weight, plus ein
    // transienter Highlight-Anteil (aEdgePulse) wenn gerade ein Puls darueber
    // lief oder es die traversierte Kante ist.
    const validEdges = []
    edges.forEach((e, ei) => {
      const a = layout.idIndex.get(e.source)
      const b = layout.idIndex.get(e.target)
      if (a === undefined || b === undefined) return
      validEdges.push({ ei, a, b, weight: typeof e.weight === 'number' ? e.weight : 0.5 })
    })
    const edgePulse = new Float32Array(edges.length) // index by original edge idx
    let edgeLines = null
    let edgeColors = null
    let edgeBaseRGB = null
    if (validEdges.length) {
      const positions = new Float32Array(validEdges.length * 2 * 3)
      edgeColors = new Float32Array(validEdges.length * 2 * 3)
      edgeBaseRGB = new Float32Array(validEdges.length * 3)
      const pos = layout.positions
      validEdges.forEach((ve, k) => {
        const { a, b, weight } = ve
        for (let j = 0; j < 3; j++) {
          positions[k * 6 + j] = pos[a * 3 + j]
          positions[k * 6 + 3 + j] = pos[b * 3 + j]
        }
        // Basisfarbe der Kante: kuehles Blau, Helligkeit ~ weight (Erfolgsquote).
        const base = 0.12 + weight * 0.5
        edgeBaseRGB[k * 3] = 0.45 * base
        edgeBaseRGB[k * 3 + 1] = 0.62 * base
        edgeBaseRGB[k * 3 + 2] = 0.95 * base
        for (let v = 0; v < 2; v++) {
          edgeColors[k * 6 + v * 3] = edgeBaseRGB[k * 3]
          edgeColors[k * 6 + v * 3 + 1] = edgeBaseRGB[k * 3 + 1]
          edgeColors[k * 6 + v * 3 + 2] = edgeBaseRGB[k * 3 + 2]
        }
      })
      const geo = new THREE.BufferGeometry()
      geo.setAttribute('position', new THREE.BufferAttribute(positions, 3))
      geo.setAttribute('color', new THREE.BufferAttribute(edgeColors, 3))
      const mat = new THREE.LineBasicMaterial({
        vertexColors: true, transparent: true, opacity: 0.9,
        blending: THREE.AdditiveBlending, depthWrite: false,
      })
      disposables.push(geo, mat)
      edgeLines = new THREE.LineSegments(geo, mat)
      edgeLines.frustumCulled = false
      scene.add(edgeLines)
    }

    // ── Spark-Wolke (wandernde Funken auf den Kanten) ──
    const sparkGeo = new THREE.BufferGeometry()
    const sparkPos = new Float32Array(MAX_SPARKS * 3)
    const sparkCol = new Float32Array(MAX_SPARKS * 3)
    sparkGeo.setAttribute('position', new THREE.BufferAttribute(sparkPos, 3))
    sparkGeo.setAttribute('color', new THREE.BufferAttribute(sparkCol, 3))
    sparkGeo.setDrawRange(0, 0)
    const sparkMat = new THREE.PointsMaterial({
      size: 0.55, sizeAttenuation: true, vertexColors: true,
      transparent: true, opacity: 0.95, blending: THREE.AdditiveBlending, depthWrite: false,
    })
    disposables.push(sparkGeo, sparkMat)
    const sparkPoints = new THREE.Points(sparkGeo, sparkMat)
    sparkPoints.frustumCulled = false
    scene.add(sparkPoints)

    // ── Postprocessing: UnrealBloom fuer den echten Halo ──
    const composer = new EffectComposer(renderer)
    composer.addPass(new RenderPass(scene, camera))
    const bloomPass = new UnrealBloomPass(new THREE.Vector2(width, height), 0.7, 0.65, 0.55)
    composer.addPass(bloomPass)
    composer.addPass(new OutputPass())

    // ── Klick-Picking (Raycaster auf Punkte) ──
    const raycaster = new THREE.Raycaster()
    raycaster.params.Points = { threshold: 2.2 }
    const ndc = new THREE.Vector2()
    let downXY = null
    const onPointerDown = (e) => { downXY = [e.clientX, e.clientY] }
    const onPointerUp = (e) => {
      if (!downXY) return
      const moved = Math.hypot(e.clientX - downXY[0], e.clientY - downXY[1])
      downXY = null
      if (moved > 6) return // war ein Drag, kein Klick
      const rect = renderer.domElement.getBoundingClientRect()
      ndc.x = ((e.clientX - rect.left) / rect.width) * 2 - 1
      ndc.y = -((e.clientY - rect.top) / rect.height) * 2 + 1
      raycaster.setFromCamera(ndc, camera)
      const hits = raycaster.intersectObject(points, false)
      if (hits.length && hits[0].index != null) {
        const id = nodes[hits[0].index]?.id
        if (id && onNodeClickRef.current) onNodeClickRef.current(id)
      }
    }
    renderer.domElement.addEventListener('pointerdown', onPointerDown)
    renderer.domElement.addEventListener('pointerup', onPointerUp)

    // ── Resize an Container koppeln ──
    const onResize = () => {
      if (!mountRef.current) return
      const w = mountRef.current.clientWidth || width
      const h = mountRef.current.clientHeight || height
      renderer.setSize(w, h)
      composer.setSize(w, h)
      camera.aspect = w / h
      camera.updateProjectionMatrix()
    }
    let ro = null
    if (typeof ResizeObserver !== 'undefined') {
      ro = new ResizeObserver(onResize)
      ro.observe(host)
    } else {
      window.addEventListener('resize', onResize)
    }

    // ── Render-Loop ──
    let raf = 0
    const t0 = (typeof performance !== 'undefined' ? performance.now() : Date.now())
    let tPrev = t0
    const pulseAttr = pointsGeo.getAttribute('aPulse')
    const focusAttr = pointsGeo.getAttribute('aFocus')

    const renderLoop = () => {
      if (!alive) return
      raf = requestAnimationFrame(renderLoop)
      const tNow = (typeof performance !== 'undefined' ? performance.now() : Date.now())
      const dt = Math.min(0.05, (tNow - tPrev) / 1000)
      const now = (tNow - t0) / 1000
      tPrev = tNow
      pointsMat.uniforms.uTime.value = now

      // Engine fortschreiben.
      const { lit } = engine.update(dt)
      pulseAttr.needsUpdate = true

      // Fokus-Attribut aus Engine spiegeln.
      for (let i = 0; i < N; i++) focusAttr.array[i] = (i === engine.focusIndex) ? 1 : 0
      focusAttr.needsUpdate = true

      // Kanten-Highlight: beleuchtete Kanten aufflammen, dann abklingen.
      if (edgeLines && edgeColors && edgeBaseRGB) {
        let dirty = false
        for (const ei of lit) { if (edgePulse[ei] !== undefined) { edgePulse[ei] = 1.0; dirty = true } }
        validEdges.forEach((ve, k) => {
          const ep = edgePulse[ve.ei] || 0
          if (ep > 0) {
            edgePulse[ve.ei] = Math.max(0, ep - dt * 1.6)
            dirty = true
          }
          const boost = ep
          for (let v = 0; v < 2; v++) {
            edgeColors[k * 6 + v * 3] = edgeBaseRGB[k * 3] + 0.7 * boost
            edgeColors[k * 6 + v * 3 + 1] = edgeBaseRGB[k * 3 + 1] + 0.85 * boost
            edgeColors[k * 6 + v * 3 + 2] = edgeBaseRGB[k * 3 + 2] + 1.0 * boost
          }
        })
        if (dirty) edgeLines.geometry.getAttribute('color').needsUpdate = true
      }

      // Spark-Sprites positionieren.
      const cnt = engine.fillSparks(sparkPos, sparkCol, MAX_SPARKS)
      sparkGeo.setDrawRange(0, cnt)
      sparkGeo.getAttribute('position').needsUpdate = true
      sparkGeo.getAttribute('color').needsUpdate = true

      bloomPass.strength = 0.6 + (engine.hasActivity() ? 0.35 : 0)

      controls.update()
      composer.render()
    }
    renderLoop()

    // ── Oeffentliche API fuer Prop-Updates ──
    apiRef.current = {
      idIndex: layout.idIndex,
      activate(nodeId) {
        if (nodeId == null) { engine.clearFocus(); return }
        const idx = layout.idIndex.get(nodeId)
        if (idx === undefined) return
        engine.activateNode(idx)
        engine.emitPulseFrom(idx, 0.7)
      },
      traverse(edge) {
        if (!edge) return
        const a = layout.idIndex.get(edge.source)
        const b = layout.idIndex.get(edge.target)
        if (a === undefined || b === undefined) return
        engine.activateNode(a)
        engine.emitPulseFrom(a, 1.1, b)
      },
    }

    return () => {
      alive = false
      apiRef.current = null
      if (raf) cancelAnimationFrame(raf)
      if (ro) ro.disconnect()
      else window.removeEventListener('resize', onResize)
      renderer.domElement.removeEventListener('pointerdown', onPointerDown)
      renderer.domElement.removeEventListener('pointerup', onPointerUp)
      controls.dispose()
      for (const d of disposables) {
        if (d && typeof d.dispose === 'function') d.dispose()
      }
      try { composer.dispose && composer.dispose() } catch { /* best effort */ }
      try { bloomPass.dispose && bloomPass.dispose() } catch { /* best effort */ }
      renderer.dispose()
      try { renderer.forceContextLoss && renderer.forceContextLoss() } catch { /* best effort */ }
      if (renderer.domElement && renderer.domElement.parentNode === host) {
        host.removeChild(renderer.domElement)
      }
    }
    // Szene neu bauen nur wenn sich die Knotenmenge aendert (Layout-relevant).
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [nodeKey])

  // ── activeNodeId -> Knoten aufleuchten + Fokus ──
  useEffect(() => {
    if (apiRef.current) apiRef.current.activate(activeNodeId)
  }, [activeNodeId])

  // ── traversedEdge -> Puls entlang der gewaehlten Kante ──
  useEffect(() => {
    if (apiRef.current && traversedEdge) apiRef.current.traverse(traversedEdge)
  }, [traversedEdge])

  if (!nodes || !nodes.length) {
    return (
      <div className="vv-viz-host" style={HOST_STYLE}>
        <div style={EMPTY_STYLE}>Kein Graph geladen.</div>
      </div>
    )
  }

  return <div ref={mountRef} className="vv-viz-host" style={HOST_STYLE} />
}

const HOST_STYLE = {
  position: 'relative',
  width: '100%',
  height: '100%',
  minHeight: 360,
  borderRadius: 12,
  overflow: 'hidden',
  background: 'radial-gradient(120% 120% at 50% 0%, #0a0d1a 0%, #05060d 70%)',
  border: '1px solid rgba(120,150,210,0.16)',
}
const EMPTY_STYLE = {
  position: 'absolute', inset: 0, display: 'grid', placeItems: 'center',
  color: 'rgba(200,220,255,0.5)', fontSize: 14,
}
