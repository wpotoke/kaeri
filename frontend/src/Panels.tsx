import { useEffect, useState } from 'react'
import {
  ArrowDown, ArrowLeft, ArrowRight, ArrowUp, AudioLines, BookOpen, Check, ChevronRight,
  ExternalLink, GraduationCap, History, MapPin, Minus, Newspaper, Plus, RotateCcw, Sparkles,
} from 'lucide-react'
import { Avatar } from './Avatar'
import {
  api, clock, day, errorText,
  type Article, type Emotion, type News, type Provider, type State, type StyleAction, type Topic,
} from './api'

export function CharacterRail({ state, emotion, energy, onDiary, onNews }: {
  state: State | null
  emotion: Emotion
  energy: number
  onDiary: () => void
  onNews: () => void
}) {
  const episode = state?.episodes.at(-1)
  return <aside className="character-rail" aria-label="О Кэри">
    <figure className="portrait-card">
      <div className="portrait-art">
        <Avatar emotion={emotion} energy={energy} animated />
        <div className="portrait-status"><span className="status-dot" />{state?.mood.label ?? 'Спокойна'}</div>
      </div>
      <figcaption className="portrait-caption">
        <div className="portrait-title"><h2>Кэри</h2><span>21 год</span></div>
        <p><GraduationCap size={16} /> МГУ, журфак</p>
        <p><MapPin size={16} /> Москва, Россия</p>
      </figcaption>
    </figure>

    {state?.mood.last_change && <div className="mood-note">
      <Sparkles size={16} /><p>{state.mood.last_change.reason}</p>
    </div>}

    {episode && <button className="rail-link" onClick={onDiary}>
      <span className="rail-icon diary-color"><BookOpen size={19} /></span>
      <span><small>Из жизни Кэри</small><strong>{episode.title}</strong></span>
      <ChevronRight className="rail-arrow" size={17} />
    </button>}
    <button className="rail-link" onClick={onNews}>
      <span className="rail-icon news-color"><Newspaper size={19} /></span>
      <span><small>Реальные события</small><strong>Новости Москвы</strong></span>
      <ChevronRight className="rail-arrow" size={17} />
    </button>
  </aside>
}

export function Diary({ state }: { state: State }) {
  const character = state.character
  return <section className="tab-content" aria-labelledby="page-title">
    <div className="tab-heading">
      <p>Вымышленные события из жизни персонажа.</p>
    </div>
    <div className="bio">
      <Avatar emotion={state.mood.emotion} className="bio-avatar" />
      <div>
        <h3>О Кэри</h3>
        <p>{character.bio}</p>
        <p className="muted">{character.traits}</p>
        <ul className="habits">{character.habits.map((habit) => <li key={habit}>{habit}</li>)}</ul>
      </div>
    </div>
    <h3 className="block-title">Друзья</h3>
    <div className="friend-list">{character.friends.map((friend) =>
      <div key={friend.name}><strong>{friend.name}</strong><p>{friend.about}</p></div>,
    )}</div>
    <h3 className="block-title">Последние события</h3>
    <ol className="timeline">
      {[...state.episodes].reverse().map((episode) => <li key={episode.key}>
        <span className="timeline-mark"><AudioLines size={16} /></span>
        <div>
          <time dateTime={episode.at}>{day(episode.at)} · {clock(episode.at)}</time>
          <h4>{episode.title}</h4>
          <p>{episode.body}</p>
        </div>
      </li>)}
    </ol>
    {state.mood.history.length > 0 && <>
      <h3 className="block-title">Что меняло настроение</h3>
      <ul className="change-list">{state.mood.history.map((change) => <li key={change.id}>
        <span><strong>{change.before} → {change.after}</strong><small>{change.reason}</small></span>
        <time dateTime={change.at}>{clock(change.at)}</time>
      </li>)}</ul>
    </>}
  </section>
}

export function NewsPanel({ discuss, goChat }: { discuss: (article: Article) => void; goChat: () => void }) {
  const [news, setNews] = useState<News | null>(null)
  const [attempt, setAttempt] = useState(0)
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    let active = true
    setLoading(true)
    setError('')
    void api.news().then((items) => {
      if (active) setNews(items)
    }).catch((failure) => {
      if (active) setError(errorText(failure))
    }).finally(() => {
      if (active) setLoading(false)
    })
    return () => { active = false }
  }, [attempt])

  return <section className="tab-content" aria-labelledby="page-title">
    <div className="tab-heading tab-heading-action">
      <p>Лента официального городского портала.</p>
      <button className="icon-button" disabled={loading} onClick={() => setAttempt((value) => value + 1)}
        aria-label="Обновить ленту" title="Обновить ленту"><RotateCcw size={17} /></button>
    </div>
    {loading && <p className="inline-status" role="status">Загружаем новости…</p>}
    {error && <p className="inline-error" role="alert">{error}</p>}
    {news?.stale && <p className="inline-status">Лента временно недоступна. Ниже последние сохранённые новости.</p>}
    {news && news.articles.length === 0 && <div className="empty-panel">
      <p>Пока нет сохранённых новостей.</p>
      <button className="button button-subtle" onClick={goChat}><ArrowLeft size={16} /> В переписку</button>
    </div>}
    <div className="news-list">{news?.articles.map((article) => <article key={article.id} className="news-item">
      <div className="news-meta"><span><Newspaper size={14} /> {article.source}</span>
        <time dateTime={article.published_at}>{day(article.published_at)}</time></div>
      <h3>{article.title}</h3>
      {article.description && <p>{article.description}</p>}
      <div className="news-actions">
        <button className="button button-subtle" onClick={() => discuss(article)}>Обсудить <ArrowRight size={15} /></button>
        <a href={article.url} target="_blank" rel="noreferrer">Источник <ExternalLink size={14} /></a>
      </div>
    </article>)}</div>
  </section>
}

