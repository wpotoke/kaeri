import { useCallback, useEffect, useRef, useState } from 'react'
import { api, errorText, type Emotion, type Turn } from './api'

export type VoicePhase =
  | 'idle' | 'connecting' | 'listening' | 'transcribing' | 'thinking' | 'synthesizing' | 'speaking' | 'error'

interface Run {
  controller: AbortController
  context: AudioContext
  stream?: MediaStream
  finishCapture?: () => void
}

function meter(analyser: AnalyserNode, values: Float32Array<ArrayBuffer>) {
  analyser.getFloatTimeDomainData(values)
  return Math.sqrt(values.reduce((sum, value) => sum + value * value, 0) / values.length)
}

function recordUtterance(run: Run, input: AnalyserNode, onLevel: (level: number) => void) {
  const signal = run.controller.signal
  return new Promise<Blob | null>((resolve, reject) => {
    const recorder = new MediaRecorder(run.stream!)
    const frames: BlobPart[] = []
    const values = new Float32Array(input.fftSize)
    let frame = 0
    let forced = false
    let spoke = false
    let latest = 0
    let painted = 0
    let strongFrames = 0
    const started = performance.now()
    const stop = () => {
      if (recorder.state !== 'inactive') recorder.stop()
    }
    const cleanup = () => {
      window.cancelAnimationFrame(frame)
      window.clearTimeout(deadline)
      signal.removeEventListener('abort', stop)
      run.finishCapture = undefined
      onLevel(0)
    }
    recorder.ondataavailable = ({ data }) => { if (data.size) frames.push(data) }
    recorder.onerror = () => {
      cleanup()
      reject(new Error('Не удалось записать реплику. Проверь микрофон.'))
    }
    recorder.onstop = () => {
      cleanup()
      const audio = new Blob(frames, { type: recorder.mimeType })
      resolve(!signal.aborted && (spoke || forced) && audio.size ? audio : null)
    }
    const tick = (at: number) => {
      const level = meter(input, values)
      if (at - painted > 60) {
        painted = at
        onLevel(level)
      }
      if (level > 0.022) {
        strongFrames++
        latest = at
        if (strongFrames >= 5) spoke = true
      } else {
        strongFrames = 0
      }
      if (spoke && at - latest > 900 && at - started > 600) stop()
      else frame = window.requestAnimationFrame(tick)
    }
    recorder.start()
    const deadline = window.setTimeout(stop, 25000)
    run.finishCapture = () => { forced = true; stop() }
    signal.addEventListener('abort', stop, { once: true })
    frame = window.requestAnimationFrame(tick)
  })
}

async function playAudio(run: Run, bytes: ArrayBuffer, onLevel: (level: number) => void) {
  const signal = run.controller.signal
  const clip = await run.context.decodeAudioData(bytes)
  if (signal.aborted) return
  const sound = run.context.createBufferSource()
  const analyser = run.context.createAnalyser()
  analyser.fftSize = 512
  sound.buffer = clip
  sound.connect(analyser)
  analyser.connect(run.context.destination)
  const values = new Float32Array(analyser.fftSize)
  let frame = 0
  let painted = 0
  await new Promise<void>((resolve) => {
    const stop = () => sound.stop()
    const tick = (at: number) => {
      if (at - painted > 45) {
        painted = at
        onLevel(meter(analyser, values))
      }
      frame = window.requestAnimationFrame(tick)
    }
    sound.onended = () => {
      signal.removeEventListener('abort', stop)
      window.cancelAnimationFrame(frame)
      sound.disconnect()
      analyser.disconnect()
      onLevel(0)
      resolve()
    }
    signal.addEventListener('abort', stop, { once: true })
    sound.start()
    frame = window.requestAnimationFrame(tick)
  })
}

