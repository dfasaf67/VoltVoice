import { chromium } from 'playwright'
// Frische Basis-Aufnahme der AKTUELLEN App, getaktet auf die METHODEN-REIHENFOLGE
// (docs/VIDEO_SCRIPT.md + backend/make_voiceover.py):
//   1) Basistraining  — Lernen-Tab, Stepper-Karte „aus 30 trainiert" -> Graph-Gewichte
//   2) Trainierte Strategie — Gesprächs-Strategie-Tab, Top-Züge/Erfolgsquoten
//   3) Agent ruft an — Live-Anruf abspielen, Graph wächst LIVE, 3D-Schwenk (HELD)
//   4) Lernt weiter — Lernen-Tab, Erfolgsquoten aktualisieren, Wachstums-Band
//   -> Substanz (Quellen & Recht / Akte) -> Outro (Board)
// Stilles Video (Audio = ElevenLabs-VO wird per ffmpeg gemuxt). App auf :5310.
const BASE = 'http://127.0.0.1:5310'
const RAW = '/home/janni/Projects/voice-agent/docs/video/raw'
const b = await chromium.launch({ executablePath: '/usr/bin/google-chrome-stable', args: ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--no-sandbox', '--autoplay-policy=no-user-gesture-required'] })
const ctx = await b.newContext({ viewport: { width: 1920, height: 1080 }, recordVideo: { dir: RAW, size: { width: 1920, height: 1080 } }, deviceScaleFactor: 1 })
const p = await ctx.newPage()
p.on('pageerror', e => console.log('PAGEERR', e.message))
const wait = ms => p.waitForTimeout(ms)
const clickAny = async (texts, timeout = 1800) => { for (const t of texts) { try { const el = p.getByRole('button', { name: new RegExp(t, 'i') }).first(); if (await el.count()) { await el.click({ timeout }); return t } } catch {} try { const el = p.locator(`text=${t}`).first(); if (await el.count()) { await el.click({ timeout }); return t } } catch {} } return null }
const goTab = async id => { await p.goto(`${BASE}/?tab=${id}`, { waitUntil: 'networkidle' }) }

// Beat 0 (0:00–0:10) — Hook: der Wechsel scheitert (Fehler am Bildschirm) -> Board
await goTab('faelle'); await wait(10000)

// Beat 1 (0:10–0:30) — STUFE 1 Basistraining: Lernen-Tab, „aus 30 trainiert" -> Graph-Gewichte
await goTab('lernen'); await wait(1500)
const trained = await clickAny(['Basistraining', 'aus 30', 'Grundprofil', 'Basis trainieren'])
console.log('base-train:', trained)
await wait(17000)                              // 30 Beispiele fließen zu Erfolgsquoten

// Beat 2 (0:30–0:48) — STUFE 2 Trainierte Strategie: Stepper -> Gesprächs-Strategie-Tab
const toStrat = await clickAny(['Zur trainierten Strategie', 'Trainierte Strategie', 'Zur Strategie'])
console.log('step->strategie:', toStrat)
if (!toStrat) await goTab('strategie')
await wait(1500)
await clickAny(['Abspielen'])                  // ein Pfad leuchtet auf dem trainierten Graphen
await wait(16000)

// Beat 3 (0:48–1:18) — STUFE 3 Agent ruft an (HELD): Live-Anruf, Graph wächst LIVE, 3D-Schwenk
const toLive = await clickAny(['Zum Live-Anruf', 'Live-Anruf starten', 'Zum Anruf'])
console.log('step->live:', toLive)
if (!toLive) await goTab('live')
await wait(1500)
const c = await clickAny(['Simulierten Anruf abspielen', 'Anruf abspielen', 'Abspielen'])
console.log('live-play:', c)
await wait(19000)                              // KI-Offenlegung -> Einwilligung -> ziffernweise, Graph wächst
await clickAny(['3D-Ansicht'])                 // Schwenk auf den 3D-„Brain"
await wait(10000)

// Beat 4 (1:18–1:32) — STUFE 4 Lernt weiter: Lernen-Tab, Erfolgsquoten aktualisieren, Wachstum
await goTab('lernen'); await wait(1500)
await clickAny(['Erfolgsquoten aktualisieren', 'aus Anrufen lernen', 'Jetzt aus Anrufen lernen'])
await wait(11000)                              // Wachstums-Band tickt hoch („gerade dazugelernt")

// Beat 5 (1:32–1:52) — Substanz: Quellen & Recht (Marktpartner, Identitäts-Abgleich, Rechtsgraph)
await goTab('quellen'); await wait(1500)
await wait(18500)

// Outro (1:52–2:00) — zurück aufs Board (mehrere Fälle „bestätigt")
await goTab('faelle'); await wait(8000)
await ctx.close()
await b.close()
console.log('RECORD DONE')
