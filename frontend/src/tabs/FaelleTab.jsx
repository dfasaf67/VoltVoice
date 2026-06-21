import { useState, useEffect, useCallback, useMemo } from 'react'
import {
  api,
  getCases,
  getCase,
  patchCase,
  dropCase,
  setAutonomy,
  runPipeline,
} from '../lib/api.js'
import {
  humanType,
  humanOutcome,
  humanAction,
  humanMove,
  humanStatus,
  outcomeTone,
} from '../lib/labels.js'
import LiveCallSurface from './LiveCallSurface.jsx'

// ── Spalten (= CaseStatus aus models.py), Reihenfolge + Punktfarbe wie Clarity ──
// Titel kommen aus humanStatus(), damit die Board-Spalten exakt dieselbe
// Klartext-Beschriftung tragen wie überall sonst (kein zweites Vokabular).
const COLUMNS = [
  { id: 'neu', color: '#9DA09B' },
  { id: 'in_arbeit', color: '#2B7FEB' },
  { id: 'identifiziert', color: '#15A37A' },
  { id: 'bestaetigt', color: '#15A37A' },
  { id: 'human_review', color: '#E08A1E' },
  { id: 'abgebrochen', color: '#D8483F' },
]
// Fallback-Spalte für unbekannte/verworfene Status (drop landet hier)
const FALLBACK_COL = 'neu'

const STATUS_OPTIONS = [...COLUMNS.map((c) => c.id), 'dropped']

// Konfidenz-Stufe (A/B/C) → menschlicher Text + Badge-Farbklasse.
// A = hohe, B = mittlere, C = niedrige Sicherheit; REJECT = keine Identifikation.
const CONF_LEVEL = {
  A: { text: 'hohe Sicherheit', short: 'hoch', tone: 'good' },
  B: { text: 'mittlere Sicherheit', short: 'mittel', tone: 'warn' },
  C: { text: 'niedrige Sicherheit', short: 'niedrig', tone: 'bad' },
  REJECT: { text: 'nicht identifiziert', short: 'keine', tone: 'bad' },
}

// Autonomie-Stufen menschlich. Der Agent darf je Stufe mehr selbst entscheiden.
const AUTONOMY_LABEL = {
  0: 'Nur Vorschlag · Mensch entscheidet',
  1: 'Vorschlag mit Begründung',
  2: 'Halbautonom · greift selbst ein',
  3: 'Vollautonom',
}
const AUTONOMY_SHORT = {
  0: 'Mensch entscheidet',
  1: 'Vorschlag',
  2: 'Halbautonom',
  3: 'Vollautonom',
}

// Bewertungspunkte menschlich beschriften (interne dim-IDs → Klartext).
const SCORE_DIM_LABEL = {
  identifikations_konfidenz: 'Sicherheit der Identifikation',
  rechtsgrundlage_staerke: 'Stärke der Rechtsgrundlage',
  sachbearbeiter_kooperation: 'Kooperation der Gegenseite',
  eskalations_risiko: 'Eskalations-Risiko',
  einwilligung_erhalten: 'Einwilligung erhalten',
}

// ── Helfer ──
function caseTypeLabel(t) {
  return humanType(t) || 'Fall'
}

// Konfidenz-Stufe (A/B/C) aus dem Case ableiten.
function confidenceLevel(c) {
  const lvl =
    c?.triangulation?.confidence_level || c?.confidence_level || c?.confidence
  if (!lvl) return null
  const up = String(lvl).toUpperCase()
  if (['A', 'B', 'C'].includes(up)) return up
  if (up === 'REJECT') return 'REJECT'
  return null
}

// Kundenname robust: backend kann anreichern (customer_name / customer.name),
// sonst Fallback auf customer_id.
function customerName(c) {
  return c?.customer_name || c?.customer?.name || c?.customer_id || '–'
}

// Karten-Titel: bevorzugt Symptom/Title (Clarity-„kname"), sonst Kundenname.
function cardTitle(c) {
  return c?.case_title || c?.symptom || customerName(c)
}

// true, wenn mindestens eins der genannten Felder gefüllt ist.
function hasAny(obj, keys) {
  if (!obj) return false
  return keys.some((k) => {
    const v = obj[k]
    return v !== null && v !== undefined && String(v).trim() !== ''
  })
}

// Score-Dimensionswert robust auf 0..100 normieren (Backend liefert 0..1 ODER 0..100).
function dimPct(v) {
  const n = Number(v)
  if (!Number.isFinite(n)) return 0
  const pct = n <= 1 ? n * 100 : n
  return Math.max(0, Math.min(100, Math.round(pct)))
}

function dimColor(pct) {
  return pct >= 67 ? 'var(--good)' : pct >= 34 ? 'var(--warn)' : 'var(--bad)'
}

// ── Autonomie-Balken (4 Segmente) ──
function AutoLvl({ level }) {
  const lvl = Number(level ?? 0)
  return (
    <span className="auto" title={AUTONOMY_LABEL[lvl] || ''}>
      {AUTONOMY_SHORT[lvl] || 'Autonomie'}
      <span className="lvl">
        {[0, 1, 2, 3].map((i) => (
          <i key={i} className={i <= lvl ? 'on' : undefined} />
        ))}
      </span>
    </span>
  )
}

