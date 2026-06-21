import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import StrategyGraphViz from '../viz/StrategyGraphViz.jsx'
import {
  humanState, humanMove, humanOutcome, humanEinwand, outcomeTone, callTitle,
} from '../lib/labels.js'

// ════════════════════════════════════════════════════════════════════════
// Tab „Lernen & Strategie" — verschmolzen, 4-Punkt-Subnav (Frame UI2).
//
// Eine Seite, vier Unterseiten (lokaler step-State, gespiegelt in
// ?tab=lernstrat&step=basis|muster|graph|best). Jede Unterseite ist EIN
// Bildschirm (overflow:hidden, kein Scrollen außer bewusst im Overlay).
//
// ECHTER DEMO-LERN-FLUSS (Start = leer, baut sich nach „Generieren" auf):
//   (1) basis  BASISDATENSATZ — die ROHEN Gesprächstranskripte (aus
//              /api/transcripts/raw) als kleine Kacheln/Liste, Klick → Overlay
//              mit dem Volltext. Plus „Generieren" → POST /api/patterns/mine
//              (echtes Mimo-Mining, deutliche WARTESCHLEIFE) und „Zurücksetzen"
//              → POST /api/patterns/reset (leert Muster/Graph für die Demo).
//   (2) muster ERKANNTE MUSTER — Tabelle der durch Mimo generierten Muster;
//              am Anfang LEER, füllt sich nach dem Mining.
//   (3) graph  GESAMTGRAPH — der aus den Mustern induzierte Graph; am Anfang
//              LEER/Leer-Zustand, baut sich erst nach „Generieren" auf.
//   (4) best   BEST PRACTICE & ENTWICKLUNG — Erfolgsquoten / Knackpunkte /
//              Wachstum / Staging (darf leer sein bis Daten da sind).
//
// KLARTEXT überall (humanState/humanMove/humanOutcome/humanEinwand). Robust:
// Loading / Empty / Error sauber, kein Crash. Reine Klassen aus clarity.css
// (kein CSS-Edit — clarity.css gehört dem Overlay-Agenten).
// ════════════════════════════════════════════════════════════════════════

const KIND_LABEL = {
  einwand: 'Einwand-Muster',
  situation: 'Situations-Muster',
  move: 'Zug-Muster',
}
const KIND_TONE = { einwand: 'info', situation: 'warn', move: 'good' }

const STEPS = [
  { id: 'basis', label: 'Basisdatensatz' },
  { id: 'muster', label: 'Erkannte Muster' },
  { id: 'graph', label: 'Gesamtgraph' },
  { id: 'best', label: 'Best Practice & Entwicklung' },
]
const STEP_IDS = STEPS.map((s) => s.id)

async function getJson(url, opts) {
  const res = await fetch(url, opts)
  if (!res.ok) {
    let detail = `HTTP ${res.status}`
    try {
      const j = await res.json()
      if (j && j.detail) detail = j.detail
    } catch { /* ignore */ }
    throw new Error(detail)
  }
  return res.json()
}

// Titel eines Clusters in Klartext (rohe IDs nie zeigen).
function clusterTitle(cl) {
  if (cl.kind === 'einwand') return `Einwand: ${humanEinwand(cl.dominant_einwand)}`
  if (cl.kind === 'move') return `Zug: ${humanMove(cl.dominant_move)}`
  return cl.label || 'Muster'
}

// Szenario-/Transkript-Titel in Klartext (rohe Snake-Case-IDs nie zeigen).
function prettyScenario(s) {
  if (!s) return 'Gespräch'
  return String(s)
    .replace(/_/g, ' ')
    .replace(/\b\w/g, (c) => c.toUpperCase())
}
function transcriptTitle(t) {
  return prettyScenario(t.scenario) || callTitle(t.transcript_id)
}

// Outcome-Verteilung als [{ id, label, tone, n }].
function distEntries(dist) {
  return Object.entries(dist || {}).map(([id, n]) => ({
    id, label: humanOutcome(id), tone: outcomeTone(id), n,
  }))
}

