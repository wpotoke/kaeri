import { useEffect, useRef, useState, type FormEvent, type ReactNode } from 'react'
import {
  ArrowUp, AudioLines, BookOpen, Check, ChevronRight, CircleStop, ExternalLink, GraduationCap,
  MessageCircle, Mic, Newspaper, Phone, PhoneOff, SlidersHorizontal, Volume2, X,
} from 'lucide-react'
import { Avatar } from './Avatar'
import { CharacterRail, Diary, NewsPanel, Preferences } from './Panels'
import {
  api, clock, day, errorText,
  type Article, type Channel, type Emotion, type State, type Turn, type TurnInput,
} from './api'
import { useVoice, type VoicePhase } from './useVoice'

const TABS = [
  { id: 'chat', label: 'Переписка', mobile: 'Чат', icon: MessageCircle },
  { id: 'diary', label: 'Дневник', mobile: 'Дневник', icon: BookOpen },
  { id: 'news', label: 'Новости Москвы', mobile: 'Новости', icon: Newspaper },
  { id: 'settings', label: 'Настройки', mobile: 'Настройки', icon: SlidersHorizontal },
] as const
type Tab = typeof TABS[number]['id']
const VOICE_LABELS: Record<VoicePhase, string> = {
  idle: 'Голосовой звонок', connecting: 'Подключаю микрофон…', listening: 'Кэри слушает',
  transcribing: 'Распознаю речь…', thinking: 'Кэри думает…', synthesizing: 'Готовлю голос…',
  speaking: 'Кэри говорит', error: 'Связь прервалась',
}

function Dots() {
  return <span className="dots" aria-hidden="true"><i /><i /><i /></span>
}

function CallDialog({ voice, onClose }: { voice: ReturnType<typeof useVoice>; onClose: () => void }) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const dialog = ref.current
    dialog?.showModal()
    return () => { dialog?.close() }
  }, [])
  const emotion = voice.phase === 'thinking' || voice.phase === 'transcribing' ? 'thoughtful' : voice.emotion
  return <dialog className="call-dialog" ref={ref} aria-labelledby="call-title"
    onCancel={(event) => { event.preventDefault(); onClose() }}>
    <div className="call-top"><span><Phone size={15} /> Голосовой звонок</span>
      <button className="icon-button" aria-label="Закрыть звонок" onClick={onClose}><X size={19} /></button></div>
    <Avatar emotion={emotion} energy={voice.phase === 'speaking' ? voice.energy : 0} animated className="call-avatar" />
    <h2 id="call-title">Кэри</h2>
    <p className="call-state" role="status">{voice.phase === 'listening' ? <Mic size={16} /> : <AudioLines size={17} />}{VOICE_LABELS[voice.phase]}</p>
    <div className="call-copy">
      {voice.error
        ? <p className="inline-error" role="alert">{voice.error}</p>
        : voice.spoken
          ? <p>{voice.spoken}</p>
          : voice.transcript
            ? <p className="muted">Ты: {voice.transcript}</p>
            : <p className="muted">Скажи фразу и сделай паузу.</p>}
    </div>
    <div className="call-actions">
      {voice.phase === 'listening' && <button className="button button-subtle" onClick={voice.finishPhrase}>Закончить фразу</button>}
      {voice.phase === 'error' && <button className="button button-subtle" onClick={() => void voice.startCall()}>Ещё раз</button>}
      <button className="button button-endcall" onClick={onClose}><PhoneOff size={17} /> Завершить</button>
    </div>
  </dialog>
}

function Incoming({ children, emotion = 'calm', time, kind }: {
  children: ReactNode; emotion?: Emotion; time: string; kind?: string
}) {
  return <div className="incoming">
    <Avatar emotion={emotion} className="message-avatar" />
    <div className="incoming-stack">
      <div className="message-meta"><strong>Кэри</strong>{kind && <span className="message-kind">{kind}</span>}
        <time dateTime={time}>{clock(time)}</time></div>
      <div className="bubble received">{children}</div>
    </div>
  </div>
}

function NewsReference({ article }: { article: Article }) {
  return <a className="news-reference" href={article.url} target="_blank" rel="noreferrer">
    <Newspaper size={17} /><span><small>{article.source}</small><strong>{article.title}</strong></span>
    <ExternalLink size={14} />
  </a>
}