export default function FaelleTab() {
  const [cases, setCases] = useState([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [query, setQuery] = useState('')

  const [pipelineBusy, setPipelineBusy] = useState(false)
  const [pipelineNote, setPipelineNote] = useState(null)

  const [openId, setOpenId] = useState(null) // case_id im Modal
  const [detail, setDetail] = useState(null) // Vollobjekt (getCase)
  const [detailLoading, setDetailLoading] = useState(false)
  const [detailError, setDetailError] = useState(null)

  // ── Board laden ──
  const load = useCallback(async () => {
    setLoading(true)
    setError(null)
    try {
      const data = await getCases()
      const list = Array.isArray(data) ? data : data?.cases || []
      setCases(list)
    } catch (e) {
      setError(e.message || String(e))
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => {
    load()
  }, [load])

  // ── Detail laden, wenn ein Case geöffnet wird ──
  // WICHTIG: getCase(id) liefert eine ENVELOPE
  //   { case, projection, customer, counterpart, transcript, outcome, score,
  //     clearing:{...}, close_loop:{...} }.
  // Früher wurde nur `case` behalten (`full?.case || full`) — dadurch gingen
  // die reichen Live-Bündel clearing{} und close_loop{} verloren und das Modal
  // zeigte nur die flach im Case duplizierten Felder. Jetzt binden wir die
  // ganze Envelope und mergen den Case als Basis, damit alle Live-Felder
  // (Symptom/Ziel/Statustext + Diagnose/Vorgangsnr./korr. MaLo/Folgeaktion)
  // aus den echten Endpoint-Bündeln kommen.
  const loadDetail = useCallback(async (id) => {
    setDetailLoading(true)
    setDetailError(null)
    try {
      const full = await getCase(id)
      const baseCase = full?.case || full || {}
      const merged = {
        ...baseCase,
        ...full, // envelope-Felder (clearing, close_loop, outcome, score, …) gewinnen
        clearing: full?.clearing || null,
        close_loop: full?.close_loop || null,
        outcome: full?.outcome || baseCase.outcome || null,
        score: full?.score || baseCase.score || null,
      }
      setDetail(merged)
    } catch (e) {
      setDetailError(e.message || String(e))
    } finally {
      setDetailLoading(false)
    }
  }, [])

  function openCase(id) {
    setOpenId(id)
    setDetail(null)
    loadDetail(id)
  }

  function closeModal() {
    setOpenId(null)
    setDetail(null)
    setDetailError(null)
  }

  async function handleRunPipeline() {
    setPipelineBusy(true)
    setPipelineNote(null)
    try {
      await runPipeline()
      setPipelineNote('Bearbeitung gestartet.')
      await load()
    } catch (e) {
      setPipelineNote('Start fehlgeschlagen: ' + (e.message || String(e)))
    } finally {
      setPipelineBusy(false)
    }
  }

  // ── Suche (Title/Kunde/MaLo/VNB) ──
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return cases
    return cases.filter((c) => {
      const hay = [
        cardTitle(c),
        customerName(c),
        c?.vnb_name,
        c?.malo_id,
        c?.case_id,
        caseTypeLabel(c?.type),
      ]
        .filter(Boolean)
        .join(' ')
        .toLowerCase()
      return hay.includes(q)
    })
  }, [cases, query])

  // ── Board nach Status gruppieren ──
  const board = useMemo(() => {
    const groups = Object.fromEntries(COLUMNS.map((c) => [c.id, []]))
    for (const c of filtered) {
      const st = c?.status
      if (groups[st]) groups[st].push(c)
      else groups[FALLBACK_COL].push(c) // unbekannter/verworfener Status -> Neu
    }
    return groups
  }, [filtered])

  const reviewCount = cases.filter((c) => c?.status === 'human_review').length

  return (
    <div className="stage">
      <div className="pagehead">
        <div>
          <div className="eyebrow">Klärfälle · Lieferantenwechsel</div>
          <h2>Fälle</h2>
          <div className="sub">
            {loading
              ? 'Lade Klärfälle…'
              : `${cases.length} Klärfälle · ${reviewCount} warten auf manuelle Prüfung`}
          </div>
        </div>
        <div className="hactions">
          <div className="search">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
              <circle cx="11" cy="11" r="7" />
              <path d="M21 21l-4-4" />
            </svg>
            <input
              placeholder="Fall, MaLo, Netzbetreiber…"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
          </div>
          <button className="btn" onClick={load} disabled={loading}>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
              <path d="M21 12a9 9 0 1 1-3-6.7M21 4v5h-5" />
            </svg>
            Aktualisieren
          </button>
          <button className="btn primary" onClick={handleRunPipeline} disabled={pipelineBusy}>
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
              <path d="M5 3l14 9-14 9z" />
            </svg>
            {pipelineBusy ? 'Startet…' : 'Bearbeitung starten'}
          </button>
        </div>
      </div>

      {pipelineNote && (
        <div
          className="statusstrip"
          style={{
            marginBottom: 14,
            background: 'color-mix(in srgb,var(--info) 10%,#fff)',
            border: '1px solid color-mix(in srgb,var(--info) 28%,var(--line))',
            color: 'var(--info)',
          }}
        >
          {pipelineNote}
        </div>
      )}

      {error ? (
        <div className="panel" style={{ padding: 18, gap: 12 }}>
          <div
            className="statusstrip"
            style={{
              background: 'color-mix(in srgb,var(--bad) 9%,#fff)',
              border: '1px solid color-mix(in srgb,var(--bad) 30%,var(--line))',
              color: 'var(--bad)',
            }}
          >
            Fehler beim Laden: {error}
          </div>
          <div>
            <button className="btn sm" onClick={load}>
              Erneut versuchen
            </button>
          </div>
        </div>
      ) : loading ? (
        <div className="panel" style={{ padding: 18 }}>
          <span className="eyebrow">Lade Fälle…</span>
        </div>
      ) : cases.length === 0 ? (
        <div className="panel" style={{ padding: 18 }}>
          <span className="eyebrow">Keine Fälle vorhanden.</span>
        </div>
      ) : (
        <div className="board">
          {COLUMNS.map((col) => {
            const items = board[col.id] || []
            return (
              <div key={col.id} className="col">
                <div className="col-h">
                  <span className="cdot" style={{ background: col.color }} />
                  <span className="ct">{humanStatus(col.id)}</span>
                  <span className="cc">{items.length}</span>
                </div>
                <div className="col-list">
                  {items.map((c) => {
                    const lvl = confidenceLevel(c)
                    const conf = lvl ? CONF_LEVEL[lvl] : null
                    const won = c?.outcome?.won
                    return (
                      <div
                        key={c.case_id}
                        className="kcard"
                        role="button"
                        tabIndex={0}
                        onClick={() => openCase(c.case_id)}
                        onKeyDown={(e) => {
                          if (e.key === 'Enter' || e.key === ' ') {
                            e.preventDefault()
                            openCase(c.case_id)
                          }
                        }}
                      >
                        <div className="ktype">{caseTypeLabel(c.type)}</div>
                        <div className="kname">{cardTitle(c)}</div>
                        {Array.isArray(c.tags) && c.tags.length > 0 && (
                          <div
                            style={{
                              display: 'flex',
                              gap: 4,
                              flexWrap: 'wrap',
                              margin: '2px 0 2px',
                            }}
                          >
                            {c.tags.map((t) => (
                              <span key={t} className="chip sm">
                                {t}
                              </span>
                            ))}
                          </div>
                        )}
                        {c.vnb_name && (
                          <div className="kvnb">
                            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8">
                              <path d="M3 21h18M5 21V7l8-4v18M19 21V11l-6-4" />
                            </svg>
                            {c.vnb_name}
                          </div>
                        )}
                        {c.malo_id && <div className="kmalo">MaLo {c.malo_id}</div>}
                        <div className="kfoot">
                          <AutoLvl level={c.autonomy_level} />
                          {won ? (
                            <span className="chip good sm">geklärt</span>
                          ) : conf ? (
                            <span className={`chip ${conf.tone} sm`} title={conf.text}>
                              {conf.short}
                            </span>
                          ) : null}
                        </div>
                      </div>
                    )
                  })}
                </div>
              </div>
            )
          })}
        </div>
      )}

      {openId && (
        <CaseModal
          caseId={openId}
          detail={detail}
          loading={detailLoading}
          error={detailError}
          onClose={closeModal}
          onReloadDetail={() => loadDetail(openId)}
          onReloadBoard={load}
          onPatchLocal={(patch) =>
            setCases((prev) =>
              prev.map((c) => (c.case_id === openId ? { ...c, ...patch } : c))
            )
          }
        />
      )}
    </div>
  )
}

// ──────────────────────────── Modal ────────────────────────────

function CaseModal({
  caseId,
  detail,
  loading,
  error,
  onClose,
  onReloadDetail,
  onReloadBoard,
  onPatchLocal,
}) {
  const [status, setStatusState] = useState('')
  const [autonomy, setAutonomyState] = useState(0)

  const [saving, setSaving] = useState(false)
  const [busy, setBusy] = useState(null) // 'drop' | 'autonomy' | 'profile' | null
  const [actionError, setActionError] = useState(null)
  const [notice, setNotice] = useState(null)
  const [editStatus, setEditStatus] = useState(false)

  // ── Kopf-Subnav: DREI Schritte —
  //    1·Bearbeiten (editierbare Felder · Speichern via patchCase)
  //    2·Profil    (read-only Profil-Ansicht)
  //    3·Live-Fallbearbeitung
  const [step, setStep] = useState('edit') // 'edit' | 'profil' | 'live'

  // ── Editierbares Profil ── (Felder bearbeitbar, Speichern via patchCase)
  // Befuellt aus dem Detail; gespeichert wird ein flacher Patch.
  const [profile, setProfile] = useState({
    customer_name: '',
    symptom: '',
    goal: '',
    malo_id: '',
    notes: '',
  })

  // Ausklapp-Block „Nachfass-Mail" + Kopier-Rueckmeldung.
  const [mailOpen, setMailOpen] = useState(false)
  const [mailCopied, setMailCopied] = useState(false)

  // MaKo-Diagnose zum Fall (POST /api/mako/query). Robust: Fehler => still verbergen.
  const [mako, setMako] = useState(null)

  // Formularfelder aus dem geladenen Detail befüllen.
  useEffect(() => {
    if (!detail) return
    setStatusState(detail.status || '')
    setAutonomyState(Number(detail.autonomy_level ?? 0))
    const cl = detail.clearing || {}
    setProfile({
      customer_name: detail.customer_name || detail.customer?.name || '',
      symptom: cl.symptom ?? detail.symptom ?? '',
      goal: cl.goal ?? detail.goal ?? '',
      malo_id: cl.malo_id ?? detail.malo_id ?? '',
      notes: detail.notes ?? '',
    })
  }, [detail])

  // MaKo-Diagnose laden, sobald der Fall (mit Symptom) geöffnet ist.
  // Symptom bevorzugt aus clearing{}, sonst flach am Case; sonst nur per case_id.
  // Robust: jeder Fehler verbirgt den Block einfach (setMako(null)).
  useEffect(() => {
    if (!detail) {
      setMako(null)
      return
    }
    let alive = true
    const symptom = detail?.clearing?.symptom || detail?.symptom || ''
    if (!symptom && !caseId) {
      setMako(null)
      return
    }
    api('/api/mako/query', {
      method: 'POST',
      body: JSON.stringify({ symptom, case_id: caseId }),
    })
      .then((r) => {
        if (alive) setMako(r && typeof r === 'object' ? r : null)
      })
      .catch(() => {
        if (alive) setMako(null)
      })
    return () => {
      alive = false
    }
  }, [detail, caseId])

  // ESC schließt das Popup.
  useEffect(() => {
    function onKey(e) {
      if (e.key === 'Escape') onClose()
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [onClose])

  async function handleSaveStatus() {
    setSaving(true)
    setActionError(null)
    setNotice(null)
    onPatchLocal({ status })
    try {
      await patchCase(caseId, { status })
      setNotice('Status gespeichert.')
      setEditStatus(false)
      await onReloadDetail()
      await onReloadBoard()
    } catch (e) {
      setActionError('Speichern fehlgeschlagen: ' + (e.message || String(e)))
      await onReloadDetail()
      await onReloadBoard()
    } finally {
      setSaving(false)
    }
  }

  // Editiertes Profil speichern (flacher Patch via patchCase).
  async function handleSaveProfile() {
    setBusy('profile')
    setActionError(null)
    setNotice(null)
    const patch = {
      customer_name: profile.customer_name,
      symptom: profile.symptom,
      goal: profile.goal,
      malo_id: profile.malo_id,
      notes: profile.notes,
    }
    onPatchLocal(patch)
    try {
      await patchCase(caseId, patch)
      setNotice('Profil gespeichert.')
      await onReloadDetail()
      await onReloadBoard()
    } catch (e) {
      setActionError('Profil speichern fehlgeschlagen: ' + (e.message || String(e)))
      await onReloadDetail()
    } finally {
      setBusy(null)
    }
  }

  async function handleDrop() {
    setBusy('drop')
    setActionError(null)
    setNotice(null)
    onPatchLocal({ status: 'dropped' })
    try {
      await dropCase(caseId)
      await onReloadBoard()
      onClose()
    } catch (e) {
      setActionError('Verwerfen fehlgeschlagen: ' + (e.message || String(e)))
      await onReloadBoard()
    } finally {
      setBusy(null)
    }
  }

  async function handleSetAutonomy(level) {
    setBusy('autonomy')
    setActionError(null)
    setNotice(null)
    setAutonomyState(level)
    onPatchLocal({ autonomy_level: level })
    try {
      await setAutonomy(caseId, level)
      setNotice('Autonomie auf „' + (AUTONOMY_SHORT[level] || level) + '" gesetzt.')
      await onReloadDetail()
      await onReloadBoard()
    } catch (e) {
      setActionError('Autonomie setzen fehlgeschlagen: ' + (e.message || String(e)))
      await onReloadDetail()
    } finally {
      setBusy(null)
    }
  }

  const score = detail?.score
  const dims = score?.dims || []
  // Outcome bevorzugt aus der Envelope, close_loop{} liefert die Ergebnis-Extraktion.
  const outcome = detail?.outcome
  const closeLoop = detail?.close_loop || {}
  // Clearing-Kontext bevorzugt aus dem Live-Bündel clearing{}, sonst flache
  // (im Case duplizierte) Felder als Fallback.
  const clearing = detail?.clearing || {}
  const cl = {
    statustext: clearing.statustext ?? detail?.statustext,
    vnb_name: clearing.vnb_name ?? detail?.vnb_name,
    malo_id: clearing.malo_id ?? detail?.malo_id,
    lieferstelle: clearing.lieferstelle ?? detail?.lieferstelle,
    zaehlernummer: clearing.zaehlernummer ?? detail?.zaehlernummer,
    anmeldung_datum: clearing.anmeldung_datum ?? detail?.anmeldung_datum,
    lieferbeginn: clearing.lieferbeginn ?? detail?.lieferbeginn,
    symptom: clearing.symptom ?? detail?.symptom,
    goal: clearing.goal ?? detail?.goal,
  }
  // Gegenseite (Netzbetreiber-Partner) aus der Envelope.
  const counterpart = detail?.counterpart || {}
  // Nachfass-Mail (nur zeigen wenn vorhanden + mit Inhalt).
  const followupMail = detail?.followup_mail || null
  const hasMail =
    followupMail &&
    (String(followupMail.subject || '').trim() ||
      String(followupMail.body || '').trim())
  // Freies Gesprächsprotokoll aus der Ergebnis-Extraktion.
  const freie = closeLoop?.extracted?.freie
  // Move-Sequenz des Ergebnisses → Klartext-Kette via humanMove().
  const movePath = Array.isArray(outcome?.path) ? outcome.path.filter(Boolean) : []
  const autoLevel = Number(autonomy ?? 0)
  const detailLvl = detail ? confidenceLevel(detail) : null
  const detailConf = detailLvl ? CONF_LEVEL[detailLvl] : null
  const ocTone = outcome ? outcomeTone(outcome.outcome_class) : ''

  // Nachfass-Mail (Betreff + Text) in die Zwischenablage kopieren.
  async function handleCopyMail() {
    if (!followupMail) return
    const text = [
      followupMail.subject ? `Betreff: ${followupMail.subject}` : '',
      '',
      followupMail.body || '',
    ]
      .join('\n')
      .trim()
    try {
      await navigator.clipboard.writeText(text)
      setMailCopied(true)
      setTimeout(() => setMailCopied(false), 2000)
    } catch {
      setMailCopied(false)
    }
  }

  return (
    <div className="scrim on" onClick={onClose}>
      <div
        className="modal case-stage"
        onClick={(e) => e.stopPropagation()}
        role="dialog"
        aria-modal="true"
      >
        <div className="modal-h">
          <div>
            <div className="eyebrow">
              {detail ? caseTypeLabel(detail.type) : 'Fall'} · {caseId}
              {detail?.malo_id ? ` · MaLo ${detail.malo_id}` : ''}
            </div>
            <div className="modal-t">{detail ? cardTitle(detail) : 'Fall'}</div>
          </div>
          <button className="modal-x" onClick={onClose} aria-label="Schließen">
            ✕
          </button>
        </div>

        {/* ── Kopf-Subnav: Bearbeiten · Profil · Live-Fallbearbeitung ── */}
        <div className="case-sub">
          <div className="subnav" style={{ margin: 0 }}>
            <button
              className={'subtab' + (step === 'edit' ? ' on' : '')}
              onClick={() => setStep('edit')}
            >
              1 · Bearbeiten
            </button>
            <button
              className={'subtab' + (step === 'profil' ? ' on' : '')}
              onClick={() => setStep('profil')}
              disabled={!detail}
            >
              2 · Profil
            </button>
            <button
              className={'subtab' + (step === 'live' ? ' on' : '')}
              onClick={() => setStep('live')}
              disabled={!detail}
            >
              3 · Live-Fallbearbeitung
            </button>
          </div>
        </div>

        <div className="modal-b">
          {/* ── Schritt 3: Live-Fallbearbeitung ──
              LINKS: Steuerung/Transkript/Live-Bewertung (innen scrollbar im Overlay),
              RECHTS: der mitwachsende Graph. Beides liefert LiveCallSurface selbst. */}
          {step === 'live' ? (
            <div className="case-live">
              {detail ? (
                <LiveCallSurface case_id={caseId} mode="overlay" />
              ) : (
                <span className="eyebrow">Falldetails werden geladen…</span>
              )}
            </div>
          ) : (
          <div className="case-profile">
          {loading && <span className="eyebrow">Lade Falldetails…</span>}

          {error && (
            <div
              className="statusstrip"
              style={{
                background: 'color-mix(in srgb,var(--bad) 9%,#fff)',
                border: '1px solid color-mix(in srgb,var(--bad) 30%,var(--line))',
                color: 'var(--bad)',
              }}
            >
              Fehler beim Laden: {error}
            </div>
          )}

          {!loading && !error && detail && (
            <>
              {notice && (
                <div
                  className="statusstrip"
                  style={{
                    marginBottom: 14,
                    background: 'color-mix(in srgb,var(--good) 10%,#fff)',
                    border: '1px solid color-mix(in srgb,var(--good) 28%,var(--line))',
                    color: 'var(--good)',
                  }}
                >
                  {notice}
                </div>
              )}
              {actionError && (
                <div
                  className="statusstrip"
                  style={{
                    marginBottom: 14,
                    background: 'color-mix(in srgb,var(--bad) 9%,#fff)',
                    border: '1px solid color-mix(in srgb,var(--bad) 30%,var(--line))',
                    color: 'var(--bad)',
                  }}
                >
                  {actionError}
                </div>
              )}

              {/* Aktueller Status + Sicherheit der Identifikation als Klartext-Chips. */}
              <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 14 }}>
                <span className="chip sm">Status: {humanStatus(detail.status)}</span>
                {detailConf && (
                  <span className={`chip ${detailConf.tone} sm`}>
                    Identifikation: {detailConf.text}
                  </span>
                )}
              </div>

              {/* ── Schritt 1 · Bearbeiten: editierbare Felder, Speichern via patchCase ── */}
              {step === 'edit' && (
              <div className="msec" style={{ marginBottom: 18 }}>
                <span className="eyebrow">Profil bearbeiten</span>
                <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '10px 26px' }}>
                  <EditField
                    label="Kundenname"
                    value={profile.customer_name}
                    onChange={(v) => setProfile((p) => ({ ...p, customer_name: v }))}
                  />
                  <EditField
                    label="Marktlokation (MaLo)"
                    value={profile.malo_id}
                    mono
                    onChange={(v) => setProfile((p) => ({ ...p, malo_id: v }))}
                  />
                  <EditField
                    label="Problem"
                    value={profile.symptom}
                    onChange={(v) => setProfile((p) => ({ ...p, symptom: v }))}
                  />
                  <EditField
                    label="Ziel des Anrufs"
                    value={profile.goal}
                    onChange={(v) => setProfile((p) => ({ ...p, goal: v }))}
                  />
                </div>
                <EditField
                  label="Notiz"
                  value={profile.notes}
                  multiline
                  onChange={(v) => setProfile((p) => ({ ...p, notes: v }))}
                />
                <button
                  className="btn primary sm"
                  style={{ alignSelf: 'flex-start' }}
                  onClick={handleSaveProfile}
                  disabled={busy === 'profile'}
                >
                  {busy === 'profile' ? 'Speichert…' : 'Profil speichern'}
                </button>
              </div>
              )}

              {/* ── Schritt 2 · Profil: read-only Profil-Ansicht ── */}
              {step === 'profil' && (
              <>
              {/* ── Kundendaten (Stammsatz aus der Schnittstelle) ── */}
              {detail.customer && (
                <div className="msec" style={{ marginBottom: 18 }}>
                  <span className="eyebrow">Kundendaten</span>
                  <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: '0 26px' }}>
                    {detail.customer.name && <KV label="Name" value={detail.customer.name} />}
                    {detail.customer.birthdate && <KV label="Geburtsdatum" value={detail.customer.birthdate} />}
                    {detail.customer.address && (
                      <KV
                        label="Adresse"
                        value={[
                          [detail.customer.address.street, detail.customer.address.house_no].filter(Boolean).join(' '),
                          [detail.customer.address.zip, detail.customer.address.city].filter(Boolean).join(' '),
                        ].filter(Boolean).join(', ')}
                      />
                    )}
                    {detail.customer.malo_id && <KV label="Marktlokation (MaLo)" value={detail.customer.malo_id} mono />}
                    {detail.customer.meter_number && <KV label="Zählernummer" value={detail.customer.meter_number} mono />}
                    {detail.customer.contract_account && <KV label="Vertragskonto" value={detail.customer.contract_account} mono />}
                    {detail.customer.old_supplier_code && <KV label="Bisheriger Lieferant" value={detail.customer.old_supplier_code} mono />}
                    {detail.customer.new_supplier_code && <KV label="Neuer Lieferant" value={detail.customer.new_supplier_code} mono />}
                    {detail.customer.email && <KV label="E-Mail" value={detail.customer.email} />}
                    {detail.customer.phone && <KV label="Telefon" value={detail.customer.phone} />}
                    {detail.customer.vollmacht_form && (
                      <KV
                        label="Vollmacht"
                        value={`${detail.customer.vollmacht_form}${detail.customer.vollmacht_ref ? ' · ' + detail.customer.vollmacht_ref : ''}`}
                      />
                    )}
                  </div>
                </div>
              )}

              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 26 }}>
                {/* ── Klärungs-Kontext (Netzbetreiber) ── */}
                <div className="msec">
                  <span className="eyebrow">Klärungs-Kontext (Netzbetreiber)</span>
                  {cl.statustext && (
                    <div
                      className="statusstrip"
                      style={{
                        background: 'color-mix(in srgb,var(--warn) 11%,#fff)',
                        border: '1px solid color-mix(in srgb,var(--warn) 30%,var(--line))',
                        color: 'var(--warn-ink)',
                      }}
                    >
                      {cl.statustext}
                    </div>
                  )}
                  {cl.vnb_name && <KV label="Netzbetreiber" value={cl.vnb_name} />}
                  {cl.malo_id && <KV label="Marktlokation (MaLo)" value={cl.malo_id} mono />}
                  {cl.lieferstelle && (
                    <KV label="Lieferstelle" value={cl.lieferstelle} />
                  )}
                  {cl.zaehlernummer && (
                    <KV label="Zählernummer" value={cl.zaehlernummer} mono />
                  )}
                  {cl.anmeldung_datum && (
                    <KV label="Anmeldedatum" value={cl.anmeldung_datum} />
                  )}
                  {cl.lieferbeginn && (
                    <KV label="Lieferbeginn" value={cl.lieferbeginn} />
                  )}
                  {(counterpart.name || counterpart.bdew_code) && (
                    <KV
                      label="Gegenseite (Netzbetreiber-Partner)"
                      value={`${counterpart.name || '–'}${
                        counterpart.bdew_code ? ' · ' + counterpart.bdew_code : ''
                      }`}
                    />
                  )}
                  {cl.symptom && <KV label="Problem" value={cl.symptom} />}
                  {cl.goal && <KV label="Ziel des Anrufs" value={cl.goal} />}
                  {!hasAny(cl, [
                    'statustext',
                    'vnb_name',
                    'malo_id',
                    'lieferstelle',
                    'zaehlernummer',
                    'anmeldung_datum',
                    'lieferbeginn',
                    'symptom',
                    'goal',
                  ]) &&
                    !counterpart.name &&
                    !counterpart.bdew_code && (
                      <span className="eyebrow">Kein Klärungs-Kontext hinterlegt.</span>
                    )}

                  {/* ── Ergebnis-Extraktion aus dem Gespräch (close_loop{}) ── */}
                  {(hasAny(closeLoop, [
                    'diagnosis',
                    'next_step',
                    'plain_note',
                    'next_action',
                    'vorgangsnummer',
                    'corrected_malo',
                  ]) ||
                    (freie && String(freie).trim())) && (
                    <>
                      <span className="eyebrow" style={{ marginTop: 6 }}>
                        Ergebnis des Gesprächs
                      </span>
                      {closeLoop.next_action && closeLoop.next_action !== 'none' && (
                        <span className="chip info" style={{ alignSelf: 'flex-start' }}>
                          → {humanAction(closeLoop.next_action)}
                        </span>
                      )}
                      {closeLoop.diagnosis && (
                        <KV label="Diagnose" value={closeLoop.diagnosis} />
                      )}
                      {closeLoop.next_step && (
                        <KV label="Nächster Schritt" value={closeLoop.next_step} />
                      )}
                      {closeLoop.vorgangsnummer && (
                        <KV label="Vorgangsnummer" value={closeLoop.vorgangsnummer} mono />
                      )}
                      {closeLoop.corrected_malo && (
                        <KV label="Korrigierte MaLo" value={closeLoop.corrected_malo} mono />
                      )}
                      {closeLoop.plain_note && (
                        <KV label="Notiz" value={closeLoop.plain_note} />
                      )}
                      {freie && String(freie).trim() && (
                        <KV label="Gesprächsprotokoll (frei)" value={freie} />
                      )}
                    </>
                  )}
                </div>

                {/* ── Bewertungs-Dimensionen + Ergebnis ── */}
                <div className="msec">
                  <span className="eyebrow">Bewertung des Falls</span>
                  {dims.length === 0 ? (
                    <span className="eyebrow">Noch nicht bewertet.</span>
                  ) : (
                    <div className="dims">
                      {dims.map((d) => {
                        const pct = dimPct(d.score)
                        return (
                          <div className="dim" key={d.dim} title={d.reasoning || ''}>
                            <div className="dl">
                              <span>{SCORE_DIM_LABEL[d.dim] || d.dim}</span>
                              <span className="dv">{pct}%</span>
                            </div>
                            <div className="dbar">
                              <i style={{ width: `${pct}%`, background: dimColor(pct) }} />
                            </div>
                          </div>
                        )
                      })}
                    </div>
                  )}

                  <span className="eyebrow" style={{ marginTop: 6 }}>
                    Ergebnis
                  </span>
                  {!outcome ? (
                    <span className="eyebrow">Noch kein Ergebnis.</span>
                  ) : (
                    <>
                      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                        <span className={`chip ${ocTone || (outcome.won ? 'good' : 'bad')}`}>
                          {humanOutcome(outcome.outcome_class) || '–'}
                        </span>
                        <span className={`chip ${outcome.won ? 'good' : ''}`}>
                          {outcome.won ? 'geklärt' : 'noch offen'}
                        </span>
                        {outcome.next_action && outcome.next_action !== 'none' && (
                          <span className="chip info">
                            → {humanAction(outcome.next_action)}
                          </span>
                        )}
                      </div>
                      {/* Detail-Felder (Diagnose/Folgeaktion/Vorgangsnr./korr. MaLo)
                          rendern jetzt aus dem close_loop{}-Bündel im linken Block. */}
                      {outcome.summary && (
                        <KV label="Zusammenfassung" value={outcome.summary} />
                      )}
                      {/* Move-Sequenz des Ergebnisses als kompakte Klartext-Kette. */}
                      {movePath.length > 0 && (
                        <KV
                          label="Gesprächsverlauf"
                          value={movePath.map((m) => humanMove(m)).join(' → ')}
                        />
                      )}
                    </>
                  )}

                  {/* ── Nachfass-Mail (ausklappbar) — nur wenn vorhanden ── */}
                  {hasMail && (
                    <>
                      <button
                        className="btn sm"
                        style={{ alignSelf: 'flex-start', marginTop: 6 }}
                        onClick={() => setMailOpen((v) => !v)}
                      >
                        {mailOpen ? '▾ Nachfass-Mail' : '▸ Nachfass-Mail'}
                      </button>
                      {mailOpen && (
                        <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
                          {followupMail.subject && (
                            <KV label="Betreff" value={followupMail.subject} />
                          )}
                          {followupMail.body && (
                            <pre
                              style={{
                                whiteSpace: 'pre-wrap',
                                wordBreak: 'break-word',
                                margin: 0,
                                padding: '10px 12px',
                                background: 'var(--surface-2, #f5f5f4)',
                                border: '1px solid var(--line)',
                                borderRadius: 8,
                                font: 'inherit',
                                fontSize: 13,
                                lineHeight: 1.5,
                              }}
                            >
                              {followupMail.body}
                            </pre>
                          )}
                          <button
                            className="btn sm"
                            style={{ alignSelf: 'flex-start' }}
                            onClick={handleCopyMail}
                          >
                            {mailCopied ? 'Kopiert ✓' : 'Kopieren'}
                          </button>
                        </div>
                      )}
                    </>
                  )}

                  {/* ── MaKo-Diagnose zum Fall (POST /api/mako/query) ── */}
                  {mako &&
                    (mako.likely_diagnosis ||
                      (Array.isArray(mako.next_steps) && mako.next_steps.length > 0) ||
                      (Array.isArray(mako.talking_points) &&
                        mako.talking_points.length > 0)) && (
                      <>
                        <span className="eyebrow" style={{ marginTop: 6 }}>
                          Marktkommunikation (MaKo) · Diagnose
                        </span>
                        {mako.likely_diagnosis && (
                          <KV label="Wahrscheinliche Ursache" value={mako.likely_diagnosis} />
                        )}
                        {Array.isArray(mako.next_steps) && mako.next_steps.length > 0 && (
                          <div className="kv">
                            <span className="kvl">Nächste Schritte</span>
                            <span className="kvv">
                              <ul style={{ margin: 0, paddingLeft: 18 }}>
                                {mako.next_steps.map((s, i) => (
                                  <li key={i}>{s}</li>
                                ))}
                              </ul>
                            </span>
                          </div>
                        )}
                        {Array.isArray(mako.talking_points) &&
                          mako.talking_points.length > 0 && (
                            <div className="kv">
                              <span className="kvl">Gesprächs-Bausteine</span>
                              <span className="kvv">
                                <ul style={{ margin: 0, paddingLeft: 18 }}>
                                  {mako.talking_points.map((s, i) => (
                                    <li key={i}>{s}</li>
                                  ))}
                                </ul>
                              </span>
                            </div>
                          )}
                      </>
                    )}

                  {/* ── Status-Inline-Edit (für „Status ändern") ── */}
                  {editStatus && (
                    <>
                      <span className="eyebrow" style={{ marginTop: 6 }}>
                        Status ändern
                      </span>
                      <div style={{ display: 'flex', gap: 6, alignItems: 'center', flexWrap: 'wrap' }}>
                        <select
                          className="sel"
                          value={status}
                          onChange={(e) => setStatusState(e.target.value)}
                        >
                          {STATUS_OPTIONS.map((s) => (
                            <option key={s} value={s}>
                              {humanStatus(s)}
                            </option>
                          ))}
                        </select>
                        <button
                          className="btn primary sm"
                          onClick={handleSaveStatus}
                          disabled={saving}
                        >
                          {saving ? 'Speichert…' : 'Speichern'}
                        </button>
                        <button className="btn sm" onClick={() => setEditStatus(false)}>
                          Abbrechen
                        </button>
                      </div>
                    </>
                  )}

                  {/* ── Autonomie-Stufe setzen ── */}
                  <span className="eyebrow" style={{ marginTop: 6 }}>
                    Wie selbstständig darf der Agent handeln?
                  </span>
                  <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' }}>
                    {[0, 1, 2, 3].map((lvl) => (
                      <button
                        key={lvl}
                        className={`btn sm${autoLevel === lvl ? ' primary' : ''}`}
                        disabled={busy === 'autonomy'}
                        onClick={() => handleSetAutonomy(lvl)}
                        title={AUTONOMY_LABEL[lvl]}
                      >
                        {AUTONOMY_SHORT[lvl]}
                      </button>
                    ))}
                  </div>
                </div>
              </div>
              </>
              )}
            </>
          )}
          </div>
          )}
        </div>

        <div className="modal-foot">
          <span className="auto" style={{ fontSize: 11 }} title={AUTONOMY_LABEL[autoLevel] || ''}>
            Autonomie&ensp;
            <span className="lvl">
              {[0, 1, 2, 3].map((i) => (
                <i key={i} className={i <= autoLevel ? 'on' : undefined} />
              ))}
            </span>
            &ensp;{AUTONOMY_SHORT[autoLevel] || ''}
          </span>
          <div className="sp" style={{ flex: 1 }} />
          <button
            className="btn danger sm"
            onClick={handleDrop}
            disabled={busy === 'drop' || detail?.status === 'dropped'}
          >
            {busy === 'drop' ? 'Verwirft…' : 'Verwerfen'}
          </button>
          {step === 'profil' && (
            <button
              className="btn sm"
              onClick={() => setEditStatus((v) => !v)}
              disabled={!detail}
            >
              Status ändern
            </button>
          )}
          {/* ── Schritt-Navigation: Bearbeiten ‹›  Profil ‹›  Live ── */}
          {step === 'edit' && (
            <button
              className="btn primary sm"
              onClick={() => setStep('profil')}
              disabled={!detail}
            >
              <svg viewBox="0 0 24 24" fill="currentColor">
                <path d="M8 5v14l11-7z" />
              </svg>
              weiter zum Profil →
            </button>
          )}
          {step === 'profil' && (
            <>
              <button className="btn sm" onClick={() => setStep('edit')}>
                ‹ Bearbeiten
              </button>
              <button
                className="btn primary sm"
                onClick={() => setStep('live')}
                disabled={!detail}
              >
                <svg viewBox="0 0 24 24" fill="currentColor">
                  <path d="M8 5v14l11-7z" />
                </svg>
                Live-Fallbearbeitung →
              </button>
            </>
          )}
          {step === 'live' && (
            <button className="btn sm" onClick={() => setStep('profil')}>
              ‹ Zurück zum Profil
            </button>
          )}
        </div>
      </div>
    </div>
  )
}