export function useVoice(send: (text: string) => Promise<Turn | undefined>) {
  const active = useRef<Run | null>(null)
  const sendRef = useRef(send)
  sendRef.current = send
  const [phase, setPhase] = useState<VoicePhase>('idle')
  const [emotion, setEmotion] = useState<Emotion>('calm')
  const [energy, setEnergy] = useState(0)
  const [transcript, setTranscript] = useState('')
  const [spoken, setSpoken] = useState('')
  const [error, setError] = useState('')
  const [playingId, setPlayingId] = useState<string | null>(null)

  const release = useCallback(() => {
    const run = active.current
    active.current = null
    if (!run) return
    run.controller.abort()
    run.stream?.getTracks().forEach((track) => track.stop())
    void run.context.close().catch(() => {})
  }, [])

  const stop = useCallback(() => {
    release()
    setPhase('idle')
    setPlayingId(null)
    setEnergy(0)
    setError('')
  }, [release])
  useEffect(() => release, [release])

  function begin() {
    stop()
    setTranscript('')
    setSpoken('')
    const run = { controller: new AbortController(), context: new AudioContext() }
    active.current = run
    return run
  }

  function fail(error: unknown, run: Run | undefined) {
    if (run && active.current !== run) return
    release()
    setEnergy(0)
    setPlayingId(null)
    setError(errorText(error))
    setPhase('error')
  }

  async function speak(run: Run, turn: Turn) {
    const signal = run.controller.signal
    setPhase('synthesizing')
    setPlayingId(turn.id)
    let audio = api.speech(turn, 0, signal).then(
      (bytes) => ({ bytes }), (error: unknown) => ({ error }),
    )
    for (const [index, segment] of turn.segments.entries()) {
      const part = await audio
      if (signal.aborted) return
      if ('error' in part) throw part.error
      if (index + 1 < turn.segments.length) {
        audio = api.speech(turn, index + 1, signal).then(
          (bytes) => ({ bytes }), (error: unknown) => ({ error }),
        )
      }
      setPhase('speaking')
      setEmotion(segment.emotion)
      setSpoken(segment.text)
      await playAudio(run, part.bytes, (level) => { if (active.current === run) setEnergy(level) })
    }
    if (active.current === run) setPlayingId(null)
  }

  async function startCall() {
    let run: Run | undefined
    try {
      if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder !== 'function') {
        throw new Error('Для звонка нужен браузер с доступом к микрофону по HTTPS или на localhost.')
      }
      run = begin()
      const signal = run.controller.signal
      setPhase('connecting')
      await run.context.resume()
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true },
      }).catch(() => { throw new Error('Доступ к микрофону не получен. Разреши его в браузере.') })
      if (signal.aborted) {
        stream.getTracks().forEach((track) => track.stop())
        return
      }
      run.stream = stream
      const input = run.context.createAnalyser()
      input.fftSize = 512
      run.context.createMediaStreamSource(stream).connect(input)
      const current = run
      while (!signal.aborted) {
        setPhase('listening')
        setEmotion('calm')
        setSpoken('')
        stream.getAudioTracks().forEach((track) => { track.enabled = true })
        const blob = await recordUtterance(run, input, (level) => { if (active.current === current) setEnergy(level) })
        if (!blob || signal.aborted) continue
        stream.getAudioTracks().forEach((track) => { track.enabled = false })
        setPhase('transcribing')
        const text = await api.transcribe(blob, signal)
        if (signal.aborted) return
        setTranscript(text)
        setPhase('thinking')
        const turn = await sendRef.current(text)
        if (signal.aborted) return
        if (!turn || turn.status !== 'complete') throw new Error(turn?.error || 'Реплика сохранилась. Ответ можно повторить в чате.')
        await speak(run, turn)
      }
    } catch (error) {
      fail(error, run)
    }
  }

  async function play(turn: Turn) {
    let run: Run | undefined
    try {
      run = begin()
      await run.context.resume()
      if (run.controller.signal.aborted) return
      await speak(run, turn)
      if (active.current === run) stop()
    } catch (error) {
      fail(error, run)
    }
  }

  return { phase, emotion, energy, transcript, spoken, error, playingId, startCall, play, stop,
    finishPhrase: () => active.current?.finishCapture?.() }
}
