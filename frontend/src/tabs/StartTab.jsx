import React from 'react'

// ════════════════════════════════════════════════════════════════════════
// Tab "Start" — ruhige Landing-Startseite (Default beim App-Öffnen).
//
// Zeigt den roten Faden in Handwerker-Deutsch als EINEN Bildschirm (kein
// Scrollen): vier nummerierte Schritte vom Basistraining bis zum lernenden
// Anruf, jeder mit 1–2 Sätzen Klartext und einem Knopf in den passenden Tab.
// Plus ein klarer Haupt-CTA „Loslegen → Live-Anruf".
//
// Routing-Muster wie überall in der App: history.pushState(?tab=…) +
// PopStateEvent — die App-Shell hört auf popstate und schaltet den Tab um.
// ════════════════════════════════════════════════════════════════════════

// ── Tab-Wechsel (gleicher Vertrag wie in LernenTab/LiveCallTab) ──────────
function goToTab(tabId) {
  history.pushState({}, '', `?tab=${tabId}`)
  window.dispatchEvent(new PopStateEvent('popstate'))
}

const STEPS = [
  {
    n: 1,
    label: 'Basistraining',
    txt: (
      <>Aus rund <b>30 aufgezeichneten Klärgesprächen</b> lernt das System die
      Grundstrategie — welche Gesprächs-Züge erfahrungsgemäß zum Ziel führen
      (mit Erfolgsquoten).</>
    ),
    cta: 'Zum Basistraining',
    tab: 'lernen',
  },
  {
    n: 2,
    label: 'Trainierte Strategie',
    txt: (
      <>Fertig ist der <b>Gesprächs-Strategie-Graph</b> mit gelernten
      Erfolgsquoten — ein Plan, der für jede Situation den besten nächsten Zug
      kennt.</>
    ),
    cta: 'Strategie ansehen',
    tab: 'strategie',
  },
  {
    n: 3,
    label: 'Agent ruft an',
    txt: (
      <>Der Agent ruft <b>live an</b> und wählt auf dem trainierten Graphen
      <b> Zug für Zug den besten nächsten Schritt</b>: Offenlegung →
      Einwilligung → Fakten → Rücklesen → Einwand → Abschluss.</>
    ),
    cta: 'Live-Anruf öffnen',
    tab: 'live',
  },
  {
    n: 4,
    label: 'Lernt weiter',
    txt: (
      <>Aus <b>jedem Anruf</b> wächst die Strategie weiter — neue Muster,
      Knackpunkte und treffsicherere Erfolgsquoten.</>
    ),
    cta: 'Lernen öffnen',
    tab: 'lernen',
  },
]

const ARROW = (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
    <path d="M5 12h14M13 6l6 6-6 6" />
  </svg>
)

export default function StartTab() {
  return (
    <div className="stage start-stage">
      {/* ── Kopf: ruhiger Titel, ein Satz Einordnung ── */}
      <div className="start-head">
        <div className="eyebrow">VoltVoice · So läuft es</div>
        <h1 className="start-h1">Vom Grundwissen zum lernenden Anruf</h1>
        <p className="start-sub">
          Der rote Faden: aus echten Klärgesprächen wird eine trainierte
          Strategie — der Agent ruft damit live an und lernt aus jedem Gespräch
          weiter.
        </p>
      </div>

      {/* ── Vier nummerierte Schritte (eine Reihe, kein Scrollen) ── */}
      <div className="start-flow">
        {STEPS.map((s, i) => (
          <React.Fragment key={s.n}>
            <div className="start-step">
              <div className="ss-top">
                <span className="ss-n">{s.n}</span>
                <span className="ss-l">{s.label}</span>
              </div>
              <p className="ss-txt">{s.txt}</p>
              <button className="btn sm ss-btn" onClick={() => goToTab(s.tab)}>
                {s.cta} →
              </button>
            </div>
            {i < STEPS.length - 1 && <span className="start-arrow">{ARROW}</span>}
          </React.Fragment>
        ))}
      </div>

      {/* ── Haupt-CTA: direkt in den Live-Anruf ── */}
      <div className="start-cta">
        <div className="sc-txt">
          <span className="eyebrow">Direkt ausprobieren</span>
          <div className="sc-h">Loslegen — der Agent ruft an</div>
        </div>
        <button className="btn primary sc-go" onClick={() => goToTab('live')}>
          Loslegen → Live-Anruf →
        </button>
      </div>
    </div>
  )
}