// ─────────────────────────────────────────────────────────────────────────
// Detail-Overlay einer Demo-Muster-Kachel (.scrim/.modal) — mehr Infos.
// ─────────────────────────────────────────────────────────────────────────
function PatternModal({ cluster, onClose }) {
  if (!cluster) return null
  const dist = distEntries(cluster.outcome_dist)
  const examples = cluster.examples || []
  return (
    <div className="scrim on" onClick={onClose}>
      <div className="modal" style={{ maxWidth: 540 }} onClick={(e) => e.stopPropagation()}>
        <div className="modal-h">
          <div>
            <div className="eyebrow">
              {KIND_LABEL[cluster.kind] || 'Muster'} · {cluster.count}× Gespräche
            </div>
            <div className="modal-t">{clusterTitle(cluster)}</div>
          </div>
          <button className="modal-x" onClick={onClose} aria-label="Schließen">✕</button>
        </div>
        <div className="modal-b">
          <div className="msec">
            <span className="eyebrow">Wie diese Gespräche ausgingen</span>
            {dist.length === 0 ? (
              <div style={{ fontSize: 12, color: 'var(--ink3)' }}>keine Ergebnis-Daten</div>
            ) : (
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                {dist.map(({ id, label, tone, n }) => (
                  <span key={id} className={`chip ${tone} sm`}>{label}: {n}</span>
                ))}
              </div>
            )}
            <span className="eyebrow" style={{ marginTop: 8, display: 'block' }}>Beispiele</span>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              {examples.length === 0 ? (
                <div style={{ fontSize: 12, color: 'var(--ink3)' }}>keine Beispiele</div>
              ) : examples.map((ex, i) => (
                <div className="ex" key={i}>
                  <div className="eq">„{ex.snippet}“</div>
                  {ex.was_wirkte && (
                    <div style={{ color: 'var(--ink2)', marginTop: 4 }}>— wirkte: {ex.was_wirkte}</div>
                  )}
                </div>
              ))}
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}

// ─────────────────────────────────────────────────────────────────────────
// Volltext-Overlay eines rohen Transkripts (.scrim/.modal) — alle Turns.
// ─────────────────────────────────────────────────────────────────────────
function TranscriptModal({ transcript, onClose }) {
  if (!transcript) return null
  const turns = transcript.turns || []
  return (
    <div className="scrim on" onClick={onClose}>
      <div className="modal" style={{ maxWidth: 620 }} onClick={(e) => e.stopPropagation()}>
        <div className="modal-h">
          <div>
            <div className="eyebrow">Rohes Transkript · {turns.length} Beiträge</div>
            <div className="modal-t">{transcriptTitle(transcript)}</div>
          </div>
          <button className="modal-x" onClick={onClose} aria-label="Schließen">✕</button>
        </div>
        <div className="modal-b">
          <div className="msec" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
            {turns.length === 0 ? (
              <div style={{ fontSize: 12, color: 'var(--ink3)' }}>Kein Gesprächsinhalt.</div>
            ) : turns.map((tn, i) => {
              const agent = tn.role === 'agent'
              return (
                <div className="ex" key={i} style={{
                  borderLeft: `3px solid ${agent ? 'var(--accent)' : 'var(--line2)'}`,
                  paddingLeft: 9,
                }}>
                  <div className="eyebrow" style={{ marginBottom: 2 }}>
                    {agent ? 'KI-Agent' : 'Gegenseite'}
                  </div>
                  <div style={{ fontSize: 13, lineHeight: 1.4, color: 'var(--ink)' }}>{tn.text}</div>
                </div>
              )
            })}
          </div>
        </div>
      </div>
    </div>
  )
}

// ─────────────────────────────────────────────────────────────────────────
// (1) BASISDATENSATZ — die ROHEN Gesprächstranskripte als Basis.
//   • kleine Kacheln/Liste der echten Transkripte (Klick → Volltext-Overlay)
//   • „Generieren" → POST /api/patterns/mine (echtes Mimo-Mining, dann
//     /api/train-base) mit deutlicher WARTESCHLEIFE — kann dauern.
//   • „Zurücksetzen" → POST /api/patterns/reset (leert Muster + Graph für die
//     Demo; die rohen Transkripte bleiben).
// ─────────────────────────────────────────────────────────────────────────
function BasisStep({ rawTranscripts, rawLoading, rawError, mined, onReloadRaw, onReload, onGraphRebuilt }) {
  const [busy, setBusy] = useState(null) // null | 'mine' | 'train' | 'reset' | 'done'
  const [result, setResult] = useState(null)
  const [genErr, setGenErr] = useState(null)
  const [open, setOpen] = useState(null)

  const transcripts = rawTranscripts || []

  // „Generieren": echtes Mimo-Mining → Basistraining → Graph neu aufbauen.
  const generieren = useCallback(async () => {
    setGenErr(null)
    setResult(null)
    try {
      setBusy('mine')
      const mine = await getJson('/api/patterns/mine', { method: 'POST' })
      setBusy('train')
      const res = await getJson('/api/train-base', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      })
      if (!res || res.ok === false) {
        throw new Error((res && res.error) || 'Basistraining fehlgeschlagen')
      }
      setResult({
        clusters: mine?.clusters ?? mine?.cluster_count ?? 0,
        edges_reset: res.edges_reset ?? 0,
      })
      await onReload()        // Muster/Counts frisch (füllt Tabelle)
      onGraphRebuilt?.()      // Gesamtgraph-Tab neu laden lassen
      setBusy('done')
    } catch (e) {
      setGenErr(e.message || String(e))
      setBusy(null)
    }
  }, [onReload, onGraphRebuilt])

  // „Zurücksetzen/Leeren": Muster + Graph-Befüllung leeren (Demo-Reset).
  const zuruecksetzen = useCallback(async () => {
    setGenErr(null)
    setResult(null)
    try {
      setBusy('reset')
      const res = await getJson('/api/patterns/reset', { method: 'POST' })
      if (res && res.ok === false) throw new Error(res.error || 'Zurücksetzen fehlgeschlagen')
      await onReload()
      onGraphRebuilt?.()
      setBusy(null)
    } catch (e) {
      setGenErr(e.message || String(e))
      setBusy(null)
    }
  }, [onReload, onGraphRebuilt])

  const running = busy === 'mine' || busy === 'train'
  const resetting = busy === 'reset'
  const queueLabel = busy === 'mine'
    ? 'Muster werden mit Mimo 2.5 geschürft … das kann dauern.'
    : busy === 'train'
      ? 'Basismodell wird trainiert · Graph baut sich auf …'
      : null

  return (
    <div className="stage" style={{ padding: 0, overflow: 'hidden' }}>
      <div className="pagehead" style={{ marginBottom: 14 }}>
        <div>
          <div className="eyebrow">Basisdatensatz · rohe Gesprächstranskripte</div>
          <h2 style={{ fontSize: 22 }}>Aus echten Gesprächen lernen</h2>
          <div className="sub">
            Das sind die rohen Demo-Transkripte. „Generieren" schürft daraus mit Mimo
            die Muster und baut den Strategie-Graphen — „Zurücksetzen" leert beides wieder.
          </div>
        </div>
        <div className="hactions">
          {result && (
            <span className="chip good sm">
              {result.clusters} Muster generiert · {result.edges_reset} Verbindungen
            </span>
          )}
          {mined && !result && (
            <span className="chip sm">Muster vorhanden</span>
          )}
          <button className="btn" onClick={zuruecksetzen} disabled={running || resetting}>
            {resetting ? 'Leere …' : 'Zurücksetzen'}
          </button>
          <button className="btn primary" onClick={generieren} disabled={running || resetting}>
            {running ? 'Generiere …' : 'Generieren'}
          </button>
        </div>
      </div>

      {(rawError || genErr) && (
        <div className="panel" style={{ marginBottom: 12, flex: 'none' }}>
          <div className="panel-b">
            <span className="chip bad sm">Fehler</span>
            <span style={{ marginLeft: 8, fontSize: 13 }}>{rawError || genErr}</span>
            <button className="btn sm" style={{ marginLeft: 12 }} onClick={onReloadRaw}>Erneut</button>
          </div>
        </div>
      )}

      <div className="panel" style={{ flex: 1, minHeight: 0 }}>
        <div className="panel-h">
          <span className="ph-t">Rohe Transkripte</span>
          <span className="ph-m">
            {transcripts.length} Gespräche · Klick öffnet den Volltext
          </span>
        </div>
        <div className="panel-b" style={{ flex: 1, minHeight: 0, overflow: 'hidden', position: 'relative' }}>
          {/* Warteschleife über dem Kachel-Feld, ohne Layout-Sprung */}
          {(running || resetting) && (
            <div style={{
              position: 'absolute', inset: 0, zIndex: 5, display: 'flex',
              alignItems: 'center', justifyContent: 'center',
              background: 'color-mix(in srgb,var(--surface) 78%,transparent)',
              backdropFilter: 'blur(1px)',
            }}>
              <div style={{ textAlign: 'center' }}>
                <div className="spinner" style={{
                  width: 30, height: 30, borderRadius: '50%', margin: '0 auto 12px',
                  border: '3px solid var(--line2)', borderTopColor: 'var(--accent)',
                  animation: 'vvspin 0.8s linear infinite',
                }} />
                <div style={{ fontSize: 13, fontWeight: 600, color: 'var(--ink)' }}>
                  {resetting ? 'Wird geleert …' : queueLabel}
                </div>
                <style>{'@keyframes vvspin{to{transform:rotate(360deg)}}'}</style>
              </div>
            </div>
          )}

          {rawLoading ? (
            <div style={{ fontFamily: 'var(--mono)', fontSize: 12, color: 'var(--ink3)' }}>Lädt …</div>
          ) : transcripts.length === 0 ? (
            <div style={{ fontSize: 13, color: 'var(--ink2)' }}>
              Keine Transkripte im Basisdatensatz gefunden.
            </div>
          ) : (
            <div style={{
              display: 'grid',
              gridTemplateColumns: 'repeat(auto-fill,minmax(178px,1fr))',
              gap: 10, overflowY: 'auto', alignContent: 'start', height: '100%',
            }}>
              {transcripts.map((t) => (
                <button
                  key={t.transcript_id}
                  className="prow"
                  style={{ flexDirection: 'column', alignItems: 'flex-start', gap: 6, textAlign: 'left' }}
                  onClick={() => setOpen(t)}
                  title="Volltext ansehen"
                >
                  <span style={{ display: 'flex', alignItems: 'center', gap: 7, width: '100%' }}>
                    <span className="pr-dot info" aria-hidden="true" />
                    <span className="pr-kind">Transkript</span>
                    <span style={{ marginLeft: 'auto', fontSize: 13, fontWeight: 800, color: 'var(--ink)' }}>
                      {t.turn_count}<span style={{ fontSize: 10, color: 'var(--ink3)' }}> Beiträge</span>
                    </span>
                  </span>
                  <span className="pr-l" style={{ whiteSpace: 'normal', lineHeight: 1.25 }}>
                    {transcriptTitle(t)}
                  </span>
                </button>
              ))}
            </div>
          )}
        </div>
      </div>

      <TranscriptModal transcript={open} onClose={() => setOpen(null)} />
    </div>
  )
}

