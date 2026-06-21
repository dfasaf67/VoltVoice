import React, { useState, useEffect, useCallback, useRef } from 'react'
import {
  humanState, humanMove, humanOutcome, humanEinwand, outcomeTone,
} from '../lib/labels.js'

// ════════════════════════════════════════════════════════════════════════
// Tab "Lernen" — Klartext-Redesign (Frame 04)
//
// Der Lerngraph wächst PRO ANRUF: aus jedem echten Gespräch werden Muster
// extrahiert, geclustert, Knackpunkte erkannt — der Strategie-Graph wächst mit.
//
//   (1) pagehead: Korpus-Zähler ("aus N echten Gesprächen gelernt") + Buttons
//       - "Jetzt aus Anrufen lernen" -> POST /api/patterns/learn (ganzer Korpus)
//       - "Muster neu extrahieren"    -> POST /api/patterns/mine
//   (2) Wachstums-Band: Δ Cluster / Δ Knackpunkte / zuletzt gelernt
//   (3) Cluster-Grid (.lgrid/.lcard) -> Klick öffnet Detail-Popup (.scrim/.modal)
//   (4) Panel "Knackpunkte" (.kpt) + Panel "Gesprächs-Graph wächst" (.stagecard)
//
// Daten (fetch direkt, nicht in api.js):
//   GET  /api/patterns          -> { clusters, knackpunkte, counts, used_llm, llm_items }
//   GET  /api/patterns/staging  -> { proposed_states, knackpunkt_edges, note }
//   POST /api/patterns/learn    -> { ok, corpus_size, clusters, knackpunkte, new_states, learned_transcript_id }
//   POST /api/patterns/mine     -> Summary
//
// KLARTEXT: rohe IDs nie zeigen — humanMove / humanEinwand / humanOutcome /
// humanState überall. Robust: Loading / Empty / Error sauber, kein Crash.
// ════════════════════════════════════════════════════════════════════════

const KIND_LABEL = {
  einwand: 'Einwand-Muster',
  situation: 'Situations-Muster',
  move: 'Zug-Muster',
}
const KIND_TONE = {
  einwand: 'info',
  situation: 'warn',
  move: 'good',
}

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

// ── Handshake-Vertrag (Lernen → Live): ein Transkript im Live-Tab abspielen ──
// Setzt sessionStorage('vv_pending_sim_transcript', tid) und navigiert zum
// Live-Tab. LiveCallTab liest den Key beim Mount, schaltet in den Sim-Modus und
// laedt das Transkript (r.load) — der Nutzer drueckt dort selbst „abspielen".
function playTranscript(tid) {
  if (!tid) return
  try {
    sessionStorage.setItem('vv_pending_sim_transcript', String(tid))
  } catch { /* ignore */ }
  history.pushState({}, '', '?tab=live')
  window.dispatchEvent(new PopStateEvent('popstate'))
}

// Outcome-Verteilung als [{ id, label, tone, n }] (Keys via humanOutcome).
function distEntries(dist) {
  return Object.entries(dist || {}).map(([id, n]) => ({
    id,
    label: humanOutcome(id),
    tone: outcomeTone(id),
    n,
  }))
}

// ── Beispiel-Kachel (.ex) ────────────────────────────────────────────────
// Mit „Gespräch abspielen" (Handshake-Vertrag) je member_id (transcript_id),
// sofern eine transcript_id vorhanden ist.
function ExampleCard({ ex }) {
  return (
    <div className="ex">
      <div className="et" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 8 }}>
        <span>Gespräch {ex.transcript_id}</span>
        {ex.transcript_id && (
          <button
            className="btn sm"
            onClick={(e) => { e.stopPropagation(); playTranscript(ex.transcript_id) }}
            title="Dieses Gespräch im Live-Tab abspielen"
          >
            ▶ Gespräch abspielen
          </button>
        )}
      </div>
      <div className="eq">„{ex.snippet}“</div>
      {ex.was_wirkte && (
        <div style={{ fontStyle: 'normal', color: 'var(--ink2)', marginTop: 4 }}>
          — wirkte: {ex.was_wirkte}
        </div>
      )}
    </div>
  )
}

