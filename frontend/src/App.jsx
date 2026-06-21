import React, { Suspense, useEffect, useState } from 'react'
import { getHealth, getCases } from './lib/api.js'

// Tabs liefern jeweils den <div class="stage">…</div>-Inhalt (Clarity-Shell hier drumherum).
const StartTab = React.lazy(() => import('./tabs/StartTab.jsx'))
const FaelleTab = React.lazy(() => import('./tabs/FaelleTab.jsx'))
const LernStratTab = React.lazy(() => import('./tabs/LernStratTab.jsx'))
const SourcesTab = React.lazy(() => import('./tabs/SourcesTab.jsx'))
// Versteckte Routen (kein Nav-Eintrag): Live ist die neue Kern-Engine und nur
// noch aus dem Fallbearbeitung-Overlay (bzw. ?tab=live direkt) erreichbar.
// Lernen/Strategie werden von LernStratTab konsumiert, bleiben aber als
// direkte ?tab-Routen auflösbar (Alt-Handshakes aus StartTab etc.).
const LiveCallTab = React.lazy(() => import('./tabs/LiveCallTab.jsx'))
const StrategyTab = React.lazy(() => import('./tabs/StrategyTab.jsx'))
const LernenTab = React.lazy(() => import('./tabs/LernenTab.jsx'))

