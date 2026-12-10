import type { CSSProperties } from 'react'
import type { Emotion } from './api'

const FRAMES: Record<Emotion, number> = { calm: 0, concern: 1, warm: 2, joy: 3, thoughtful: 4, upset: 5 }
const EXPRESSIONS = ['concern', 'warm', 'joy', 'thoughtful', 'upset'] as const

export const EMOTION_LABELS: Record<Emotion, string> = {
  calm: 'Спокойна', concern: 'Сочувствует', warm: 'Говорит тепло', joy: 'Радуется',
  thoughtful: 'Задумалась', upset: 'Расстроена',
}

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
  const portraitFrame = animated ? FRAMES.calm : FRAMES[emotion]
  const speechFrame = emotion === 'warm' ? FRAMES.joy : FRAMES.concern
  const mouthOpacity = emotion === 'joy' ? 0 : Math.min(0.7, Math.max(0, energy - 0.025) * 6)
  return <div
    className={`avatar ${className}`}
    data-emotion={emotion}
    aria-hidden="true"
  >
    <div className="avatar-sheet" style={{ backgroundPosition: framePosition(portraitFrame) }} />
    {animated && <>
      {EXPRESSIONS.map((expression) => <div
        key={expression} className="avatar-expression"
        data-active={expression === emotion}
        style={{ backgroundPosition: framePosition(FRAMES[expression]) }}
      />)}
      <div className="avatar-mouth" style={{
        backgroundPosition: framePosition(speechFrame),
        '--mouth-alpha': mouthOpacity,
      } as CSSProperties} />
    </>}
  </div>
}