// ── Knackpunkt-Zeile (.kpt) ──────────────────────────────────────────────
function KnackRow({ k }) {
  const ex = (k.examples || [])[0]
  return (
    <div className="kpt">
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

// ── Staging-Karte: neuer Gesprächsschritt / Zug ──────────────────────────
function StateProposal({ item, decision, busy, onAccept, onReject }) {
  const verworfen = decision?.kind === 'verworfen'
  return (
    <div className="stagecard" style={{ opacity: verworfen ? 0.55 : 1 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <span className="eyebrow">Neuer Gesprächsschritt</span>
        <span className="chip sm">aus {item.support} Gesprächen</span>
      </div>
      <div style={{ fontSize: 13 }}>
        <b>{humanState(item.suggested_state_id)}</b>
        {' '}· Zug: {humanMove(item.suggested_move)}
      </div>
      {item.rationale && (
        <div style={{ fontSize: 12, color: 'var(--ink2)' }}>{item.rationale}</div>
      )}
      <StagingActions decision={decision} busy={busy} onAccept={onAccept} onReject={onReject} />
    </div>
  )
}

// ── Staging-Karte: Knackpunkt-Kante ──────────────────────────────────────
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
      {item.rationale && (
        <div style={{ fontSize: 12, color: 'var(--ink2)' }}>{item.rationale}</div>
      )}
      <StagingActions decision={decision} busy={busy} onAccept={onAccept} onReject={onReject} />
    </div>
  )
}

// ── Cluster-Detail-Popup (.scrim/.modal) ─────────────────────────────────
function ClusterModal({ cluster, onClose }) {
  if (!cluster) return null
  const dist = distEntries(cluster.outcome_dist)
  const memberIds = Array.isArray(cluster.member_ids) ? cluster.member_ids : []
  // Beispiele liefern bereits transcript_ids; die uebrigen member_ids ergaenzen,
  // damit JEDES Mitglied (transcript_id) abspielbar ist (ohne Doppelung).
  const exampleIds = new Set(
    (cluster.examples || []).map((ex) => ex && ex.transcript_id).filter(Boolean),
  )
  const extraMemberIds = memberIds.filter((id) => id && !exampleIds.has(id))
  let title = cluster.label
  if (cluster.kind === 'einwand') title = `Einwand: ${humanEinwand(cluster.dominant_einwand)}`
  else if (cluster.kind === 'move') title = `Zug: ${humanMove(cluster.dominant_move)}`
  return (
    <div className="scrim on" onClick={onClose}>
      <div className="modal" style={{ maxWidth: 560 }} onClick={(e) => e.stopPropagation()}>
        <div className="modal-h">
          <div>
            <div className="eyebrow">
              {KIND_LABEL[cluster.kind] || 'Muster'} · {cluster.count}× Gespräche
              {memberIds.length > 0 && ` · ${memberIds.length} Mitglieder`}
            </div>
            <div className="modal-t">{title}</div>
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
            <span className="eyebrow" style={{ marginTop: 6 }}>Beispiele</span>
            <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              {(cluster.examples || []).length === 0 ? (
                <div style={{ fontSize: 12, color: 'var(--ink3)' }}>keine Beispiele</div>
              ) : (
                (cluster.examples || []).map((ex, i) => <ExampleCard key={i} ex={ex} />)
              )}
            </div>
            {extraMemberIds.length > 0 && (
              <>
                <span className="eyebrow" style={{ marginTop: 6 }}>
                  Weitere Gespräche in diesem Muster ({extraMemberIds.length})
                </span>
                <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap' }}>
                  {extraMemberIds.map((id) => (
                    <button
                      key={id}
                      className="btn sm"
                      onClick={() => playTranscript(id)}
                      title="Dieses Gespräch im Live-Tab abspielen"
                    >
                      ▶ {id}
                    </button>
                  ))}
                </div>
              </>
            )}
          </div>
        </div>
      </div>
    </div>
  )
}

// ── Kompakte Muster-Zeile (.prow) — Klick öffnet das Cluster-Detail-Popup ──
// Ruhige, gleichmäßige Karte: Muster-Art als dezentes Eyebrow-Label oben,
// Titel prominent darunter, Häufigkeit als ruhige Zahl rechts — keine Chips.
function PatternRow({ cluster, onOpen }) {
  let title = cluster.label
  if (cluster.kind === 'einwand') title = `Einwand: ${humanEinwand(cluster.dominant_einwand)}`
  else if (cluster.kind === 'move') title = `Zug: ${humanMove(cluster.dominant_move)}`
  const tone = KIND_TONE[cluster.kind] || 'info'
  return (
    <div className="prow" onClick={onOpen} title="Details ansehen">
      <span className={`pr-dot ${tone}`} aria-hidden="true" />
      <div className="pr-body">
        <div className="pr-kind">{KIND_LABEL[cluster.kind] || 'Muster'}</div>
        <div className="pr-l">{title}</div>
      </div>
      <div className="pr-count"><b>{cluster.count}</b><span>×</span></div>
    </div>
  )
}

// ── Popup: ALLE gelernten Muster (volle Liste) ────────────────────────────
function AllClustersModal({ clusters, onClose, onOpen }) {
  return (
    <div className="scrim on" onClick={onClose}>
      <div className="modal" style={{ maxWidth: 600 }} onClick={(e) => e.stopPropagation()}>
        <div className="modal-h">
          <div>
            <div className="eyebrow">Gelernte Muster · {clusters.length}</div>
            <div className="modal-t">Alle Muster</div>
          </div>
          <button className="modal-x" onClick={onClose} aria-label="Schließen">✕</button>
        </div>
        <div className="modal-b" style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
          {clusters.map((cl) => (
            <PatternRow key={cl.cluster_id} cluster={cl} onOpen={() => onOpen(cl)} />
          ))}
        </div>
      </div>
    </div>
  )
}

// ── Popup: ALLE Knackpunkte (volle Liste mit Beispielen) ──────────────────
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
          {knackpunkte.map((k, i) => <KnackRow key={i} k={k} />)}
        </div>
      </div>
    </div>
  )
}

