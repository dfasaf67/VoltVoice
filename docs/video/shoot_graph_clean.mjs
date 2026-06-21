import pw from '/home/janni/.npm/_npx/e41f203b7505f1fb/node_modules/playwright/index.js'
const { chromium } = pw

const OUT = '/home/janni/Projects/voice-agent/docs/video/shots'
const BASE = 'http://127.0.0.1:5310'

const b = await chromium.launch({
  executablePath: '/usr/bin/google-chrome-stable',
  args: ['--no-sandbox', '--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader'],
})
const p = await b.newPage({ viewport: { width: 1600, height: 1000 }, deviceScaleFactor: 1.5 })
p.on('pageerror', e => console.log('PAGEERR:', e.message))

// (1) GESAMTGRAPH
await p.goto(`${BASE}/?tab=lernstrat&step=graph`, { waitUntil: 'networkidle' })
try { await p.waitForSelector('.app', { timeout: 8000 }) } catch {}
try { await p.waitForSelector('svg', { timeout: 8000 }) } catch {}
await p.waitForTimeout(3500)
await p.screenshot({ path: `${OUT}/graph_clean.png` })
console.log('shot graph_clean')

// (2) ERKANNTE MUSTER (Tabelle)
await p.goto(`${BASE}/?tab=lernstrat&step=muster`, { waitUntil: 'networkidle' })
try { await p.waitForSelector('.app', { timeout: 8000 }) } catch {}
try { await p.waitForSelector('table', { timeout: 8000 }) } catch {}
await p.waitForTimeout(2500)
await p.screenshot({ path: `${OUT}/muster.png` })
console.log('shot muster')

await b.close()
console.log('DONE')