function Turns({ turn, mayRetry, onRetry, voiceEnabled, voice }: {
  turn: Turn; mayRetry: boolean; onRetry: () => void; voiceEnabled: boolean; voice: ReturnType<typeof useVoice>
}) {
  return <>
    <div className="outgoing">
      {turn.news && <NewsReference article={turn.news} />}
      <div className="bubble sent">
        {turn.channel === 'voice' && <Mic size={15} aria-label="Из голосового звонка" />}
        <p>{turn.text}</p>
      </div>
      <div className="outgoing-time"><time dateTime={turn.created_at}>{clock(turn.created_at)}</time>
        {turn.status !== 'pending' && <Check size={14} aria-hidden="true" />}</div>
    </div>
    {turn.status === 'pending' && <div className="typing" role="status"><Dots /> Кэри думает…</div>}
    {turn.status === 'failed' && <div className="turn-error" role="alert">
      <span>{turn.error}</span>{mayRetry && <button className="text-button" onClick={onRetry}>Повторить</button>}
    </div>}
    {turn.status === 'complete' && <Incoming time={turn.created_at} emotion={turn.segments.at(-1)?.emotion}>
      {turn.segments.map((part, index) => <p key={index}>{part.text}</p>)}
      {voiceEnabled && <button className="reply-voice" aria-label={voice.playingId === turn.id ? 'Остановить озвучку' : 'Озвучить ответ'}
        onClick={() => voice.playingId === turn.id ? voice.stop() : void voice.play(turn)}>
        {voice.playingId === turn.id ? <CircleStop size={16} /> : <Volume2 size={16} />}
        {voice.playingId === turn.id ? 'Остановить' : 'Озвучить'}
      </button>}
    </Incoming>}
  </>
}