// ── Popup: Wachstums-Vorschläge (Staging) mit Annehmen/Verwerfen ──────────
function StagingModal({
  proposedStates, knackEdges, decisions, busyFor, onAccept, onReject, onClose,
}) {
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
                    key={key}
                    item={item}
                    decision={decisions[key]}
                    busy={busyFor(key)}
                    onAccept={() => onAccept(key, item, 'state')}
                    onReject={() => onReject(key, item, 'state')}
                  />
                )
              })}
              {knackEdges.map((item, i) => {
                const key = `edge:${item.cluster_id}:${i}`
                return (
                  <EdgeProposal
                    key={key}
                    item={item}
                    decision={decisions[key]}
                    busy={busyFor(key)}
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

// ── Haupt-Tab ─────────────────────────────────────────────────────────────
export default function LernenTab() {
  const [patterns, setPatterns] = useState(null)
  const [staging, setStaging] = useState(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(null) // 'learn' | 'mine' | 'train' | null
  const [decisions, setDecisions] = useState({})
  const [openCluster, setOpenCluster] = useState(null)
  // Detail-Popups der kompakten Übersicht: alle Muster / alle Knackpunkte / Staging.
  const [showAllClusters, setShowAllClusters] = useState(false)
  const [showAllKnack, setShowAllKnack] = useState(false)
  const [showStaging, setShowStaging] = useState(false)
  // Ergebnis des Re-Trains (POST /api/train): { edges_updated, calls_processed }.
  const [trainResult, setTrainResult] = useState(null)
  // Ergebnis des Basistrainings (POST /api/train-base): { edges_reset, demo_outcomes }.
  const [baseResult, setBaseResult] = useState(null)
  const [baseBusy, setBaseBusy] = useState(false)

  // Wachstums-Anzeige: Δ seit letztem Lern-/Mahl-Lauf + zuletzt gelernte IDs.
  const [growth, setGrowth] = useState(null) // { dClusters, dKnack, dCorpus }
  const prevRef = useRef({ clusters: null, knack: null, corpus: null })
  const [recentLearned, setRecentLearned] = useState([])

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

  // Beim Tab-Öffnen frisch laden + Baseline für Δ merken.
  useEffect(() => {
    load().then((p) => {
      if (p) {
        prevRef.current = {
          clusters: p?.counts?.clusters ?? 0,
          knack: p?.counts?.knackpunkte ?? (p?.knackpunkte?.length ?? 0),
          corpus: p?.counts?.transcripts ?? 0,
        }
      }
    })
  }, [load])

  // POST /api/patterns/learn — ohne Body = ganzen Korpus neu mahlen.
  const learn = useCallback(async () => {
    setBusy('learn')
    setError(null)
    const before = { ...prevRef.current }
    try {
      const res = await getJson('/api/patterns/learn', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      })
      if (res && res.ok === false) {
        throw new Error(res.error || 'Lernen fehlgeschlagen')
      }
      // Frisch laden, danach Δ gegen die alte Baseline berechnen.
      await load(true)
      const nowClusters = res?.clusters ?? 0
      const nowKnack = res?.knackpunkte ?? 0
      const nowCorpus = res?.corpus_size ?? 0
      setGrowth({
        dClusters: nowClusters - (before.clusters ?? nowClusters),
        dKnack: nowKnack - (before.knack ?? nowKnack),
        dCorpus: nowCorpus - (before.corpus ?? nowCorpus),
      })
      prevRef.current = { clusters: nowClusters, knack: nowKnack, corpus: nowCorpus }
      if (res?.learned_transcript_id) {
        setRecentLearned((prev) => [res.learned_transcript_id, ...prev].slice(0, 6))
      }
    } catch (e) {
      setError(e.message || String(e))
    } finally {
      setBusy(null)
    }
  }, [load])

  // POST /api/patterns/mine — voller Mining-Lauf (ohne neues Transkript).
  const mine = useCallback(async () => {
    setBusy('mine')
    setError(null)
    const before = { ...prevRef.current }
    try {
      await getJson('/api/patterns/mine', { method: 'POST' })
      const p = await load(true)
      const nowClusters = p?.counts?.clusters ?? 0
      const nowKnack = p?.counts?.knackpunkte ?? (p?.knackpunkte?.length ?? 0)
      const nowCorpus = p?.counts?.transcripts ?? 0
      setGrowth({
        dClusters: nowClusters - (before.clusters ?? nowClusters),
        dKnack: nowKnack - (before.knack ?? nowKnack),
        dCorpus: nowCorpus - (before.corpus ?? nowCorpus),
      })
      prevRef.current = { clusters: nowClusters, knack: nowKnack, corpus: nowCorpus }
    } catch (e) {
      setError(e.message || String(e))
    } finally {
      setBusy(null)
    }
  }, [load])

  // POST /api/train — Gewichte (alpha/beta) DIREKT aus den Outcomes neu berechnen.
  // Antwort-Vertrag: { ok, edges_updated, nodes_total, edges_total, calls_processed }.
  // Danach /api/patterns (+staging) neu laden, damit Counts/Muster aktuell sind.
  const retrain = useCallback(async () => {
    setBusy('train')
    setError(null)
    setTrainResult(null)
    try {
      const res = await getJson('/api/train', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      })
      if (!res || res.ok === false) {
        throw new Error((res && res.error) || 'Nachlernen fehlgeschlagen')
      }
      setTrainResult({
        edges_updated: res.edges_updated ?? 0,
        calls_processed: res.calls_processed ?? 0,
      })
      // Muster neu laden (Counts/Cluster spiegeln den aktuellen Stand).
      await load(true)
    } catch (e) {
      setError(e.message || String(e))
    } finally {
      setBusy(null)
    }
  }, [load])

  // POST /api/train-base — Basistraining (Stufe 1 des Steppers): Profil-Reset auf
  // neutrale Prior + nur die ~30 kuratierten Demo-Gespräche einlernen.
  // Antwort-Vertrag: { ok, edges_reset, demo_outcomes, edges_updated, ... }.
  const trainBase = useCallback(async () => {
    setBaseBusy(true)
    setError(null)
    setBaseResult(null)
    try {
      const res = await getJson('/api/train-base', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({}),
      })
      if (!res || res.ok === false) {
        throw new Error((res && res.error) || 'Basistraining fehlgeschlagen')
      }
      setBaseResult({
        edges_reset: res.edges_reset ?? 0,
        demo_outcomes: res.demo_outcomes ?? 0,
      })
      // Counts/Muster spiegeln den frisch trainierten Basisgraphen.
      await load(true)
    } catch (e) {
      setError(e.message || String(e))
    } finally {
      setBaseBusy(false)
    }
  }, [load])

  // [busyKey, action] — welcher Vorschlag gerade an den Server geht.
  const [decideBusy, setDecideBusy] = useState(null) // { key, action } | null

  // „Annehmen" → ECHT in den Graphen (POST /api/patterns/accept), dann neu laden.
  const accept = useCallback(async (key, item, kind) => {
    setDecideBusy({ key, action: 'accept' })
    setError(null)
    const body = kind === 'edge'
      ? {
        id: item.cluster_id,
        cluster_id: item.cluster_id,
        kind: 'edge',
        einwand_typ: item.einwand_typ,
        suggested_move: item.suggested_move,
        source_state: item.source_state || null,
        target_state: item.target_state || null,
        label: item.suggested_move,
      }
      : {
        id: item.suggested_state_id,
        cluster_id: item.cluster_id,
        kind: 'state',
        suggested_state_id: item.suggested_state_id,
        suggested_move: item.suggested_move,
        label: item.suggested_move,
      }
    try {
      const res = await getJson('/api/patterns/accept', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      if (!res || res.ok === false) {
        throw new Error((res && res.error) || 'Übernahme fehlgeschlagen')
      }
      const note = res.added_node && res.added_edge
        ? '+1 Schritt · +1 Verbindung'
        : res.added_node ? '+1 Schritt' : res.added_edge ? '+1 Verbindung' : 'übernommen'
      setDecisions((prev) => ({ ...prev, [key]: { kind: 'angenommen', note } }))
      // Staging + Muster frisch laden (Vorschlag ist serverseitig entfernt).
      await load(true)
    } catch (e) {
      setError(e.message || String(e))
    } finally {
      setDecideBusy(null)
    }
  }, [load])

  // „Verwerfen" → POST /api/patterns/reject, Vorschlag verschwindet.
  const reject = useCallback(async (key, item, kind) => {
    setDecideBusy({ key, action: 'reject' })
    setError(null)
    const body = {
      id: kind === 'edge' ? item.cluster_id : item.suggested_state_id,
      cluster_id: item.cluster_id,
      suggested_state_id: item.suggested_state_id || null,
      kind,
    }
    try {
      const res = await getJson('/api/patterns/reject', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      })
      if (!res || res.ok === false) {
        throw new Error((res && res.error) || 'Verwerfen fehlgeschlagen')
      }
      setDecisions((prev) => ({ ...prev, [key]: { kind: 'verworfen' } }))
      await load(true)
    } catch (e) {
      setError(e.message || String(e))
    } finally {
      setDecideBusy(null)
    }
  }, [load])

  const busyFor = useCallback((key) => (
    decideBusy && decideBusy.key === key ? decideBusy.action : null
  ), [decideBusy])

  const counts = patterns?.counts || {}
  const clusters = patterns?.clusters || []
  const knackpunkte = patterns?.knackpunkte || []
  const proposedStates = staging?.proposed_states || []
  const knackEdges = staging?.knackpunkt_edges || []
  const corpus = counts.transcripts || 0
  const stagingTotal = proposedStates.length + knackEdges.length

  // Erfolgsquoten: Outcome-Verteilung über ALLE Cluster aggregieren.
  // Umlaut-/Schreibvarianten derselben Quote (z. B. roh „bestätigt" vs. die
  // kuratierte ID „bestaetigt") kollabieren über einen normalisierten Schlüssel
  // (Diakritika weg, ae/oe/ue normalisiert) zu EINER ruhigen Zeile — kein
  // doppeltes „Bestätigt"/„BeStäTigt"-Rauschen. Das schönere humane Label und
  // der definierte Tone gewinnen (statt des roh-titleCase'ten Fallbacks).
  const normKey = (id) => String(id || '')
    .toLowerCase()
    .normalize('NFD').replace(/[̀-ͯ]/g, '')
    .replace(/ae/g, 'a').replace(/oe/g, 'o').replace(/ue/g, 'u')
  const aggByKey = {}
  for (const cl of clusters) {
    for (const [id, n] of Object.entries(cl.outcome_dist || {})) {
      const key = normKey(id)
      const tone = outcomeTone(id)
      const cur = aggByKey[key]
      if (!cur) {
        aggByKey[key] = { id, label: humanOutcome(id), tone, n: n || 0 }
      } else {
        cur.n += (n || 0)
        // Bekannten Tone/Label (von der kuratierten ID) bevorzugen.
        if (!cur.tone && tone) cur.tone = tone
      }
    }
  }
  const aggEntries = Object.values(aggByKey).sort((a, b) => b.n - a.n)
  const aggTotal = aggEntries.reduce((s, e) => s + e.n, 0)
  const aggMax = aggEntries.reduce((m, e) => Math.max(m, e.n), 0) || 1

  // Wie viele Muster-Zeilen passen links rein (Rest geht ins „… und N weitere"-Popup).
  const PATTERN_VISIBLE = 7
  const visibleClusters = clusters.slice(0, PATTERN_VISIBLE)
  const restClusters = clusters.length - visibleClusters.length
  const KNACK_VISIBLE = 4
  const visibleKnack = knackpunkte.slice(0, KNACK_VISIBLE)
  const restKnack = knackpunkte.length - visibleKnack.length

  return (
    <div className="stage">
      {/* ── Kopf-Zeile: Titel + Aktionen (kompakt, eine Reihe) ── */}
      {/* Der „So funktioniert es"-Stepper lebt jetzt auf der Startseite. ── */}
      <div className="pagehead" style={{ marginBottom: 12 }}>
        <div>
          <div className="eyebrow">Lernen · aus echten Gesprächen</div>
          <h2 style={{ fontSize: 20 }}>Die Strategie lernt mit jedem Anruf</h2>
        </div>
        <div className="hactions">
          {patterns?.used_llm
            ? <span className="chip good sm">{patterns.llm_items || 0} per KI ausgewertet</span>
            : <span className="chip sm">regelbasiert</span>}
          {baseResult && (
            <span className="chip good sm">
              Basis: {baseResult.edges_reset} Verbindungen · {baseResult.demo_outcomes} Demo
            </span>
          )}
          <button className="btn sm" onClick={trainBase} disabled={baseBusy || !!busy}>
            {baseBusy ? 'Basistraining …' : 'Basistraining'}
          </button>
          <button className="btn primary sm" onClick={learn} disabled={!!busy}>
            {busy === 'learn' ? 'Lerne …' : 'Jetzt aus Anrufen lernen'}
          </button>
          <button className="btn sm" onClick={retrain} disabled={!!busy}>
            {busy === 'train' ? 'Aktualisiere …' : 'Erfolgsquoten aktualisieren'}
          </button>
          <button className="btn sm" onClick={mine} disabled={!!busy}>
            {busy === 'mine' ? 'Werte aus …' : 'Muster neu auswerten'}
          </button>
        </div>
      </div>

      {error && (
        <div className="panel" style={{ marginBottom: 12, flex: 'none' }}>
          <div className="panel-b">
            <span className="chip bad sm">Fehler</span>
            <span style={{ marginLeft: 8, fontSize: 13 }}>{error}</span>
            <button className="btn sm" style={{ marginLeft: 12 }} onClick={() => load()}>Erneut</button>
          </div>
        </div>
      )}

      {loading ? (
        <div className="panel" style={{ flex: 'none' }}>
          <div className="panel-b" style={{ fontFamily: 'var(--mono)', fontSize: 12, color: 'var(--ink3)' }}>
            Lädt …
          </div>
        </div>
      ) : (
        // ── Kompakte 2-Spalten-Übersicht: füllt die Resthöhe, kein Scrollen ──
        <div className="learn-grid">
          {/* LINKS: Top-Muster (nur so viele wie reinpassen) ────────────── */}
          <div className="panel">
            <div className="panel-h">
              <span className="ph-t">Gelernte Muster</span>
              <span className="ph-m">{clusters.length} · Einwand / Situation / Zug</span>
            </div>
            <div className="panel-b">
              {clusters.length === 0 ? (
                <div style={{ fontSize: 13, color: 'var(--ink2)' }}>
                  {busy ? 'Auswertung läuft …' : 'Noch keine Muster. „Jetzt aus Anrufen lernen“ ausführen.'}
                </div>
              ) : (
                <>
                  {visibleClusters.map((cl) => (
                    <PatternRow key={cl.cluster_id} cluster={cl} onOpen={() => setOpenCluster(cl)} />
                  ))}
                  {restClusters > 0 && (
                    <button className="more-row" onClick={() => setShowAllClusters(true)}>
                      … und {restClusters} weitere Muster ansehen →
                    </button>
                  )}
                </>
              )}
            </div>
          </div>

          {/* RECHTS: Wachstum / Erfolgsquoten / Knackpunkte (kompakt) ────── */}
          <div className="panel">
            <div className="panel-h">
              <span className="ph-t">Wachstum & Erfolg</span>
              <span className="ph-m">
                {growth && (growth.dCorpus > 0 || growth.dClusters > 0 || growth.dKnack > 0)
                  ? 'gerade dazugelernt' : 'aus echten Gesprächen'}
              </span>
            </div>
            <div className="panel-b learn-right">
              {/* Statistik-Kacheln mit Δ-Wachstum — ruhige, klare Kennzahlen */}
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

              {/* Erfolgsquoten — ruhige horizontale Quoten-Balken statt Chip-Reihe */}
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
                          {aggTotal > 0 ? Math.round((n / aggTotal) * 100) : 0}<small>%</small>
                          <em>{n}</em>
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {/* Knackpunkte — ruhige Liste statt Chip-Wolke */}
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

              {/* Wachstums-Vorschläge: Zusammenfassung -> Staging-Popup */}
              <div className="lrfoot">
                <div className="subhead lrsec-h" style={{ margin: 0 }}>
                  <span>Gesprächs-Strategie wächst</span>
                  <button className="btn sm" disabled={stagingTotal === 0} onClick={() => setShowStaging(true)}>
                    {stagingTotal > 0
                      ? `${proposedStates.length} Schritte · ${knackEdges.length} Verbindungen prüfen`
                      : 'Keine Vorschläge'}
                  </button>
                </div>
                {recentLearned.length > 0 && (
                  <div style={{ fontSize: 11.5, color: 'var(--ink3)' }}>
                    zuletzt gelernt: {recentLearned.map((id) => `Gespräch ${id}`).join(' · ')}
                  </div>
                )}
              </div>
            </div>
          </div>
        </div>
      )}

      {/* ── Klick-Popups (alle Details) ── */}
      <ClusterModal cluster={openCluster} onClose={() => setOpenCluster(null)} />
      {showAllClusters && (
        <AllClustersModal
          clusters={clusters}
          onClose={() => setShowAllClusters(false)}
          onOpen={(cl) => { setShowAllClusters(false); setOpenCluster(cl) }}
        />
      )}
      {showAllKnack && (
        <AllKnackModal knackpunkte={knackpunkte} onClose={() => setShowAllKnack(false)} />
      )}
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
