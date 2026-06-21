// VoltVoice — Segment-Aufnahme (5 Clips, je grosszuegig ~30s, Stitch trimmt spaeter).
// Ein Browser-Context PRO Sektion (eigener recordVideo-Ordner -> eine Datei/Sektion).
// App :5310. Headless google-chrome-stable, swiftshader, stumm (TTS spielt im Browser,
// aber recordVideo nimmt KEINEN Ton auf — Audio wird spaeter gemuxt).
import pw from '/home/janni/.npm/_npx/e41f203b7505f1fb/node_modules/playwright/index.js'
const { chromium } = pw

const BASE = 'http://127.0.0.1:5310'
const SEGROOT = '/home/janni/Projects/voice-agent/docs/video/seg_raw'
const OUT = '/home/janni/Projects/voice-agent/docs/video/segments'

const ARGS = ['--no-sandbox', '--use-gl=angle', '--use-angle=swiftshader',
  '--enable-unsafe-swiftshader', '--autoplay-policy=no-user-gesture-required']

const browser = await chromium.launch({ executablePath: '/usr/bin/google-chrome-stable', args: ARGS })

// Eine Sektion = eigener Context (eigener Video-Ordner) -> genau eine .webm.
async function section(id, fn) {
  const dir = `${SEGROOT}/${id}`
  const ctx = await browser.newContext({
    viewport: { width: 1920, height: 1080 },
    recordVideo: { dir, size: { width: 1920, height: 1080 } },
    deviceScaleFactor: 1,
  })
  const p = await ctx.newPage()
  p.on('pageerror', e => console.log(`[${id}] PAGEERR`, e.message))
  const wait = ms => p.waitForTimeout(ms)
  const goTab = async (tab, step) => {
    const u = step ? `${BASE}/?tab=${tab}&step=${step}` : `${BASE}/?tab=${tab}`
    await p.goto(u, { waitUntil: 'networkidle' }).catch(() => {})
  }
  console.log(`[${id}] START`)
  try { await fn({ p, wait, goTab }) } catch (e) { console.log(`[${id}] ERR`, e.message) }
  await ctx.close() // schreibt das Video raus
  // Die einzige Datei im Ordner ist unser Clip -> nach segments/<id>.webm verschieben.
  const fs = await import('fs')
  const files = fs.readdirSync(dir).filter(f => f.endsWith('.webm'))
  if (files.length) {
    const src = `${dir}/${files[0]}`
    const dst = `${OUT}/${id}.webm`
    fs.copyFileSync(src, dst)
    console.log(`[${id}] -> ${dst} (${(fs.statSync(dst).size/1e6).toFixed(2)} MB)`)
  } else {
    console.log(`[${id}] NO VIDEO FILE`)
  }
}

// ── S1 — Startseite ─────────────────────────────────────────────────────────
await section('S1', async ({ wait, goTab }) => {
  await goTab('start')
  await wait(30000)
})

// ── S2 — FALLBEARBEITUNG-Live (Agent ↔ Agent), erste ~3 Agent-Turns ──────────
await section('S2', async ({ p, wait, goTab }) => {
  await goTab('faelle')
  await wait(2500)
  // Karte "Jonas Schmitt" oeffnen (kname). Exakte Karte, nicht der Such-Treffer.
  const card = p.locator('.kcard', { hasText: 'Jonas Schmitt' }).first()
  await card.click({ timeout: 8000 })
  await wait(1800)
  // Subnav: "3 · Live-Fallbearbeitung"
  await p.getByRole('button', { name: /Live-Fallbearbeitung/i }).first().click({ timeout: 8000 })
  await wait(2000)
  // Modus auf "Agent ↔ Agent"
  await p.getByRole('button', { name: /Agent ↔ Agent/i }).first().click({ timeout: 6000 }).catch(() => {})
  await wait(1000)
  // Starten
  const startBtn = p.getByRole('button', { name: /Agent-↔-Agent-Dialog starten/i }).first()
  await startBtn.click({ timeout: 8000 })
  // Erste ~3 Agent-Turns mitlaufen lassen (IVR -> Begruessung "im Auftrag der
  // Nomos Energie" -> KI-Offenlegung+Einwilligung -> Stammdaten ziffernweise).
  // Grosszuegig, TTS taktet die Turns; Transkript links + Graph rechts sichtbar.
  await wait(48000)
})

// ── S3 — LERNEN & STRATEGIE: Basis -> Muster -> Gesamtgraph (entzerrt) ───────
await section('S3', async ({ wait, goTab }) => {
  await goTab('lernstrat', 'basis')
  await wait(8000)
  await goTab('lernstrat', 'muster')
  await wait(11000)
  await goTab('lernstrat', 'graph')
  await wait(13000)
})

// ── S4 — QUELLEN & RECHT ─────────────────────────────────────────────────────
await section('S4', async ({ wait, goTab }) => {
  await goTab('quellen')
  await wait(30000)
})

// ── S5 — Schluss-Schwenk (Gesamtgraph) ───────────────────────────────────────
await section('S5', async ({ wait, goTab }) => {
  await goTab('lernstrat', 'graph')
  await wait(16000)
})

await browser.close()
console.log('ALL SEGMENTS DONE')
