import { useState, useEffect, useCallback } from 'react'
import { getBdew, getMalu, getLegalGraph, triangulate, getCases } from '../lib/api.js'

// ════════════════════════════════════════════════════════════════════════
// Frame 05 · "Quellen & Recht" (Clarity-Redesign)
// Segment-Subnav (React-State) mit 5 Panes:
//   (1) Stammdaten   — Marktpartner (BDEW) + Marktlokationen
//   (2) Rechtsgraph  — Rechtsregeln als Knoten/Kanten
//   (3) Triangulation— Identifikation → Sicherheit (hoch/mittel/niedrig)
//   (4) MaKo-Glossar — Begriffserklärungen (bereits Klartext)
//   (5) Fixtures     — Beispiel-Fälle aus den echten Daten
// KLARTEXT-Regel: keine rohen Enum-IDs (LF/NB/gate/result/A/B/C …) in der UI;
// alles wird hier auf menschenlesbare deutsche Beschriftungen abgebildet.
// Demo-Niveau, kein Rechtsrat. NUR Clarity-CSS-Klassen.
// ════════════════════════════════════════════════════════════════════════

// ── kleine Status-Bausteine (Clarity-Klassen) ─────────────────────────────

function Loading({ label = 'Lädt …' }) {
  return (
    <div className="eyebrow" style={{ padding: '14px 4px' }}>{label}</div>
  )
}

function ErrorBox({ message, onRetry }) {
  return (
    <div className="statusstrip" style={{ background: 'color-mix(in srgb,var(--bad) 8%,#fff)' }}>
      <span className="chip bad sm">Fehler</span>
      <span style={{ flex: 1, color: 'var(--ink2)' }}>{message}</span>
      {onRetry && (
        <button className="btn sm" type="button" onClick={onRetry}>Erneut</button>
      )}
    </div>
  )
}

function Empty({ label = 'Keine Daten vorhanden.' }) {
  return (
    <div className="eyebrow" style={{ padding: '14px 4px' }}>{label}</div>
  )
}

