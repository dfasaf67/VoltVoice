// Zentraler API-Client. Base leer => Vite-Proxy (/api, /voice) auf Backend 8400.
const BASE = import.meta.env.VITE_API_BASE || ''

export async function api(path, opts = {}) {
  const res = await fetch(BASE + path, {
    headers: { 'Content-Type': 'application/json', ...(opts.headers || {}) },
    ...opts,
  })
  if (!res.ok) throw new Error(`${res.status} ${res.statusText} @ ${path}`)
  const ct = res.headers.get('content-type') || ''
  return ct.includes('application/json') ? res.json() : res.text()
}

// ── Health ──
export const getHealth = () => api('/api/health')

// ── Cases / Workflow ──
export const getCases = () => api('/api/cases')
export const getCase = (id) => api(`/api/cases/${id}`)
export const patchCase = (id, patch) => api(`/api/cases/${id}`, { method: 'PATCH', body: JSON.stringify(patch) })
export const dropCase = (id) => api(`/api/cases/${id}/drop`, { method: 'POST' })
export const setAutonomy = (id, level) => api(`/api/cases/${id}/autonomy`, { method: 'POST', body: JSON.stringify({ autonomy_level: level }) })

// ── Pipeline ──
export const runPipeline = () => api('/api/pipeline/run', { method: 'POST' })
export const getPipelineResults = () => api('/api/pipeline/results')
export const replayTranscript = (tid) => api(`/api/pipeline/replay/${tid}`, { method: 'POST' })
export const streamUrl = (tid) => `${BASE}/api/pipeline/stream/${tid}`
// Live-Schritt waehrend des echten Anrufs (Brain-Viz-Live): bewertet den
// Teil-Dialog und gibt den naechsten Strategie-Schritt + Kante zurueck.
export const liveStep = (body) => api('/api/pipeline/live_step', { method: 'POST', body: JSON.stringify(body) })

// ── Graphen ──
export const getStrategyGraph = () => api('/api/graph/strategy')
export const getLegalGraph = () => api('/api/graph/legal')
export const getPropagation = (tid) => api(`/api/graph/propagation/${tid}`)

// ── Quellen / Recht ──
export const getBdew = () => api('/api/sources/bdew')
export const getMalu = () => api('/api/sources/malu')
export const triangulate = (input) => api('/api/sources/triangulate', { method: 'POST', body: JSON.stringify(input) })

// ── ElevenLabs ──
export const getSignedUrl = () => api('/api/elevenlabs/signed-url')
