// useSpeechRecognition — Browser-eigene Spracherkennung (Web Speech API) für den
// A2M-Modus (Mensch ↔ Agent). KEINE Backend-Infra: nutzt webkitSpeechRecognition /
// SpeechRecognition direkt im Browser (Chrome/Edge), lang='de-DE', interimResults.
//
// VERTRAG:
//   const sr = useSpeechRecognition({ lang, onFinal })
//   sr.supported    : boolean — gibt es SpeechRecognition UND ist der Kontext sicher?
//   sr.reason       : string|null — warum NICHT unterstützt (für die UI-Meldung).
//   sr.listening    : boolean — hört gerade zu.
//   sr.interim      : string — laufender (noch nicht finaler) Erkennungstext.
//   sr.start()      : Zuhören starten (no-op wenn nicht unterstützt / schon aktiv).
//   sr.stop()       : Zuhören stoppen (sauber, kein onFinal-Nachschlag erzwungen).
//   sr.abort()      : hart abbrechen (für Reset/Unmount).
//
// onFinal(text) wird bei jedem FINALEN Erkennungsergebnis mit dem getrimmten Text
// gerufen — der Aufrufer gibt ihn dann an advance(text) (= getipptes Senden).
//
// DEFENSIV: Kein SpeechRecognition (Firefox o.ä.) ODER unsicherer Kontext
// (kein HTTPS/localhost, window.isSecureContext false) → supported=false + reason.
// Nie crashen; Tippen bleibt voller Fallback.
import { useCallback, useEffect, useRef, useState } from 'react'

function detectSupport() {
  if (typeof window === 'undefined') return { ok: false, reason: 'Kein Browser-Kontext.' }
  const Rec = window.SpeechRecognition || window.webkitSpeechRecognition
  if (!Rec) {
    return {
      ok: false,
      reason: 'Mikrofon-Spracherkennung braucht Chrome oder Edge — in diesem Browser nicht verfügbar. Bitte tippen.',
    }
  }
  // Secure-Context-Guard: getUserMedia/SpeechRecognition brauchen HTTPS oder localhost.
  if (typeof window.isSecureContext === 'boolean' && !window.isSecureContext) {
    return {
      ok: false,
      reason: 'Mikrofon braucht Chrome + HTTPS — über die HTTPS-Adresse öffnen (oder localhost); oder tippen.',
    }
  }
  return { ok: true, reason: null, Rec }
}

export function useSpeechRecognition({ lang = 'de-DE', onFinal } = {}) {
  const support = useRef(null)
  if (support.current == null) support.current = detectSupport()
  const supported = support.current.ok
  const reason = support.current.reason

  const [listening, setListening] = useState(false)
  const [interim, setInterim] = useState('')

  const recRef = useRef(null)
  const onFinalRef = useRef(onFinal)
  onFinalRef.current = onFinal
  // Wenn der Nutzer bewusst gestoppt hat: onend NICHT als „Unfall" neu starten.
  const wantStopRef = useRef(false)

  // Recognition-Instanz lazy bauen (nur wenn unterstützt).
  const ensureRec = useCallback(() => {
    if (!supported) return null
    if (recRef.current) return recRef.current
    try {
      const Rec = support.current.Rec
      const rec = new Rec()
      rec.lang = lang
      rec.interimResults = true
      // FIX #5 (Freisprech-Loop): continuous=true, damit die Erkennung nach einem
      // Satz NICHT von selbst endet, sondern weiterhoert — der Loop laeuft fluessig
      // ohne erneuten Klick. Beendet wird ausschliesslich ueber das wantStop-Gate
      // (bewusster Stop/Abort) bzw. waehrend der Agent spricht (Barge-in-Logik im UI).
      rec.continuous = true
      rec.maxAlternatives = 1

      rec.onresult = (ev) => {
        let interimText = ''
        for (let i = ev.resultIndex; i < ev.results.length; i++) {
          const res = ev.results[i]
          const txt = (res[0] && res[0].transcript) || ''
          if (res.isFinal) {
            const finalText = txt.trim()
            setInterim('')
            if (finalText) { try { onFinalRef.current && onFinalRef.current(finalText) } catch (_) {} }
          } else {
            interimText += txt
          }
        }
        if (interimText) setInterim(interimText)
      }
      rec.onerror = () => { /* no-aborted: einfach beenden, kein Crash */ setInterim('') }
      rec.onend = () => {
        setInterim('')
        // FIX #5: continuous-Erkennung endet im Browser trotzdem gelegentlich von
        // selbst (Stille-Timeout). Solange der Nutzer NICHT bewusst gestoppt hat
        // (wantStop-Gate), nahtlos neu starten → durchgehendes Zuhoeren ohne Klick.
        if (!wantStopRef.current) {
          try {
            rec.start()
            return // listening bleibt true — kein Flackern
          } catch (_) {
            // start() wirft, wenn noch nicht endgueltig beendet → als beendet werten.
          }
        }
        setListening(false)
      }
      recRef.current = rec
      return rec
    } catch (_) {
      return null
    }
  }, [supported, lang])

  const start = useCallback(() => {
    if (!supported) return
    const rec = ensureRec()
    if (!rec) return
    wantStopRef.current = false
    try {
      rec.start()
      setListening(true)
    } catch (_) {
      // start() wirft, wenn schon aktiv — dann ignorieren (bleibt listening).
    }
  }, [supported, ensureRec])

  const stop = useCallback(() => {
    wantStopRef.current = true
    const rec = recRef.current
    if (rec) { try { rec.stop() } catch (_) {} }
    setListening(false)
  }, [])

  const abort = useCallback(() => {
    wantStopRef.current = true
    const rec = recRef.current
    if (rec) { try { rec.abort() } catch (_) {} }
    setListening(false)
    setInterim('')
  }, [])

  // Unmount: hart abbrechen, keine hängende Erkennung.
  useEffect(() => {
    return () => {
      const rec = recRef.current
      if (rec) { try { rec.abort() } catch (_) {} }
      recRef.current = null
    }
  }, [])

  return { supported, reason, listening, interim, start, stop, abort }
}