// ── EINZIGE Nav-Stelle: die vier sichtbaren Arbeitsbereiche (lean) ──────────
const NAV = [
  { id: 'start', label: 'Startseite', el: StartTab, ic: '<path d="M3 12l9-9 9 9"/><path d="M5 10v10h14V10"/><path d="M9 20v-6h6v6"/>' },
  { id: 'faelle', label: 'Fallbearbeitung', el: FaelleTab, ic: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 9h18"/>' },
  { id: 'lernstrat', label: 'Lernen & Strategie', el: LernStratTab, ic: '<path d="M12 3v18M4 8l8-5 8 5"/><path d="M4 8v8l8 5 8-5V8"/>' },
  { id: 'quellen', label: 'Quellen & Recht', el: SourcesTab, ic: '<path d="M6 3h9l5 5v13H6z"/><path d="M15 3v5h5"/>' },
]
// Versteckte Routen — auflösbar via ?tab=…, aber NICHT in der Nav.
const HIDDEN = [
  { id: 'live', label: 'Live-Anruf', el: LiveCallTab },
  { id: 'strategie', label: 'Gesprächs-Strategie', el: StrategyTab },
  { id: 'lernen', label: 'Lernen', el: LernenTab },
]
const ALL = [...NAV, ...HIDDEN]
const SVG = (inner) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">${inner}</svg>`

// ════════════════════════════════════════════════════════════════════════
// Präsentationsmodus (?present=1)
// Eine feste Sequenz aus Tab-/Step-/Overlay-Wechseln, gefahren über den
// vorhandenen pushState+popstate-Vertrag (KEIN neues Routing). Jeder Schritt
// hat ein Ziel (Tab + optional ?step) und eine kurze Klartext-Ansage; manche
// Schritte sind eine Hand-Aktion im geöffneten Tab („Fall öffnen", „weiter →
// Live"), die der Controller ansagt.
// ════════════════════════════════════════════════════════════════════════
const PRESENT_STEPS = [
  { tab: 'start', title: 'Startseite', say: 'Der rote Faden: vom Grundwissen zum lernenden Anruf.' },
  { tab: 'lernstrat', step: 'basis', title: 'Lernen — Basistraining', say: 'Aus echten Klärgesprächen lernt das System die Grundstrategie.' },
  { tab: 'lernstrat', step: 'muster', title: 'Lernen — Muster & Knackpunkte', say: 'Was wirkt — und wo Gespräche kippen.' },
  { tab: 'lernstrat', step: 'graph', title: 'Strategie — Graph', say: 'Der fertig trainierte Gesprächs-Graph.' },
  { tab: 'lernstrat', step: 'best', title: 'Strategie — beste Züge', say: 'Die Züge nach gelernter Erfolgsquote.' },
  { tab: 'faelle', title: 'Fallbearbeitung', say: 'Das Fall-Board mit echten Klärfällen.' },
  { tab: 'faelle', action: 'open-case', title: 'Fall öffnen — Profil', say: 'Einen Fall anklicken → das Profil öffnet sich (editierbar).' },
  { tab: 'faelle', action: 'overlay-live', title: 'Im Overlay: weiter → Live', say: 'Im Fall-Overlay „Klärfall-Anruf starten" → die Live-Engine übernimmt.' },
  { tab: 'live', title: 'Live — die Kern-Engine', say: 'Zug für Zug der beste nächste Schritt — graph-getrieben.' },
  { tab: 'done', title: 'Präsentation abgeschlossen', say: 'Vom Grundwissen über die trainierte Strategie bis zum lernenden Live-Anruf.' },
]

function useRoute() {
  const params = () => new URLSearchParams(location.search)
  const read = () => params().get('tab') || 'start'
  const readPresent = () => params().get('present') === '1'
  const [tab, setTab] = useState(read())
  const [present, setPresent] = useState(readPresent())
  useEffect(() => {
    const on = () => { setTab(read()); setPresent(readPresent()) }
    window.addEventListener('popstate', on)
    return () => window.removeEventListener('popstate', on)
  }, [])
  // go(): Tab (+ optional step) setzen; present-Flag bleibt erhalten.
  const go = (id, step) => {
    const u = new URL(location.href)
    u.searchParams.set('tab', id)
    if (step) u.searchParams.set('step', step); else u.searchParams.delete('step')
    history.pushState({}, '', u)
    window.dispatchEvent(new PopStateEvent('popstate'))
    setTab(id)
  }
  return [tab, go, present]
}

// ── Dünner Präsentations-Stepper-Controller ───────────────────────────────
// Fährt PRESENT_STEPS der Reihe nach. „weiter →" pro Schritt löst den nächsten
// goToTab/step bzw. die nächste Overlay-Hand-Aktion aus (über den vorhandenen
// pushState+popstate-Vertrag). Sitzt als ruhige Leiste unten, überlagert nicht
// die feste Bühne (fixed, kein Layout-Reflow).
function PresentBar({ go }) {
  const [i, setI] = useState(0)
  const cur = PRESENT_STEPS[i]
  const last = i >= PRESENT_STEPS.length - 1

  // Beim Schrittwechsel navigieren (außer reine Hand-Aktionen, die im aktuellen
  // Tab bleiben). 'done' ist ein virtueller Abschluss-Schritt (kein Tab-Wechsel).
  useEffect(() => {
    if (!cur) return
    if (cur.action) return // open-case / overlay-live: im selben Tab, Hand-Ansage
    if (cur.tab === 'done') return
    go(cur.tab, cur.step)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [i])

  const next = () => setI((n) => Math.min(n + 1, PRESENT_STEPS.length - 1))
  const prev = () => setI((n) => Math.max(n - 1, 0))
  const exit = () => {
    const u = new URL(location.href)
    u.searchParams.delete('present')
    history.pushState({}, '', u)
    window.dispatchEvent(new PopStateEvent('popstate'))
  }

  return (
    <div className="present-bar" role="region" aria-label="Präsentationsmodus">
      <span className="pb-step">{i + 1}/{PRESENT_STEPS.length}</span>
      <div className="pb-body">
        <div className="pb-title">{cur.title}</div>
        <div className="pb-say">{cur.say}</div>
      </div>
      <div className="pb-actions">
        <button className="btn sm" onClick={prev} disabled={i === 0}>← zurück</button>
        {last
          ? <button className="btn primary sm" onClick={exit}>Beenden ✓</button>
          : <button className="btn primary sm" onClick={next}>weiter →</button>}
        <button className="btn sm" onClick={exit} title="Präsentation verlassen">✕</button>
      </div>
    </div>
  )
}

class Boundary extends React.Component {
  constructor(p) { super(p); this.state = { err: null } }
  static getDerivedStateFromError(err) { return { err } }
  componentDidUpdate(prev) { if (prev.tabId !== this.props.tabId && this.state.err) this.setState({ err: null }) }
  render() {
    if (this.state.err) return <div className="stage"><div className="vv-placeholder">Bereich wird gebaut.<br />{String(this.state.err.message || this.state.err)}</div></div>
    return this.props.children
  }
}

export default function App() {
  const [tab, go, present] = useRoute()
  const [health, setHealth] = useState(null)
  const [caseCount, setCaseCount] = useState(null)
  useEffect(() => {
    getHealth().then(setHealth).catch(() => setHealth({ ok: false }))
    getCases().then((d) => setCaseCount((d?.cases || d || []).length || null)).catch(() => {})
  }, [])

  const active = ALL.find((n) => n.id === tab) || NAV[0]
  const Active = active.el
  const voiceLive = !!health?.elevenlabs

  return (
    <div className={'app' + (present ? ' presenting' : '')}>
      <aside className="rail">
        <div className="brand">
          <span className="logo"><svg viewBox="0 0 24 24" fill="none"><path d="M13 2L4 14h6l-1 8 9-12h-6l1-8z" fill="currentColor" /></svg></span>
          <div><div className="bn">VoltVoice</div><div className="bs">Sachbearbeiter</div></div>
        </div>
        <div className="navlbl">Arbeitsbereich</div>
        <nav className="nav">
          {NAV.map((n) => (
            <div key={n.id} className={'navitem' + (n.id === tab ? ' on' : '')} onClick={() => go(n.id)} role="button" tabIndex={0}>
              <span className="ic" dangerouslySetInnerHTML={{ __html: SVG(n.ic) }} />
              {n.label}
              {n.id === 'faelle' && caseCount ? <span className="badge">{caseCount}</span> : null}
            </div>
          ))}
        </nav>
        <div className="railfoot">
          <div className="statlines">
            <div className="statline"><span className="led" style={{ background: '#15A37A' }} />KI <b>Mimo</b></div>
            <div className="statline"><span className="led" style={{ background: voiceLive ? '#15A37A' : '#9DA09B' }} />Stimme <b>{voiceLive ? 'live' : 'Demo'}</b></div>
          </div>
          <div className="who"><span className="ava">SB</span><div><div className="nm">Sachbearbeitung</div><div className="rl">Nomos Energie</div></div></div>
        </div>
      </aside>
      <div className="main">
        <div className="top">
          <div className="crumb"><span>VoltVoice</span><span className="sl">/</span><b>{active.label}</b></div>
          <div className="sp" />
          <span className="topchip"><span className="led" style={{ background: '#15A37A' }} />KI Mimo</span>
          <span className="topchip"><span className="led" style={{ background: voiceLive ? '#15A37A' : '#9DA09B' }} />Stimme {voiceLive ? 'live' : 'Demo'}</span>
        </div>
        <Boundary tabId={tab}>
          <Suspense fallback={<div className="stage"><div className="vv-placeholder">lädt…</div></div>}>
            <Active />
          </Suspense>
        </Boundary>
      </div>
      {present && <PresentBar go={go} />}
    </div>
  )
}