// ─────────────────────────────────────────────────────────────────────────
// (2) ERKANNTE MUSTER — ganz simple Tabelle (aus /api/patterns clusters).
// ─────────────────────────────────────────────────────────────────────────
function MusterStep({ patterns, loading, error, onReload }) {
  const clusters = patterns?.clusters || []
  return (
    <div className="stage" style={{ padding: 0, overflow: 'hidden' }}>
      <div className="pagehead" style={{ marginBottom: 14 }}>
        <div>
          <div className="eyebrow">Erkannte Muster</div>
          <h2 style={{ fontSize: 22 }}>Was die KI in den Gesprächen gefunden hat</h2>
        </div>
        <div className="hactions">
          <span className="chip sm">{clusters.length} Muster</span>
        </div>
      </div>

      {error && (
        <div className="panel" style={{ marginBottom: 12, flex: 'none' }}>
          <div className="panel-b">
            <span className="chip bad sm">Fehler</span>
            <span style={{ marginLeft: 8, fontSize: 13 }}>{error}</span>
            <button className="btn sm" style={{ marginLeft: 12 }} onClick={onReload}>Erneut</button>
          </div>
        </div>
      )}

      <div className="panel" style={{ flex: 1, minHeight: 0 }}>
        <div className="panel-h">
          <span className="ph-t">Muster-Tabelle</span>
          <span className="ph-m">Art · Muster · Häufigkeit</span>
        </div>
        <div style={{ flex: 1, minHeight: 0, overflowY: 'auto' }}>
          <table className="tbl">
            <thead>
              <tr>
                <th>Art</th>
                <th>Muster</th>
                <th style={{ textAlign: 'right' }}>Häufigkeit</th>
              </tr>
            </thead>
            <tbody>
              {loading ? (
                <tr><td colSpan={3} style={{ color: 'var(--ink2)', textAlign: 'center', padding: 18 }}>lädt…</td></tr>
              ) : clusters.length === 0 ? (
                <tr><td colSpan={3} style={{ color: 'var(--ink2)', textAlign: 'center', padding: 18 }}>
                  Noch keine Muster — im Basisdatensatz „Generieren" ausführen.
                </td></tr>
              ) : clusters.map((cl) => (
                <tr key={cl.cluster_id}>
                  <td style={{ color: 'var(--ink2)' }}>{KIND_LABEL[cl.kind] || 'Muster'}</td>
                  <td style={{ color: 'var(--ink)', fontWeight: 600 }}>{clusterTitle(cl)}</td>
                  <td style={{ textAlign: 'right', fontWeight: 800, fontVariantNumeric: 'tabular-nums' }}>
                    {cl.count}<small style={{ color: 'var(--ink3)', fontWeight: 600 }}>×</small>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  )
}

// Induzierter Graph kommt OHNE Koordinaten (build_induced_graph liefert nur die
// Topologie). StrategyGraphSVG braucht aber x/y pro Knoten, sonst Leerzustand.
//
// Layout: links→rechts geschichtet, aber die Muster-Knoten werden auf MEHRERE
// Spalten gespreizt (statt einer langen vertikalen Säule) und vertikal zentriert
// — so füllt der Graph die Fläche, die Kanten verklumpen nicht zum Kegel und die
// Labels bleiben lesbar. Einstieg links, Muster-Raster in der Mitte, Terminals
// rechts. Die mittleren Spalten skalieren mit der Knotenzahl (~10–14 Knoten →
// 2–3 Spalten), damit jede Spalte kurz und breit gespreizt bleibt.
function layoutInduced(graph) {
  if (!graph || !Array.isArray(graph.nodes) || !graph.nodes.length) return graph

  const entry = []
  const terminal = []
  const muster = []
  for (const n of graph.nodes) {
    if (n.type === 'entry') entry.push(n)
    else if (n.type === 'terminal') terminal.push(n)
    else muster.push(n)
  }

  // Stärkere (häufigere) Muster zuerst → landen mittig/oben, wirken zentral.
  muster.sort((a, b) => (b.support || 0) - (a.support || 0))

  const VGAP = 132          // vertikaler Abstand innerhalb einer Spalte
  const COL_W = 300         // horizontaler Abstand der Muster-Spalten
  const ENTRY_X = 120
  const MUSTER_X0 = 440     // Start-x der ersten Muster-Spalte
  const TERM_GAP = 320      // Abstand letzte Muster-Spalte → Terminals

  // Anzahl Muster-Spalten: max. ~5 Knoten pro Spalte, mind. 1.
  const nCols = Math.max(1, Math.min(3, Math.ceil(muster.length / 5)))
  const perCol = Math.ceil(muster.length / nCols) || 1

  // Spalten füllen (spaltenweise), jede Spalte vertikal zentriert.
  const cols = Array.from({ length: nCols }, () => [])
  muster.forEach((n, i) => { cols[Math.min(nCols - 1, Math.floor(i / perCol))].push(n) })

  // Gesamthöhe der höchsten Spalte → globale Mittelachse.
  const maxRows = Math.max(1, ...cols.map((c) => c.length), entry.length, terminal.length)
  const midY = 120 + ((maxRows - 1) * VGAP) / 2

  const placedMuster = []
  cols.forEach((col, ci) => {
    const x = MUSTER_X0 + ci * COL_W
    const h = (col.length - 1) * VGAP
    const y0 = midY - h / 2
    col.forEach((n, ri) => placedMuster.push({ ...n, x, y: y0 + ri * VGAP }))
  })

  const placeCentered = (arr, x) => {
    const h = (arr.length - 1) * VGAP
    const y0 = midY - h / 2
    return arr.map((n, i) => ({ ...n, x, y: y0 + i * VGAP }))
  }

  const termX = MUSTER_X0 + (nCols - 1) * COL_W + TERM_GAP
  // Render-Typ auf die Farb-Palette der SVG abbilden (sie kennt intent/action/
  // gate/terminal). Einstieg = intent (blau), Muster = action (grün),
  // Terminals bleiben terminal (lila) — so sind die drei Ebenen unterscheidbar.
  const renderType = (n) =>
    n.type === 'entry' ? 'intent' : n.type === 'terminal' ? 'terminal' : 'action'
  const nodes = [
    ...placeCentered(entry, ENTRY_X),
    ...placedMuster,
    ...placeCentered(terminal, termX),
  ].map((n) => ({ ...n, type: renderType(n) }))
  return { ...graph, nodes }
}

// ─────────────────────────────────────────────────────────────────────────
// (3) GESAMTGRAPH — der aus den Mustern INDUZIERTE Graph (/api/patterns/graph).
//     Am Anfang LEER (Empty-State); baut sich erst nach „Generieren" auf.
//     reloadKey bumpt nach Generieren/Zurücksetzen → frisch laden.
// ─────────────────────────────────────────────────────────────────────────
function GraphStep({ reloadKey }) {
  const [graph, setGraph] = useState(null)
  const [loadingGraph, setLoadingGraph] = useState(true)
  const [graphErr, setGraphErr] = useState('')

  // Induzierten Graphen laden (auch bei reloadKey-Bump nach Mining/Reset).
  useEffect(() => {
    let alive = true
    setLoadingGraph(true)
    getJson('/api/patterns/graph')
      .then((g) => {
        if (!alive) return
        if (g && Array.isArray(g.nodes) && g.nodes.length) { setGraph(layoutInduced(g)); setGraphErr('') }
        else { setGraph(null); setGraphErr('') }
      })
      .catch((e) => { if (alive) { setGraph(null); setGraphErr(e?.message || 'Graph nicht ladbar') } })
      .finally(() => { if (alive) setLoadingGraph(false) })
    return () => { alive = false }
  }, [reloadKey])

  const nNodes = graph?.nodes?.length ?? 0
  const nEdges = graph?.edges?.length ?? 0
  const hasGraph = nNodes > 0

  return (
    <div className="stage" style={{ padding: 0, overflow: 'hidden' }}>
      <div className="pagehead" style={{ marginBottom: 14 }}>
        <div>
          <div className="eyebrow">Gesamtgraph · aus den Mustern induziert</div>
          <h2 style={{ fontSize: 22 }}>Strategie-Gesamtgraph</h2>
          <div className="sub">
            Wächst aus den geschürften Mustern ·{' '}
            {loadingGraph ? 'lädt…' : graphErr ? graphErr : hasGraph
              ? `${nNodes} Knoten · ${nEdges} Verbindungen`
              : 'noch leer — im Basisdatensatz „Generieren" ausführen'}
          </div>
        </div>
      </div>

      <div className="panel" style={{ flex: 1, minHeight: 0 }}>
        <div className="panel-h">
          <span className="ph-t">Induzierter Graph</span>
          <span className="ph-m">
            {loadingGraph ? 'lädt…' : hasGraph ? `${nNodes} Knoten · ${nEdges} Kanten` : 'leer'}
          </span>
        </div>
        {loadingGraph ? (
          <div className="panel-b" style={{ fontFamily: 'var(--mono)', fontSize: 12, color: 'var(--ink3)' }}>Lädt …</div>
        ) : !hasGraph ? (
          <div className="panel-b" style={{
            flex: 1, minHeight: 0, display: 'flex', alignItems: 'center', justifyContent: 'center',
          }}>
            <div style={{ textAlign: 'center', maxWidth: 360 }}>
              <div style={{ fontSize: 14, fontWeight: 700, color: 'var(--ink)' }}>
                Noch kein Graph
              </div>
              <div style={{ fontSize: 12.5, color: 'var(--ink2)', marginTop: 6 }}>
                Der Gesamtgraph baut sich aus den generierten Mustern auf. Im Tab
                „Basisdatensatz“ auf „Generieren“ klicken — danach erscheint er hier.
              </div>
            </div>
          </div>
        ) : (
          <div className="graphwrap">
            <StrategyGraphViz variant="full" graphData={graph} />
          </div>
        )}
      </div>
    </div>
  )
}

// ── Staging-Aktionen (Annehmen / Verwerfen) — ECHT (Persist im Graphen) ────
function StagingActions({ decision, busy, onAccept, onReject }) {
  if (decision) {
    const ok = decision.kind === 'angenommen'
    return (
      <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
        <span className={`chip ${ok ? 'good' : ''} sm`}>
          {ok ? 'In die Strategie übernommen' : 'Verworfen'}
        </span>
        {ok && decision.note && (
          <span style={{ fontSize: 12, color: 'var(--good, #2e9e5b)' }}>{decision.note}</span>
        )}
      </div>
    )
  }
  return (
    <div style={{ display: 'flex', gap: 8 }}>
      <button className="btn sm primary" disabled={busy} onClick={onAccept}>
        {busy === 'accept' ? 'Übernehme …' : 'Annehmen'}
      </button>
      <button className="btn sm" disabled={busy} onClick={onReject}>
        {busy === 'reject' ? 'Verwerfe …' : 'Verwerfen'}
      </button>
    </div>
  )
}

function StateProposal({ item, decision, busy, onAccept, onReject }) {
  const verworfen = decision?.kind === 'verworfen'
  return (
    <div className="stagecard" style={{ opacity: verworfen ? 0.55 : 1 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <span className="eyebrow">Neuer Gesprächsschritt</span>
        <span className="chip sm">aus {item.support} Gesprächen</span>
      </div>
      <div style={{ fontSize: 13 }}>
        <b>{humanState(item.suggested_state_id)}</b>{' '}· Zug: {humanMove(item.suggested_move)}
      </div>
      {item.rationale && <div style={{ fontSize: 12, color: 'var(--ink2)' }}>{item.rationale}</div>}
      <StagingActions decision={decision} busy={busy} onAccept={onAccept} onReject={onReject} />
    </div>
  )
}

function EdgeProposal({ item, decision, busy, onAccept, onReject }) {
  const risk = Math.round((item.risk_ratio || 0) * 100)
  const verworfen = decision?.kind === 'verworfen'
  return (
    <div className="stagecard" style={{ opacity: verworfen ? 0.55 : 1 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <span className="eyebrow">Knackpunkt im Verlauf</span>
        <span className="chip bad sm">Risiko {risk} %</span>
      </div>
      <div style={{ fontSize: 13 }}>
        Bei <b>{humanEinwand(item.einwand_typ)}</b> → {humanMove(item.suggested_move)}
      </div>
      {item.rationale && <div style={{ fontSize: 12, color: 'var(--ink2)' }}>{item.rationale}</div>}
      <StagingActions decision={decision} busy={busy} onAccept={onAccept} onReject={onReject} />
    </div>
  )
}

function StagingModal({ proposedStates, knackEdges, decisions, busyFor, onAccept, onReject, onClose }) {
  const empty = proposedStates.length === 0 && knackEdges.length === 0
  return (
    <div className="scrim on" onClick={onClose}>
      <div className="modal" style={{ maxWidth: 600 }} onClick={(e) => e.stopPropagation()}>
        <div className="modal-h">
          <div>
            <div className="eyebrow">
              Gesprächs-Strategie wächst · {proposedStates.length} Schritte · {knackEdges.length} Verbindungen
            </div>
            <div className="modal-t">Wachstums-Vorschläge</div>
          </div>
          <button className="modal-x" onClick={onClose} aria-label="Schließen">✕</button>
        </div>
        <div className="modal-b" style={{ display: 'flex', flexDirection: 'column', gap: 11 }}>
          {empty ? (
            <div style={{ fontSize: 13, color: 'var(--ink2)' }}>Keine Wachstums-Vorschläge.</div>
          ) : (
            <>
              {proposedStates.map((item, i) => {
                const key = `state:${item.cluster_id}:${i}`
                return (
                  <StateProposal
                    key={key} item={item} decision={decisions[key]} busy={busyFor(key)}
                    onAccept={() => onAccept(key, item, 'state')}
                    onReject={() => onReject(key, item, 'state')}
                  />
                )
              })}
              {knackEdges.map((item, i) => {
                const key = `edge:${item.cluster_id}:${i}`
                return (
                  <EdgeProposal
                    key={key} item={item} decision={decisions[key]} busy={busyFor(key)}
                    onAccept={() => onAccept(key, item, 'edge')}
                    onReject={() => onReject(key, item, 'edge')}
                  />
                )
              })}
            </>
          )}
        </div>
      </div>
    </div>
  )
}

// ── Popup: ALLE Knackpunkte ──
function AllKnackModal({ knackpunkte, onClose }) {
  return (
    <div className="scrim on" onClick={onClose}>
      <div className="modal" style={{ maxWidth: 560 }} onClick={(e) => e.stopPropagation()}>
        <div className="modal-h">
          <div>
            <div className="eyebrow">Knackpunkte · {knackpunkte.length}</div>
            <div className="modal-t">Wo Gespräche kippen</div>
          </div>
          <button className="modal-x" onClick={onClose} aria-label="Schließen">✕</button>
        </div>
        <div className="modal-b" style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          {knackpunkte.map((k, i) => {
            const ex = (k.examples || [])[0]
            return (
              <div className="kpt" key={i}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                  <span className="chip warn sm">Einwand: {humanEinwand(k.einwand_typ)}</span>
                  <span className="kmalo">{k.count}× kritisch</span>
                </div>
                {ex && (
                  <div style={{ fontSize: 12 }}>
                    <span style={{ fontStyle: 'italic' }}>„{ex.knackpunkt || ex.snippet}“</span>
                    {ex.was_wirkte && <span style={{ color: 'var(--ink2)' }}> — wirkte: {ex.was_wirkte}</span>}
                  </div>
                )}
              </div>
            )
          })}
        </div>
      </div>
    </div>
  )
}

// ─────────────────────────────────────────────────────────────────────────
// (4) BEST PRACTICE & ENTWICKLUNG — sinnvolle Kombi des Rests aus LernenTab:
//     Erfolgsquoten · Knackpunkte · Wachstum (Δ + Nachlernen) · Staging.
// ─────────────────────────────────────────────────────────────────────────
function BestStep({ patterns, staging, loading, error, onReload }) {
  const counts = patterns?.counts || {}
  const clusters = patterns?.clusters || []
  const knackpunkte = patterns?.knackpunkte || []
  const proposedStates = staging?.proposed_states || []
  const knackEdges = staging?.knackpunkt_edges || []
  const corpus = counts.transcripts || 0
  const stagingTotal = proposedStates.length + knackEdges.length

  const [busy, setBusy] = useState(null) // 'learn' | 'train' | null
  const [growth, setGrowth] = useState(null)
  const [trainResult, setTrainResult] = useState(null)
  const [localErr, setLocalErr] = useState(null)
  const prevRef = useRef(null)
  const [showAllKnack, setShowAllKnack] = useState(false)
  const [showStaging, setShowStaging] = useState(false)
  const [decisions, setDecisions] = useState({})
  const [decideBusy, setDecideBusy] = useState(null)

  // Baseline für Δ merken, sobald Daten da sind.
  useEffect(() => {
    if (patterns && prevRef.current == null) {
      prevRef.current = {
        clusters: counts.clusters ?? 0,
        knack: counts.knackpunkte ?? knackpunkte.length,
        corpus,
      }
    }
  }, [patterns, counts, knackpunkte.length, corpus])

  // POST /api/patterns/learn — ganzen Korpus neu mahlen.
  const learn = useCallback(async () => {
    setBusy('learn'); setLocalErr(null)
    const before = prevRef.current || { clusters: 0, knack: 0, corpus: 0 }
    try {
      const res = await getJson('/api/patterns/learn', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({}),
      })
      if (res && res.ok === false) throw new Error(res.error || 'Lernen fehlgeschlagen')
      const p = await onReload()
      const nowClusters = res?.clusters ?? p?.counts?.clusters ?? 0
      const nowKnack = res?.knackpunkte ?? p?.counts?.knackpunkte ?? 0
      const nowCorpus = res?.corpus_size ?? p?.counts?.transcripts ?? 0
      setGrowth({
        dClusters: nowClusters - before.clusters,
        dKnack: nowKnack - before.knack,
        dCorpus: nowCorpus - before.corpus,
      })
      prevRef.current = { clusters: nowClusters, knack: nowKnack, corpus: nowCorpus }
    } catch (e) {
      setLocalErr(e.message || String(e))
    } finally {
      setBusy(null)
    }
  }, [onReload])

  // POST /api/train — Erfolgsquoten aus Outcomes neu berechnen.
  const retrain = useCallback(async () => {
    setBusy('train'); setLocalErr(null); setTrainResult(null)
    try {
      const res = await getJson('/api/train', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({}),
      })
      if (!res || res.ok === false) throw new Error((res && res.error) || 'Nachlernen fehlgeschlagen')
      setTrainResult({ edges_updated: res.edges_updated ?? 0, calls_processed: res.calls_processed ?? 0 })
      await onReload()
    } catch (e) {
      setLocalErr(e.message || String(e))
    } finally {
      setBusy(null)
    }
  }, [onReload])

  // Staging annehmen / verwerfen (ECHT im Graphen).
  const accept = useCallback(async (key, item, kind) => {
    setDecideBusy({ key, action: 'accept' }); setLocalErr(null)
    const body = kind === 'edge'
      ? {
          id: item.cluster_id, cluster_id: item.cluster_id, kind: 'edge',
          einwand_typ: item.einwand_typ, suggested_move: item.suggested_move,
          source_state: item.source_state || null, target_state: item.target_state || null,
          label: item.suggested_move,
        }
      : {
          id: item.suggested_state_id, cluster_id: item.cluster_id, kind: 'state',
          suggested_state_id: item.suggested_state_id, suggested_move: item.suggested_move,
          label: item.suggested_move,
        }
    try {
      const res = await getJson('/api/patterns/accept', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      })
      if (!res || res.ok === false) throw new Error((res && res.error) || 'Übernahme fehlgeschlagen')
      const note = res.added_node && res.added_edge
        ? '+1 Schritt · +1 Verbindung'
        : res.added_node ? '+1 Schritt' : res.added_edge ? '+1 Verbindung' : 'übernommen'
      setDecisions((prev) => ({ ...prev, [key]: { kind: 'angenommen', note } }))
      await onReload()
    } catch (e) {
      setLocalErr(e.message || String(e))
    } finally {
      setDecideBusy(null)
    }
  }, [onReload])

  const reject = useCallback(async (key, item, kind) => {
    setDecideBusy({ key, action: 'reject' }); setLocalErr(null)
    const body = {
      id: kind === 'edge' ? item.cluster_id : item.suggested_state_id,
      cluster_id: item.cluster_id, suggested_state_id: item.suggested_state_id || null, kind,
    }
    try {
      const res = await getJson('/api/patterns/reject', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
      })
      if (!res || res.ok === false) throw new Error((res && res.error) || 'Verwerfen fehlgeschlagen')
      setDecisions((prev) => ({ ...prev, [key]: { kind: 'verworfen' } }))
      await onReload()
    } catch (e) {
      setLocalErr(e.message || String(e))
    } finally {
      setDecideBusy(null)
    }
  }, [onReload])

  const busyFor = useCallback((key) => (
    decideBusy && decideBusy.key === key ? decideBusy.action : null
  ), [decideBusy])

  // Erfolgsquoten über ALLE Cluster aggregieren (Umlaut-/Schreibvarianten kollabieren).
  const normKey = (id) => String(id || '')
    .toLowerCase().normalize('NFD').replace(/[̀-ͯ]/g, '')
    .replace(/ae/g, 'a').replace(/oe/g, 'o').replace(/ue/g, 'u')
  const { aggEntries, aggTotal, aggMax } = useMemo(() => {
    const byKey = {}
    for (const cl of clusters) {
      for (const [id, n] of Object.entries(cl.outcome_dist || {})) {
        const key = normKey(id)
        const tone = outcomeTone(id)
        if (!byKey[key]) byKey[key] = { id, label: humanOutcome(id), tone, n: n || 0 }
        else { byKey[key].n += (n || 0); if (!byKey[key].tone && tone) byKey[key].tone = tone }
      }
    }
    const entries = Object.values(byKey).sort((a, b) => b.n - a.n)
    return {
      aggEntries: entries,
      aggTotal: entries.reduce((s, e) => s + e.n, 0),
      aggMax: entries.reduce((m, e) => Math.max(m, e.n), 0) || 1,
    }
  }, [clusters])

  const KNACK_VISIBLE = 4
  const visibleKnack = knackpunkte.slice(0, KNACK_VISIBLE)
  const restKnack = knackpunkte.length - visibleKnack.length

  return (
    <div className="stage" style={{ padding: 0, overflow: 'hidden' }}>
      <div className="pagehead" style={{ marginBottom: 14 }}>
        <div>
          <div className="eyebrow">Best Practice & Entwicklung</div>
          <h2 style={{ fontSize: 22 }}>Erfolg, Knackpunkte und Wachstum</h2>
        </div>
        <div className="hactions">
          {trainResult && (
            <span className="chip good sm">
              {trainResult.edges_updated} Verbindungen · {trainResult.calls_processed} Anrufe
            </span>
          )}
          <button className="btn primary sm" onClick={learn} disabled={!!busy}>
            {busy === 'learn' ? 'Lerne …' : 'Jetzt aus Anrufen lernen'}
          </button>
          <button className="btn sm" onClick={retrain} disabled={!!busy}>
            {busy === 'train' ? 'Aktualisiere …' : 'Erfolgsquoten aktualisieren'}
          </button>
        </div>
      </div>

      {(error || localErr) && (
        <div className="panel" style={{ marginBottom: 12, flex: 'none' }}>
          <div className="panel-b">
            <span className="chip bad sm">Fehler</span>
            <span style={{ marginLeft: 8, fontSize: 13 }}>{error || localErr}</span>
            <button className="btn sm" style={{ marginLeft: 12 }} onClick={onReload}>Erneut</button>
          </div>
        </div>
      )}

      {loading ? (
        <div className="panel" style={{ flex: 'none' }}>
          <div className="panel-b" style={{ fontFamily: 'var(--mono)', fontSize: 12, color: 'var(--ink3)' }}>Lädt …</div>
        </div>
      ) : (
        <div className="panel" style={{ flex: 1, minHeight: 0 }}>
          <div className="panel-h">
            <span className="ph-t">Wachstum & Erfolg</span>
            <span className="ph-m">
              {growth && (growth.dCorpus > 0 || growth.dClusters > 0 || growth.dKnack > 0)
                ? 'gerade dazugelernt' : 'aus echten Gesprächen'}
            </span>
          </div>
          <div className="panel-b learn-right" style={{ flex: 1, minHeight: 0, overflow: 'hidden', display: 'flex', flexDirection: 'column', gap: 12 }}>
            <div className="statrow">
              <div className="stattile">
                <div className="st-n">{corpus}{growth?.dCorpus > 0 && <b>+{growth.dCorpus}</b>}</div>
                <div className="st-k">Gespräche</div>
              </div>
              <div className="stattile">
                <div className="st-n">{counts.clusters || 0}{growth?.dClusters > 0 && <b>+{growth.dClusters}</b>}</div>
                <div className="st-k">Muster</div>
              </div>
              <div className="stattile">
                <div className="st-n">{counts.knackpunkte ?? knackpunkte.length}{growth?.dKnack > 0 && <b>+{growth.dKnack}</b>}</div>
                <div className="st-k">Knackpunkte</div>
              </div>
            </div>

            {aggEntries.length > 0 && (
              <div className="lrsec">
                <div className="subhead">Erfolgsquoten</div>
                <div className="qbars">
                  {aggEntries.map(({ id, label, tone, n }) => (
                    <div className="qbar" key={id}>
                      <span className="qb-l">{label}</span>
                      <span className="qb-track">
                        <i className={`qb-fill ${tone}`} style={{ width: `${Math.round((n / aggMax) * 100)}%` }} />
                      </span>
                      <span className="qb-v">
                        {aggTotal > 0 ? Math.round((n / aggTotal) * 100) : 0}<small>%</small><em>{n}</em>
                      </span>
                    </div>
                  ))}
                </div>
              </div>
            )}

            <div className="lrsec">
              <div className="subhead lrsec-h">
                <span>Knackpunkte · wo Gespräche kippen</span>
                {knackpunkte.length > 0 && (
                  <button className="more-row" style={{ marginTop: 0, padding: 0 }} onClick={() => setShowAllKnack(true)}>
                    alle ansehen →
                  </button>
                )}
              </div>
              {knackpunkte.length === 0 ? (
                <span style={{ fontSize: 12.5, color: 'var(--ink2)' }}>Keine Knackpunkte erkannt.</span>
              ) : (
                <div className="klist">
                  {visibleKnack.map((k, i) => (
                    <div className="krow" key={i}>
                      <span className="kr-dot" aria-hidden="true" />
                      <span className="kr-l">{humanEinwand(k.einwand_typ)}</span>
                      <span className="kr-n">{k.count}<small>× kritisch</small></span>
                    </div>
                  ))}
                  {restKnack > 0 && (
                    <button className="more-row" style={{ marginTop: 0 }} onClick={() => setShowAllKnack(true)}>
                      +{restKnack} weitere Knackpunkte ansehen →
                    </button>
                  )}
                </div>
              )}
            </div>

            <div className="lrfoot">
              <div className="subhead lrsec-h" style={{ margin: 0 }}>
                <span>Gesprächs-Strategie wächst</span>
                <button className="btn sm" disabled={stagingTotal === 0} onClick={() => setShowStaging(true)}>
                  {stagingTotal > 0
                    ? `${proposedStates.length} Schritte · ${knackEdges.length} Verbindungen prüfen`
                    : 'Keine Vorschläge'}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {showAllKnack && <AllKnackModal knackpunkte={knackpunkte} onClose={() => setShowAllKnack(false)} />}
      {showStaging && (
        <StagingModal
          proposedStates={proposedStates}
          knackEdges={knackEdges}
          decisions={decisions}
          busyFor={busyFor}
          onAccept={accept}
          onReject={reject}
          onClose={() => setShowStaging(false)}
        />
      )}
    </div>
  )
}

// ─────────────────────────────────────────────────────────────────────────
// Haupt-Tab: Subnav + geteilter Muster-/Staging-Datenstand.
// ─────────────────────────────────────────────────────────────────────────
export default function LernStratTab() {
  // step aus ?step=… (gespiegelt) oder lokal; Default 'basis'.
  const readStep = () => {
    const s = new URLSearchParams(location.search).get('step')
    return STEP_IDS.includes(s) ? s : 'basis'
  }
  const [step, setStep] = useState(readStep())
  // Subnav-Wechsel über den App-Vertrag (pushState + popstate), damit der
  // Präsentations-Stepper in App.jsx (go(tab, step)) dieselbe Subnav fährt.
  const goStep = useCallback((id) => {
    setStep(id)
    try {
      const u = new URL(location.href)
      u.searchParams.set('tab', 'lernstrat')
      u.searchParams.set('step', id)
      history.pushState({}, '', u)
      window.dispatchEvent(new PopStateEvent('popstate'))
    } catch { /* ignore */ }
  }, [])

  // Auf popstate hören — der Präsentations-Stepper schaltet ?step extern um.
  useEffect(() => {
    const on = () => setStep(readStep())
    window.addEventListener('popstate', on)
    return () => window.removeEventListener('popstate', on)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  // Geteilter Datenstand: /api/patterns + /api/patterns/staging.
  const [patterns, setPatterns] = useState(null)
  const [staging, setStaging] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  // Bump → Gesamtgraph-Tab lädt neu (z. B. nach Mining/Reset).
  const [graphKey, setGraphKey] = useState(0)

  // Rohe Transkripte (Basisdatensatz) — eigener, vom Mining unabhängiger Stand.
  const [rawTranscripts, setRawTranscripts] = useState(null)
  const [rawLoading, setRawLoading] = useState(true)
  const [rawError, setRawError] = useState(null)

  const load = useCallback(async (silent = false) => {
    if (!silent) setLoading(true)
    setError(null)
    try {
      const [p, s] = await Promise.all([
        getJson('/api/patterns'),
        getJson('/api/patterns/staging'),
      ])
      setPatterns(p)
      setStaging(s)
      return p
    } catch (e) {
      setError(e.message || String(e))
      return null
    } finally {
      if (!silent) setLoading(false)
    }
  }, [])

  const loadRaw = useCallback(async () => {
    setRawLoading(true)
    setRawError(null)
    try {
      const r = await getJson('/api/transcripts/raw')
      setRawTranscripts(r?.transcripts || [])
    } catch (e) {
      setRawError(e.message || String(e))
      setRawTranscripts([])
    } finally {
      setRawLoading(false)
    }
  }, [])

  useEffect(() => { load(); loadRaw() }, [load, loadRaw])

  // Reload-Helfer für die Unterseiten (silent, gibt patterns zurück).
  const reload = useCallback(() => load(true), [load])
  const onGraphRebuilt = useCallback(() => setGraphKey((k) => k + 1), [])
  const mined = !!(patterns?.mined || (patterns?.clusters || []).length > 0)

  return (
    <div className="stage">
      <div className="subnav" role="tablist" aria-label="Lernen & Strategie" style={{ alignSelf: 'flex-start' }}>
        {STEPS.map((s) => (
          <button
            key={s.id}
            role="tab"
            aria-selected={step === s.id}
            className={'subtab' + (step === s.id ? ' on' : '')}
            onClick={() => goStep(s.id)}
          >
            {s.label}
          </button>
        ))}
      </div>

      <div style={{ flex: 1, minHeight: 0, display: 'flex', flexDirection: 'column' }}>
        {step === 'basis' && (
          <BasisStep
            rawTranscripts={rawTranscripts} rawLoading={rawLoading} rawError={rawError}
            mined={mined} onReloadRaw={loadRaw}
            onReload={reload} onGraphRebuilt={onGraphRebuilt}
          />
        )}
        {step === 'muster' && (
          <MusterStep patterns={patterns} loading={loading} error={error} onReload={reload} />
        )}
        {step === 'graph' && <GraphStep reloadKey={graphKey} />}
        {step === 'best' && (
          <BestStep
            patterns={patterns} staging={staging} loading={loading} error={error} onReload={reload}
          />
        )}
      </div>
    </div>
  )
}
