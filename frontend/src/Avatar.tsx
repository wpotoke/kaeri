import { useEffect, useState, type CSSProperties } from 'react'
import type { Emotion } from './api'

const FRAMES = { calm: 0, concern: 1, warm: 2, joy: 3, thoughtful: 4, blink: 5 }

function framePosition(frame: number) {
  return `${(frame % 3) * 50}% ${frame < 3 ? 0 : 100}%`
}

interface Props {
  emotion?: Emotion
  animated?: boolean
  energy?: number
  className?: string
}

export function Avatar({ emotion = 'calm', animated = false, energy = 0, className = '' }: Props) {
  const [blink, setBlink] = useState(false)
  useEffect(() => {
    if (!animated || emotion !== 'calm' || window.matchMedia('(prefers-reduced-motion: reduce)').matches) return
    let reopen = 0
    const timer = window.setInterval(() => {
      setBlink(true)
      reopen = window.setTimeout(() => setBlink(false), 135)
    }, 5300)
    return () => {
      window.clearTimeout(reopen)
      window.clearInterval(timer)
    }
  }, [animated, emotion])
  const shown = blink && emotion === 'calm' && energy < 0.02 ? 'blink' : emotion
  const style = {
    '--face': framePosition(FRAMES[shown]),
    '--mouth-face': framePosition(FRAMES[emotion === 'joy' || emotion === 'warm' ? 'joy' : 'concern']),
    '--mouth-alpha': Math.min(1, energy * 9),
  } as CSSProperties
  return <div
    className={`avatar ${animated ? 'avatar-animated' : ''} ${className}`}
    style={style}
    aria-hidden="true"
  >
    <div className="avatar-sheet" />
    {animated && <div className="avatar-mouth" />}
  </div>
}