interface PreferenceProps {
  state: State
  busy: boolean
  onPreference: (action: StyleAction, topic?: Topic) => void
  onProvider: (provider: Provider) => void
}

export function Preferences({ state, busy, onPreference, onProvider }: PreferenceProps) {
  const { preferences, topics } = state
  return <section className="tab-content" aria-labelledby="preferences-title">
    <div className="tab-heading tab-heading-action">
      <div><h2 id="preferences-title">Общение и память</h2><p>Настрой, как Кэри ведёт разговор.</p></div>
      <button className="button button-subtle" disabled={busy} onClick={() => onPreference('reset')}>
        <RotateCcw size={16} /> Сбросить
      </button>
    </div>
    <div className="settings-block style-controls">
      <fieldset disabled={busy}>
        <legend>Инициатива <strong>{preferences.initiative}</strong></legend>
        <p>Как часто Кэри сама предлагает тему.</p>
        <div className="meter-track"><span style={{ width: `${preferences.initiative}%` }} /></div>
        <div className="settings-buttons">
          <button className="button button-subtle" disabled={preferences.initiative <= 10} onClick={() => onPreference('initiative_less')}>
            <ArrowDown size={15} /> Реже
          </button>
          <button className="button button-subtle" disabled={preferences.initiative >= 80} onClick={() => onPreference('initiative_more')}>
            <ArrowUp size={15} /> Чаще
          </button>
        </div>
      </fieldset>
      <fieldset disabled={busy}>
        <legend>Краткость <strong>{preferences.brevity}</strong></legend>
        <p>Сколько подробностей в её ответах.</p>
        <div className="meter-track"><span style={{ width: `${preferences.brevity}%` }} /></div>
        <div className="settings-buttons">
          <button className="button button-subtle" disabled={preferences.brevity <= 20} onClick={() => onPreference('longer')}>Подробнее</button>
          <button className="button button-subtle" disabled={preferences.brevity >= 80} onClick={() => onPreference('shorter')}>Короче</button>
        </div>
      </fieldset>
    </div>

    <h3 className="block-title">Темы разговора</h3>
    <div className="settings-block">
      {(Object.entries(topics) as [Topic, string][]).map(([key, title]) => <div className="topic-row" key={key}>
        <span>{title}</span>
        <div className="topic-controls">
          <button className="icon-button small-icon" onClick={() => onPreference('topic_less', key)}
            disabled={busy || preferences[key] <= 20} aria-label={`Реже: ${title}`}><Minus size={16} /></button>
          <strong>{preferences[key]}</strong>
          <button className="icon-button small-icon" onClick={() => onPreference('topic_more', key)}
            disabled={busy || preferences[key] >= 80} aria-label={`Чаще: ${title}`}><Plus size={16} /></button>
        </div>
      </div>)}
    </div>

    <h3 className="block-title"><History size={17} /> История изменений</h3>
    {state.preference_history.length === 0
      ? <p className="muted">Попробуй написать Кэри «отвечай короче» или выбрать настройку выше.</p>
      : <ul className="change-list">{state.preference_history.map((change) => <li key={change.id}>
        <span><strong>{change.label}{change.before !== null && ` · ${change.before} → ${change.after}`}</strong>
          <small>{change.reason}</small></span>
        <time dateTime={change.at}>{clock(change.at)}</time>
      </li>)}</ul>}

    <h3 className="block-title">Что Кэри помнит о тебе</h3>
    {state.facts.length === 0
      ? <p className="muted">Здесь появятся важные факты, которыми ты поделишься.</p>
      : <ul className="fact-list">{state.facts.map((fact) => <li key={fact.key}><Check size={16} />{fact.text}</li>)}</ul>}

    <h3 className="block-title" id="providers-title">Модель для диалога</h3>
    {!state.providers.some((provider) => provider.configured) &&
      <p className="muted model-help">Добавь один API-ключ в .env и перезапусти сервер.</p>}
    <div className="settings-block provider-list" aria-labelledby="providers-title">
      {state.providers.map((provider) => <button
        key={provider.id} disabled={busy || !provider.configured}
        aria-pressed={state.provider === provider.id}
        onClick={() => onProvider(provider.id)}
      >
        <span><strong>{provider.name}</strong><small>{provider.model}</small></span>
        <span className="model-status">
          {provider.configured ? (state.provider === provider.id ? 'Выбрана' : 'Подключить') : 'Нужен ключ'}
        </span>
      </button>)}
    </div>
  </section>
}