export default function App() {
  const [tab, setTab] = useState<Tab>('chat')
  const [state, setState] = useState<State | null>(null)
  const [draft, setDraft] = useState('')
  const [article, setArticle] = useState<Article | null>(null)
  const [call, setCall] = useState(false)
  const [pending, setPending] = useState<Turn | null>(null)
  const [retry, setRetry] = useState<TurnInput | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [briefEmotion, setBriefEmotion] = useState<Emotion | null>(null)
  const loadingRef = useRef(false)
  const mutation = useRef(false)
  const revision = useRef(0)
  const reactionTimer = useRef<number | null>(null)
  const scroll = useRef<HTMLDivElement>(null)
  const compose = useRef<HTMLTextAreaElement>(null)
  const lastState = useRef<State | null>(null)

  function apply(next: State) {
    lastState.current = next
    setState(next)
  }

  async function refresh() {
    if (mutation.current || loadingRef.current) return
    loadingRef.current = true
    const observed = revision.current
    try {
      const next = await api.state()
      if (observed === revision.current) apply(next)
    } catch (failure) {
      if (!lastState.current) setError(errorText(failure))
    } finally {
      loadingRef.current = false
    }
  }

  useEffect(() => {
    void refresh()
    const loop = window.setInterval(() => {
      if (!document.hidden) void refresh()
    }, 14000)
    const onVisible = () => { if (!document.hidden) void refresh() }
    document.addEventListener('visibilitychange', onVisible)
    window.addEventListener('focus', onVisible)
    return () => {
      window.clearInterval(loop)
      if (reactionTimer.current) window.clearTimeout(reactionTimer.current)
      document.removeEventListener('visibilitychange', onVisible)
      window.removeEventListener('focus', onVisible)
    }
  }, [])

  function showReaction(turn: Turn) {
    if (reactionTimer.current) window.clearTimeout(reactionTimer.current)
    const emotions = turn.segments.map((part) => part.emotion)
    const next = (index: number) => {
      setBriefEmotion(emotions[index] ?? null)
      if (index < emotions.length) reactionTimer.current = window.setTimeout(
        () => next(index + 1), index === emotions.length - 1 ? 4300 : 1550,
      )
    }
    next(0)
  }

  async function send(input: TurnInput, linkedArticle?: Article | null) {
    if (mutation.current || !lastState.current) return
    mutation.current = true
    revision.current++
    setError('')
    setRetry(null)
    setPending({
      id: input.id, channel: input.channel, text: input.text, news: linkedArticle ?? null,
      created_at: new Date().toISOString(), status: 'pending', segments: [], error: null,
    })
    try {
      const next = await api.send(input)
      apply(next)
      const turn = next.turns.find((item) => item.id === input.id)
      if (turn?.status === 'complete' && input.channel === 'text') showReaction(turn)
      return turn
    } catch (failure) {
      setRetry(input)
      setError(errorText(failure))
    } finally {
      setPending(null)
      mutation.current = false
    }
  }

  const voice = useVoice((text) => send({ id: crypto.randomUUID(), text, channel: 'voice' }))
  const latest = state?.turns.at(-1)
  const isPending = Boolean(pending || state?.turns.some((turn) => turn.status === 'pending'))
  const provider = state?.providers.find((item) => item.id === state.provider)
  const hasConfiguredProvider = Boolean(provider?.configured)
  const emotion = voice.playingId || call && voice.phase === 'speaking'
    ? voice.emotion
    : isPending ? 'thoughtful' : (briefEmotion ?? state?.mood.emotion ?? 'calm')
  const energy = voice.phase === 'speaking' ? voice.energy : 0

  useEffect(() => {
    const element = scroll.current
    if (element && tab === 'chat') element.scrollTop = element.scrollHeight
  }, [tab, state?.episodes.length, state?.turns.length, latest?.status, pending?.id])

  async function update(operation: () => Promise<State>) {
    if (mutation.current) return
    mutation.current = true
    revision.current++
    setBusy(true)
    setError('')
    try { apply(await operation()) }
    catch (failure) { setError(errorText(failure)) }
    finally { setBusy(false); mutation.current = false }
  }

  function submit(event?: FormEvent) {
    event?.preventDefault()
    const text = draft.trim() || (article ? 'Что думаешь об этой новости?' : '')
    if (!text || !state || isPending || call || mutation.current) return
    const selected = article
    setDraft('')
    setArticle(null)
    void send({ id: crypto.randomUUID(), text, channel: 'text', news_id: selected?.id }, selected)
  }

  function retryTurn(turn: Turn) {
    void send({ id: turn.id, text: turn.text, channel: turn.channel, news_id: turn.news?.id }, turn.news)
  }

  function discuss(selected: Article) {
    setArticle(selected)
    setTab('chat')
    window.requestAnimationFrame(() => compose.current?.focus())
  }

  function closeCall() {
    voice.stop()
    setCall(false)
  }

  const timeline = [
    ...(state?.episodes ?? []).map((episode) => ({ kind: 'episode' as const, id: episode.key, at: episode.at, episode })),
    ...((state?.turns ?? []).filter((turn) => turn.id !== pending?.id)).map((turn) => ({ kind: 'turn' as const, id: turn.id, at: turn.created_at, turn })),
    ...(pending ? [{ kind: 'turn' as const, id: pending.id, at: pending.created_at, turn: pending }] : []),
  ].sort((a, b) => Date.parse(a.at) - Date.parse(b.at))

  return <div className="app-shell">
    <aside className="sidebar">
      <button className="brand" onClick={() => setTab('chat')} aria-label="Кэри, открыть переписку">
        <span className="brand-icon"><AudioLines size={23} strokeWidth={2.2} /></span>
        <span><strong>Кэри</strong><small>Живой собеседник</small></span>
      </button>
      <nav className="navigation" aria-label="Разделы">
        {TABS.map(({ id, label, mobile, icon: Icon }) => <button key={id}
          aria-current={tab === id ? 'page' : undefined} onClick={() => setTab(id)}>
          <Icon size={20} /><span className="desktop-label">{label}</span><span className="mobile-label">{mobile}</span>
        </button>)}
      </nav>
      <button className="sidebar-model" onClick={() => setTab('settings')}>
        <span className={`status-dot ${hasConfiguredProvider ? '' : 'status-offline'}`} />
        <span><strong>{provider?.name ?? 'NVIDIA NIM'}</strong>
          <small>{hasConfiguredProvider ? 'API подключён' : 'Требуется ключ'}</small></span>
        <ChevronRight size={17} />
      </button>
    </aside>

    <main className="app-main">
      <header className="app-header">
        <div className="header-title">
          <Avatar emotion={emotion} energy={energy} animated className="header-avatar" />
          <div><h1 id="page-title">{tab === 'chat' ? 'Чат с Кэри' : TABS.find((item) => item.id === tab)?.label}</h1>
            <p className="header-location"><GraduationCap size={15} /> Москва · Студентка МГУ</p>
            {state && <p className="header-mood"><span className="status-dot" />{state.mood.label}</p>}
          </div>
        </div>
        <div className="header-actions">
          <button className="button button-call" aria-label="Позвонить" disabled={!state?.voice_enabled || isPending || call} onClick={() => {
            setTab('chat')
            setCall(true)
            void voice.startCall()
          }}><Phone size={17} /><span>Позвонить</span></button>
        </div>
      </header>

      <div className="workspace-grid">
        <div className={`content-panel ${tab === 'chat' ? 'content-chat' : ''}`}>
          {error && <div className="request-error" role="alert"><span>{error}</span>
            {retry
              ? <button className="text-button" onClick={() => void send(retry)}>Повторить</button>
              : !state && <button className="text-button" onClick={() => { setError(''); void refresh() }}>Подключиться</button>}
            <button className="plain-icon" aria-label="Закрыть сообщение об ошибке" onClick={() => setError('')}><X size={16} /></button>
          </div>}
          {tab === 'chat' && <>
            <div className="chat-scroll" ref={scroll}>
              {!state && !error && <p className="inline-status" role="status"><Dots /> Загружаем переписку…</p>}
              <div className="chat-flow">
                {timeline.map((item, index) => <div key={item.id} className="chat-item">
                  {(index === 0 || day(item.at) !== day(timeline[index - 1].at)) &&
                    <div className="date-divider"><span>{day(item.at)}</span></div>}
                  {item.kind === 'episode'
                    ? <Incoming time={item.at} kind="Из жизни" emotion={item.episode.key === 'wind' ? 'thoughtful' : 'warm'}>
                        <p>{item.episode.message}</p>
                      </Incoming>
                    : <Turns turn={item.turn} voiceEnabled={Boolean(state?.voice_enabled)} voice={voice}
                        mayRetry={latest?.id === item.id && !isPending && !call}
                        onRetry={() => retryTurn(item.turn)} />}
                </div>)}
                {state && timeline.length === 1 && <div className="suggestions">
                  {['Расскажи о звуковой карте', 'Как прошёл день?'].map((prompt) =>
                    <button className="suggestion" key={prompt} onClick={() => { setDraft(prompt); compose.current?.focus() }}>{prompt}</button>,
                  )}
                </div>}
              </div>
            </div>
            {!call && voice.error && <p className="inline-error playback-error" role="alert">{voice.error}</p>}
            <div className="composer-wrap">
              {state && !hasConfiguredProvider && <div className="setup-notice">
                <span className="status-dot status-offline" />
                <span>Для ответов нужен API-ключ.</span>
                <button className="text-button" onClick={() => setTab('settings')}>Модели <ChevronRight size={14} /></button>
              </div>}
              {article && <div className="linked-article">
                <Newspaper size={17} />
                <span>{article.title}</span>
                <button className="plain-icon" aria-label="Убрать новость" onClick={() => setArticle(null)}><X size={16} /></button>
              </div>}
              <form className="composer" onSubmit={submit}>
                <textarea rows={1} placeholder="Напиши Кэри…" aria-label="Сообщение для Кэри" ref={compose}
                  value={draft} maxLength={2400} onChange={(event) => setDraft(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
                      event.preventDefault()
                      submit()
                    }
                  }} />
                <button className="send-button" type="submit" aria-label="Отправить сообщение"
                  disabled={(!draft.trim() && !article) || !state || isPending || call}><ArrowUp size={21} /></button>
              </form>
            </div>
          </>}
          {tab === 'diary' && state && <Diary state={state} />}
          {tab === 'news' && <NewsPanel discuss={discuss} goChat={() => setTab('chat')} />}
          {tab === 'settings' && state && <Preferences state={state} busy={busy}
            onProvider={(id) => void update(() => api.provider(id))}
            onPreference={(action, topic) => void update(() => api.preferences(action, topic))} />}
        </div>
        <CharacterRail state={state} emotion={emotion} energy={energy}
          onDiary={() => setTab('diary')} onNews={() => setTab('news')} />
      </div>
    </main>
    {call && <CallDialog voice={voice} onClose={closeCall} />}
  </div>
}