// einfacher Daten-Hook mit Loading/Error/Reload
function useResource(loader) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(true)

  const reload = useCallback(() => {
    let alive = true
    setLoading(true)
    setError(null)
    loader()
      .then((d) => { if (alive) setData(d) })
      .catch((e) => { if (alive) setError(e.message || String(e)) })
      .finally(() => { if (alive) setLoading(false) })
    return () => { alive = false }
    // loader ist je Aufruf neu, deshalb bewusst ohne Abhängigkeiten
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(reload, [reload])
  return { data, error, loading, reload }
}

// fetch-Helfer für /api/mako/glossary (nicht in api.js)
async function fetchJson(url, opts) {
  const res = await fetch(url, opts)
  if (!res.ok) {
    let detail = `HTTP ${res.status}`
    try {
      const body = await res.json()
      if (body && body.detail) detail = body.detail
    } catch { /* kein JSON-Body */ }
    const err = new Error(detail)
    err.status = res.status
    throw err
  }
  return res.json()
}

// Adresse aus verschachteltem Objekt hübsch formatieren
function fmtAddress(a) {
  if (!a || typeof a !== 'object') return '—'
  const line1 = [a.street, a.house_no].filter(Boolean).join(' ')
  const line2 = [a.zip, a.city].filter(Boolean).join(' ')
  return [line1, line2].filter(Boolean).join(', ') || '—'
}

// ════════════════════════════ (1) Stammdaten ══════════════════════════════

// Marktpartner-Rolle (BDEW-Code LF/NB) menschlich. „LF" = Lieferant (verkauft
// Strom), „NB" = Netzbetreiber (betreibt das Netz vor Ort).
function roleChip(role) {
  if (role === 'LF') return <span className="chip info sm">Lieferant</span>
  if (role === 'NB') return <span className="chip good sm">Netzbetreiber</span>
  return <span className="chip sm">{role || 'Unbekannt'}</span>
}

function StammdatenPane() {
  const bdew = useResource(getBdew)
  const malu = useResource(getMalu)

  const bdewRows = Array.isArray(bdew.data) ? bdew.data : []
  const maluRows = Array.isArray(malu.data) ? malu.data : []

  return (
    <>
      <div className="panel" style={{ flex: '0 0 auto', marginBottom: 14 }}>
        <div className="panel-h">
          <span className="ph-t">Marktpartner (Lieferanten & Netzbetreiber)</span>
          <span className="ph-m">
            {bdew.loading ? 'lädt …' : bdew.error ? 'Fehler' : `${bdewRows.length} Partner`}
          </span>
        </div>
        <div className="panel-b" style={{ overflow: 'auto' }}>
          {bdew.loading ? (
            <Loading label="Marktpartner laden …" />
          ) : bdew.error ? (
            <ErrorBox message={bdew.error} onRetry={bdew.reload} />
          ) : bdewRows.length === 0 ? (
            <Empty label="Keine Marktpartner gefunden." />
          ) : (
            <table className="tbl">
              <thead>
                <tr>
                  <th>Marktpartner-Nr.</th><th>Name</th><th>Rolle</th><th>Telefon</th><th>E-Mail</th>
                </tr>
              </thead>
              <tbody>
                {bdewRows.map((r, i) => (
                  <tr key={r.bdew_code || i}>
                    <td className="mono">{r.bdew_code || '—'}</td>
                    <td>{r.name || '—'}</td>
                    <td>{roleChip(r.role)}</td>
                    <td className="mono">{r.phone || '—'}</td>
                    <td className="mono">{r.email || '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>

      <div className="panel" style={{ flex: 1 }}>
        <div className="panel-h">
          <span className="ph-t">Marktlokationen (Stromzähler & Anschlüsse)</span>
          <span className="ph-m">
            {malu.loading ? 'lädt …' : malu.error ? 'Fehler' : `${maluRows.length} Marktlokationen`}
          </span>
        </div>
        <div className="panel-b" style={{ flex: 1, overflow: 'auto' }}>
          {malu.loading ? (
            <Loading label="Marktlokationen laden …" />
          ) : malu.error ? (
            <ErrorBox message={malu.error} onRetry={malu.reload} />
          ) : maluRows.length === 0 ? (
            <Empty label="Keine Marktlokationen gefunden." />
          ) : (
            <table className="tbl">
              <thead>
                <tr>
                  <th>Marktlokation (MaLo)</th><th>Messlokation (MeLo)</th><th>Zähler-Nr.</th><th>Name</th><th>Adresse</th><th>Netzbetreiber-Nr.</th>
                </tr>
              </thead>
              <tbody>
                {maluRows.map((r, i) => (
                  <tr key={r.malo_id || i}>
                    <td className="mono">{r.malo_id || '—'}</td>
                    <td className="mono">{r.melo_id || '—'}</td>
                    <td className="mono">{r.meter_number || '—'}</td>
                    <td>{r.name || '—'}</td>
                    <td>{fmtAddress(r.address)}</td>
                    <td className="mono">{r.nb_code || '—'}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>
    </>
  )
}

// ════════════════════════════ (2) Rechtsgraph ═════════════════════════════

// Knotenart (interner type gate/result/norm) → Klartext + Chip-Ton.
//   gate   = Voraussetzung, die erfüllt sein muss
//   result = rechtliche Folge, wenn die Voraussetzung greift
//   norm   = die zugrundeliegende Gesetzesstelle
const RULE_TONE = { gate: 'warn', result: 'good', norm: 'info' }
const RULE_LABEL = { gate: 'Voraussetzung', result: 'Rechtsfolge', norm: 'Gesetzesstelle' }

function RuleField({ label, value, mono }) {
  return (
    <div className="field">
      <span className="fl">{label}</span>
      <span className={mono ? 'fv mono' : 'fv'}>{value}</span>
    </div>
  )
}

function RuleCard({ rule, edges }) {
  const tone = RULE_TONE[rule.type] || 'info'
  const label = RULE_LABEL[rule.type] || rule.type || 'Regel'
  const outgoing = edges.filter((e) => e.source === rule.id)
  return (
    <div className="rule">
      <div className="rh">
        <span className="rt">{rule.label || rule.id}</span>
        <span className="rid">{rule.id}</span>
        <span className={`chip ${tone} sm`} style={{ marginLeft: 'auto' }}>{label}</span>
      </div>
      {rule.fact && <RuleField label="Sachverhalt" value={rule.fact} />}
      {rule.norm && <RuleField label="Gesetzesstelle" value={rule.norm} mono />}
      {rule.gate && <RuleField label="Voraussetzung" value={rule.gate} />}
      {rule.result && <RuleField label="Rechtsfolge" value={rule.result} />}
      {outgoing.length > 0 && (
        <RuleField
          label="Führt zu"
          value={outgoing.map((e) => `${e.target} (${e.label})`).join('  ·  ')}
        />
      )}
    </div>
  )
}

function RechtsgraphPane() {
  const legal = useResource(getLegalGraph)
  const nodes = legal.data && Array.isArray(legal.data.nodes) ? legal.data.nodes : []
  const edges = legal.data && Array.isArray(legal.data.edges) ? legal.data.edges : []
  const sorted = [...nodes].sort((a, b) =>
    String(a.id).localeCompare(String(b.id), 'de', { numeric: true })
  )
  const graphErr = legal.data && legal.data.error

  return (
    <div className="panel" style={{ flex: 1 }}>
      <div className="panel-h">
        <span className="ph-t">Rechtsregeln zum Lieferantenwechsel</span>
        <span className="ph-m">
          {legal.loading ? 'lädt …'
            : legal.error || graphErr ? 'Fehler'
            : `${sorted.length} Regeln · ${edges.length} Verbindungen`}
        </span>
      </div>
      <div className="panel-b" style={{ flex: 1, overflow: 'auto' }}>
        {legal.loading ? (
          <Loading label="Rechtsregeln laden …" />
        ) : legal.error ? (
          <ErrorBox message={legal.error} onRetry={legal.reload} />
        ) : graphErr ? (
          <ErrorBox message={graphErr} onRetry={legal.reload} />
        ) : sorted.length === 0 ? (
          <Empty label="Keine Regeln vorhanden." />
        ) : (
          <div className="rgrid">
            {sorted.map((r) => <RuleCard key={r.id} rule={r} edges={edges} />)}
          </div>
        )}
      </div>
    </div>
  )
}

// ═══════════════════════ (3) Triangulations-Demo ══════════════════════════

const EMPTY_FORM = {
  malo_id: '50312478901',
  meter_number: '1ESY01234567',
  name: '',
  birthdate: '',
  zip: '80337',
  city: 'München',
}

// Sicherheitsstufe der Identifikation (interne A/B/C/REJECT) → Klartext + Ton.
const LEVEL_TONE = { A: 'good', B: 'info', C: 'warn', REJECT: 'bad' }
const LEVEL_TEXT = {
  A: 'Hohe Sicherheit',
  B: 'Mittlere Sicherheit',
  C: 'Niedrige Sicherheit',
  REJECT: 'Nicht identifiziert',
}

function buildInput(form) {
  const address =
    form.zip || form.city
      ? { zip: form.zip || undefined, city: form.city || undefined }
      : undefined
  return {
    malo_id: form.malo_id || undefined,
    meter_number: form.meter_number || undefined,
    name: form.name || undefined,
    birthdate: form.birthdate || undefined,
    address,
  }
}

function TriResultBox({ result }) {
  if (!result) return null
  const level = result.confidence_level || 'REJECT'
  const tone = LEVEL_TONE[level] || 'bad'
  const matched = Array.isArray(result.matched_fields) ? result.matched_fields : []
  // Score als Prozent statt 0..1-Dezimalzahl (lesbarer für Nicht-Techniker).
  const scorePct =
    typeof result.score === 'number' ? `${Math.round(result.score * 100)} %` : '—'

  return (
    <div
      style={{
        flex: '0 0 240px',
        border: '1px solid var(--line2)',
        background: 'var(--surface)',
        borderRadius: 'var(--r-s)',
        padding: 16,
        display: 'flex',
        flexDirection: 'column',
        gap: 10,
        alignSelf: 'flex-start',
      }}
    >
      <span className="eyebrow">Ergebnis</span>
      <span className={`chip ${tone}`} style={{ alignSelf: 'flex-start', fontWeight: 700, height: 28 }}>
        {LEVEL_TEXT[level] || level}
      </span>
      <div style={{ fontSize: 12.5, color: 'var(--ink2)' }}>
        Trefferquote <b className="mono">{scorePct}</b>
        {' · '}{matched.length} Felder abgeglichen
        {result.candidate_count != null && ` · ${result.candidate_count} Treffer${result.candidate_count === 1 ? '' : ''}`}
      </div>
      {result.recommended_action && (
        <div className="kv"><span className="kvl">Empfehlung</span><span className="kvv">{result.recommended_action}</span></div>
      )}
      {result.reasoning && (
        <div className="kv"><span className="kvl">Begründung</span><span className="kvv">{result.reasoning}</span></div>
      )}
      {matched.length > 0 && (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 5, fontSize: 11.5, color: 'var(--ink2)' }}>
          {matched.map((m, i) => (
            <div key={m.field || i} style={{ display: 'flex', justifyContent: 'space-between', gap: 8, alignItems: 'center' }}>
              <span>{fieldLabel(m.field)}</span>
              <span className={`chip ${m.ok ? 'good' : 'bad'} sm`}>
                {m.ok ? 'passt' : 'weicht ab'}
                {typeof m.similarity === 'number' ? ` · ${Math.round(m.similarity * 100)} %` : ''}
              </span>
            </div>
          ))}
        </div>
      )}
    </div>
  )
}

// Abgeglichene Feldnamen (interne Keys) → Klartext.
const FIELD_LABEL = {
  malo_id: 'Marktlokation (MaLo)',
  meter_number: 'Zähler-Nr.',
  name: 'Name',
  birthdate: 'Geburtsdatum',
  zip: 'PLZ',
  city: 'Ort',
  address: 'Adresse',
}
function fieldLabel(f) {
  if (!f) return '—'
  return FIELD_LABEL[f] || String(f).replace(/_/g, ' ')
}

function TriangulationPane() {
  const [form, setForm] = useState(EMPTY_FORM)
  const [result, setResult] = useState(null)
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)

  const onChange = (name) => (e) => {
    const value = e.target.value
    setForm((f) => ({ ...f, [name]: value }))
  }

  const onSubmit = async (e) => {
    e.preventDefault()
    setBusy(true)
    setError(null)
    try {
      const res = await triangulate(buildInput(form))
      setResult(res)
    } catch (err) {
      setError(err.message || String(err))
      setResult(null)
    } finally {
      setBusy(false)
    }
  }

  const onReset = () => {
    setForm(EMPTY_FORM)
    setResult(null)
    setError(null)
  }

  return (
    <div className="panel" style={{ flex: 1 }}>
      <div className="panel-h">
        <span className="ph-t">Identitäts-Abgleich (Demo)</span>
        <span className="ph-m">Kundendaten → Sicherheit der Identifikation</span>
      </div>
      <div className="panel-b" style={{ display: 'flex', gap: 26, flex: 1, overflow: 'auto' }}>
        <form className="form" style={{ flex: 1, maxWidth: 'none' }} onSubmit={onSubmit}>
          <div className="frow"><span className="fl">Marktlokation (MaLo)</span><input className="inp" value={form.malo_id} onChange={onChange('malo_id')} autoComplete="off" /></div>
          <div className="frow"><span className="fl">Zähler-Nr.</span><input className="inp" value={form.meter_number} onChange={onChange('meter_number')} autoComplete="off" /></div>
          <div className="frow"><span className="fl">Name</span><input className="inp" value={form.name} onChange={onChange('name')} placeholder="Vor- und Nachname" autoComplete="off" /></div>
          <div className="frow"><span className="fl">Geburtsdatum</span><input className="inp" value={form.birthdate} onChange={onChange('birthdate')} placeholder="JJJJ-MM-TT" autoComplete="off" /></div>
          <div className="frow"><span className="fl">PLZ</span><input className="inp" value={form.zip} onChange={onChange('zip')} placeholder="PLZ" autoComplete="off" /></div>
          <div className="frow"><span className="fl">Ort</span><input className="inp" value={form.city} onChange={onChange('city')} placeholder="Ort" autoComplete="off" /></div>
          <div style={{ display: 'flex', gap: 8, marginTop: 4 }}>
            <button className="btn primary" type="submit" disabled={busy}>
              {busy ? 'Prüfe …' : 'Identität prüfen'}
            </button>
            <button className="btn ghost" type="button" onClick={onReset} disabled={busy}>
              Zurücksetzen
            </button>
          </div>
          {error && (
            <div style={{ marginTop: 6 }}>
              <ErrorBox message={error} />
            </div>
          )}
        </form>

        {result ? (
          <TriResultBox result={result} />
        ) : (
          <div
            style={{
              flex: '0 0 240px',
              border: '1px dashed var(--line2)',
              borderRadius: 'var(--r-s)',
              padding: 16,
              alignSelf: 'flex-start',
              color: 'var(--ink3)',
              fontSize: 12.5,
              lineHeight: 1.5,
            }}
          >
            <span className="eyebrow">Ergebnis</span>
            <div style={{ marginTop: 8 }}>Kundendaten prüfen, um die Sicherheit der Identifikation und die abgeglichenen Felder zu sehen.</div>
          </div>
        )}
      </div>
    </div>
  )
}

// ════════════════════════════ (4) MaKo-Glossar ════════════════════════════

// LIVE-FIRST: Glossar kommt ausschliesslich aus GET /api/mako/glossary.
// Der Endpoint liefert ein dict { begriff: erklaerung } (oder eingepackt als
// { glossary: {...} }). KEIN hartcodiertes Mock-Glossar mehr — fehlt das
// MaKo-Modul, liefert das Backend 503 und wir zeigen sauber den Fehler.
async function loadGlossary() {
  const data = await fetchJson('/api/mako/glossary')
  const g =
    data && typeof data.glossary === 'object' && data.glossary
      ? data.glossary
      : data
  return g && typeof g === 'object' ? g : {}
}

function GlossarPane() {
  const gloss = useResource(loadGlossary)
  const entries =
    gloss.data && typeof gloss.data === 'object'
      ? Object.entries(gloss.data)
      : []

  return (
    <div className="panel" style={{ flex: 1 }}>
      <div className="panel-h">
        <span className="ph-t">Glossar · Marktkommunikation (MaKo) und Fachbegriffe erklärt</span>
        <span className="ph-m">
          {gloss.loading ? 'lädt …' : gloss.error ? 'Fehler' : `${entries.length} Begriffe`}
        </span>
      </div>
      <div
        className="panel-b"
        style={{
          flex: 1,
          overflow: 'auto',
          display: 'grid',
          gridTemplateColumns: '1fr 1fr',
          gap: '8px 26px',
          alignContent: 'start',
        }}
      >
        {gloss.loading ? (
          <Loading label="Glossar laden …" />
        ) : gloss.error ? (
          <ErrorBox message={gloss.error} onRetry={gloss.reload} />
        ) : entries.length === 0 ? (
          <Empty label="Kein Glossar verfügbar." />
        ) : (
          entries.map(([term, expl]) => (
            <div className="kv" key={term}>
              <span className="kvl" style={{ flex: '0 0 150px' }}>{term}</span>
              <span className="kvv">{typeof expl === 'string' ? expl : JSON.stringify(expl)}</span>
            </div>
          ))
        )}
      </div>
    </div>
  )
}

// ════════════════════════════ (5) Fixtures ════════════════════════════════

// LIVE-FIRST: Beispiel-Fälle werden aus den ECHTEN Cases (GET /api/cases)
// abgeleitet — alle Fälle mit case_id "CASE-…" (z. B. CASE-A/B/C). KEIN
// hartcodiertes Mock-Array mehr. Fehlt das Backend, zeigt der Pane den Fehler.
async function loadFixtures() {
  const data = await getCases()
  const list = Array.isArray(data)
    ? data
    : Array.isArray(data && data.cases)
      ? data.cases
      : []
  const fixtures = list
    .filter(
      (c) => typeof c.case_id === 'string' && c.case_id.toUpperCase().startsWith('CASE-')
    )
    .sort((a, b) =>
      String(a.case_id).localeCompare(String(b.case_id), 'de', { numeric: true })
    )
  return fixtures
}

function FixtureCard({ fx }) {
  return (
    <div className="rule" style={{ flex: 1 }}>
      <div className="rh">
        <span className="rt">{fx.case_title || fx.case_id}</span>
        <span className="rid">{fx.case_id}</span>
      </div>
      {fx.vnb_name && <RuleField label="Netzbetreiber" value={fx.vnb_name} />}
      {fx.malo_id && <RuleField label="Marktlokation (MaLo)" value={fx.malo_id} mono />}
      {(fx.goal || fx.statustext) && <RuleField label="Ziel" value={fx.goal || fx.statustext} />}
    </div>
  )
}

function FixturesPane() {
  const fx = useResource(loadFixtures)
  const list = Array.isArray(fx.data) ? fx.data : []

  if (fx.loading) {
    return (
      <div className="panel" style={{ flex: 1 }}>
        <div className="panel-b"><Loading label="Beispiel-Fälle laden …" /></div>
      </div>
    )
  }
  if (fx.error) {
    return (
      <div className="panel" style={{ flex: 1 }}>
        <div className="panel-b"><ErrorBox message={fx.error} onRetry={fx.reload} /></div>
      </div>
    )
  }
  if (list.length === 0) {
    return (
      <div className="panel" style={{ flex: 1 }}>
        <div className="panel-b"><Empty label="Keine Beispiel-Fälle verfügbar." /></div>
      </div>
    )
  }

  return (
    <div style={{ display: 'flex', gap: 12, flex: 1, minHeight: 0, flexWrap: 'wrap', alignContent: 'flex-start' }}>
      {list.map((f) => <FixtureCard key={f.case_id} fx={f} />)}
    </div>
  )
}

// ════════════════════════════════ Tab-Root ════════════════════════════════

const SUBTABS = [
  { id: 'stamm', label: 'Stammdaten' },
  { id: 'recht', label: 'Rechtsregeln' },
  { id: 'tri', label: 'Identitäts-Abgleich' },
  { id: 'glossar', label: 'Glossar' },
  { id: 'fixtures', label: 'Beispiel-Fälle' },
]

export default function SourcesTab() {
  const [sub, setSub] = useState('stamm')

  return (
    <div className="stage">
      <div className="pagehead">
        <div>
          <div className="eyebrow">Quellen &amp; Recht · Demo-Niveau, kein Rechtsrat</div>
          <h2>Quellen &amp; Recht</h2>
          <div className="sub">Marktpartner, Marktlokationen, Rechtsregeln und Identitäts-Abgleich</div>
        </div>
      </div>

      <div className="subnav">
        {SUBTABS.map((t) => (
          <button
            key={t.id}
            type="button"
            className={`subtab${sub === t.id ? ' on' : ''}`}
            onClick={() => setSub(t.id)}
          >
            {t.label}
          </button>
        ))}
      </div>

      <div className={`subpane${sub === 'stamm' ? ' on' : ''}`}>
        {sub === 'stamm' && <StammdatenPane />}
      </div>
      <div className={`subpane${sub === 'recht' ? ' on' : ''}`}>
        {sub === 'recht' && <RechtsgraphPane />}
      </div>
      <div className={`subpane${sub === 'tri' ? ' on' : ''}`}>
        {sub === 'tri' && <TriangulationPane />}
      </div>
      <div className={`subpane${sub === 'glossar' ? ' on' : ''}`}>
        {sub === 'glossar' && <GlossarPane />}
      </div>
      <div className={`subpane${sub === 'fixtures' ? ' on' : ''}`}>
        {sub === 'fixtures' && <FixturesPane />}
      </div>
    </div>
  )
}