// Editierbares Feld im Clarity-.kv-Stil (Input ODER Textarea bei multiline).
function EditField({ label, value, onChange, mono = false, multiline = false }) {
  const inputStyle = {
    width: '100%',
    font: 'inherit',
    fontSize: 13,
    fontFamily: mono ? 'var(--mono)' : 'inherit',
    padding: '7px 10px',
    borderRadius: 8,
    border: '1px solid var(--line2)',
    background: 'var(--surface)',
    color: 'var(--ink)',
  }
  return (
    <div className="kv" style={multiline ? { flexDirection: 'column', gap: 5 } : undefined}>
      <span className="kvl">{label}</span>
      <span className="kvv">
        {multiline ? (
          <textarea
            rows={2}
            value={value || ''}
            onChange={(e) => onChange(e.target.value)}
            style={{ ...inputStyle, resize: 'vertical', lineHeight: 1.45 }}
          />
        ) : (
          <input
            value={value || ''}
            onChange={(e) => onChange(e.target.value)}
            style={inputStyle}
          />
        )}
      </span>
    </div>
  )
}

// Label/Wert-Paar im Clarity-.kv-Stil.
function KV({ label, value, mono = false }) {
  return (
    <div className="kv">
      <span className="kvl">{label}</span>
      <span className={mono ? 'kvv mono' : 'kvv'}>{value}</span>
    </div>
  )
}
