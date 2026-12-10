export type Emotion = 'calm' | 'concern' | 'warm' | 'joy' | 'thoughtful' | 'upset'
export type Channel = 'text' | 'voice'
export type Topic = 'city' | 'study' | 'audio' | 'everyday'
export type Provider = 'nvidia' | 'openai' | 'anthropic' | 'gemini' | 'openrouter' | 'local'
export type StyleAction =
  | 'initiative_more' | 'initiative_less' | 'shorter' | 'longer'
  | 'topic_more' | 'topic_less' | 'reset'

export interface Segment { text: string; emotion: Emotion }
export interface Article {
  id: string
  title: string
  description: string
  url: string
  source: string
  published_at: string
}
export interface Turn {
  id: string
  text: string
  channel: Channel
  status: 'pending' | 'failed' | 'complete'
  created_at: string
  waiting_until?: string | null
  segments: Segment[]
  news: Article | null
  error: string | null
}
export interface TurnInput {
  id: string
  text: string
  channel: Channel
  news_id?: string
}
export interface Episode {
  id: number
  at: string
  key: string
  title: string
  body: string
}
export interface PreferenceChange {
  id: number
  at: string
  label: string
  reason: string
  before: number | null
  after: number | null
}
export interface MoodChange {
  id: number
  at: string
  before: number
  after: number
  origin: 'life' | 'conversation' | 'time'
  reason: string
}
export interface Character {
  name: string
  age: number
  city: string
  study: string
  bio: string
  traits: string
  details?: Record<string, string>
  habits: string[]
  friends: { name: string; about: string }[]
}
export interface State {
  character: Character
  mood: {
    level: number
    label: string
    emotion: Emotion
    last_change: MoodChange | null
    history: MoodChange[]
  }
  reaction: { emotion: Emotion; expires_at: string } | null
  preferences: Record<Topic | 'initiative' | 'brevity', number>
  topics: Record<Topic, string>
  preference_history: PreferenceChange[]
  episodes: Episode[]
  facts: { key: string; text: string }[]
  turns: Turn[]
  providers: { id: Provider; name: string; model: string; configured: boolean }[]
  provider: Provider
  voice_enabled: boolean
  voice_tts: { provider: 'voicestudio' | 'supertonic'; model: string }
}

async function check(response: Response) {
  if (response.ok) return response
  const body: { detail?: unknown } = await response.json().catch(() => ({}))
  throw new Error(typeof body.detail === 'string' ? body.detail : 'Сервер сейчас недоступен. Попробуй ещё раз.')
}

async function json<T>(path: string, method: 'GET' | 'POST' = 'GET', body?: unknown): Promise<T> {
  const response = await check(await fetch(path, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  }))
  return response.json()
}

export const api = {
  state: () => json<State>('/api/state'),
  send: (body: TurnInput) => json<State>('/api/turns', 'POST', body),
  preferences: (action: StyleAction, topic?: Topic) => json<State>('/api/preferences', 'POST', { action, topic }),
  provider: (provider: Provider) => json<State>('/api/provider', 'POST', { provider }),
  transcribe: async (blob: Blob, signal: AbortSignal) => {
    const body = new FormData()
    body.set('audio', blob, 'utterance')
    const response = await check(await fetch('/api/voice/transcribe', { method: 'POST', body, signal }))
    const result: { text: string } = await response.json()
    return result.text
  },
  speech: async (turn: Turn, signal: AbortSignal) => {
    const response = await check(await fetch(`/api/turns/${turn.id}/speech/all`, { signal }))
    return response.arrayBuffer()
  },
}

const time = new Intl.DateTimeFormat('ru-RU', { hour: '2-digit', minute: '2-digit', timeZone: 'Europe/Moscow' })
const date = new Intl.DateTimeFormat('ru-RU', { day: 'numeric', month: 'long', timeZone: 'Europe/Moscow' })
export const clock = (at: string) => time.format(new Date(at))
export const day = (at: string) => date.format(new Date(at))
export const errorText = (error: unknown) =>
  error instanceof Error && error.name !== 'TypeError'
    ? error.message
    : 'Связь с сервером прервалась. Попробуй ещё раз.'
