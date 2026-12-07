import { useEffect, useMemo, useRef, useState } from 'react'
import { api } from './api'
import type { CallResult, CallTurn, Region } from './api'
import { Marked } from './Assist'
import { charDiff } from './diff'
import { Segs } from './parts'

// 상담사 화면의 '통화 녹음': 두 사람이 섞여 말한 녹음 한 개를 올리면 화자별 말풍선으로 나눠, 소리에 맞춰 차례로 보여 준다.
// 분석(화자 가르기 · 받아 적기 · 고객 말 풀이)은 재생 전에 한 번에 끝내 두고, 재생 시각에 맞춰 한 글자씩 드러낸다.
// 주소에 ?rec=1 을 붙이면 녹음 폴더의 첫 파일을 바로 연다. &words=라우터,분실 은 상담 분야 낱말, &at=30 은 30초 지점부터.

const SETTLE = 0.6 // 말이 끝나고 풀이가 붙기까지 (초)
const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e))
const clock = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`

export default function RecordedCall({ file, on, onToggle }: { file: File; on: boolean; onToggle: () => void }) {
  const q = new URLSearchParams(window.location.search)
  const [regions, setRegions] = useState<Region[]>([])
  const [region, setRegion] = useState('gyeongsang')
  const [words, setWords] = useState(() => q.get('words') ?? '')
  const [result, setResult] = useState<CallResult | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [t, setT] = useState(0)
  const [playing, setPlaying] = useState(false)
  const audioRef = useRef<HTMLAudioElement>(null)
  const chatRef = useRef<HTMLDivElement>(null)
  const url = useMemo(() => URL.createObjectURL(file), [file])
  useEffect(() => () => URL.revokeObjectURL(url), [url])
  useEffect(() => { api.regions().then(setRegions).catch(() => undefined) }, [])

  async function analyze(agent?: number, fresh = false) {
    audioRef.current?.pause()
    setBusy(true); setError(''); setT(0)
    try {
      const r = await api.deskCall(file, file.name, region, words, agent, fresh)
      setResult(r)
      if (r.words && !words.trim()) setWords(r.words)
      const el = audioRef.current
      if (el) {
        el.currentTime = Number(q.get('at')) || 0
        void el.play().catch(() => undefined)
      }
    } catch (e) { setError(errMsg(e)) } finally { setBusy(false) }
  }
  // 파일이 바뀌면 바로 분석한다
  useEffect(() => { setResult(null); void analyze() }, [file]) // eslint-disable-line react-hooks/exhaustive-deps

  // 재생 중에는 화면을 그릴 때마다 지금 시각을 읽어 말풍선을 맞춘다
  useEffect(() => {
    if (!playing) return
    let id = 0
    const tick = () => { setT(audioRef.current?.currentTime ?? 0); id = requestAnimationFrame(tick) }
    id = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(id)
  }, [playing])

  const ended = !!result && !playing && t >= result.duration_s - 0.3
  const shown = result ? result.turns.filter(x => ended || x.start <= t) : []
  useEffect(() => {
    const el = chatRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [shown.length, t])

  const isAgent = (x: CallTurn) => !!result && x.speaker === result.agent
  const settled = (x: CallTurn) => ended || t >= x.end + SETTLE
  const heard = shown.filter(x => !isAgent(x) && settled(x))
  const gist = [...heard].reverse().find(x => x.gist)?.gist
  const glossary = [...new Map(heard.flatMap(x => x.glossary).map(g => [g.word, g])).values()]
  const toggle = () => {
    const el = audioRef.current
    if (!el) return
    if (el.paused) { if (ended) el.currentTime = 0; void el.play() } else el.pause()
  }
  const restart = () => {
    const el = audioRef.current
    if (!el) return
    el.currentTime = 0; setT(0); void el.play()
  }

  return (
    <div className={'desk-win' + (on ? ' on' : '')}>
      <audio ref={audioRef} src={url} preload="auto"
        onPlay={() => setPlaying(true)} onPause={() => { setPlaying(false); setT(audioRef.current?.currentTime ?? 0) }}
        onEnded={() => { setPlaying(false); setT(result?.duration_s ?? 0) }} />
      <div className="desk-win-bar">
        <b>들어줘요 상담 어드바이저</b>
        <span>상담사에게만 보이는 화면 · 올린 통화 녹음을 화자별로 나눠 소리에 맞춰 보여 줍니다 <a href="/lab">실험 도구</a></span>
      </div>
      <section className="desk-call" aria-label="실시간 상담">
        <div className="desk-pane-head">
          <h2>실시간 상담</h2>
          <span className="desk-with">{file.name}{result ? ` · ${result.region_name}` : ''}</span>
        </div>
        <div className="desk-rec-set">
          <label>말씨
            <select value={region} disabled={busy} onChange={e => setRegion(e.target.value)}>
              {(regions.length ? regions : [{ id: 'gyeongsang', name: '경상도' } as Region]).map(r => <option key={r.id} value={r.id}>{r.name}</option>)}
            </select>
          </label>
          <label className="grow">상담 분야 낱말
            <input value={words} disabled={busy} onChange={e => setWords(e.target.value)} placeholder="예: 라우터, 통신사, 분실" />
          </label>
          <button type="button" className="btn" disabled={busy} onClick={() => void analyze(undefined, true)}>다시 분석</button>
        </div>
        {busy && <p className="ws-wait" role="status"><span className="spinner" aria-hidden="true" />통화를 듣고 화자를 나누는 중입니다… (1분 통화에 30초쯤)</p>}
        {error && <p className="error" role="alert">{error}</p>}
        {result && !busy && <>
          <div ref={chatRef} className="desk-chat" aria-live="polite">
            <p className="desk-line">통화가 연결되었습니다</p>
            {shown.map((x, i) => isAgent(x)
              ? <div key={i} className="desk-msg agent">
                <span className="desk-who">상담사</span>
                <div className="desk-row"><time>{clock(x.start)}</time><p className="desk-bubble">{on && (ended || t >= x.end) ? x.b : typing(x, t, ended)}</p></div>
              </div>
              : <div key={i} className="desk-msg customer">
                <span className="desk-who">고객님</span>
                <div className="desk-row"><Said x={x} t={t} ended={ended} on={on} /><time>{clock(x.start)}</time></div>
              </div>)}
            {ended && <p className="desk-line">통화가 끝났습니다</p>}
          </div>
          <div className="desk-reply desk-rec-ctl">
            <button type="button" className="btn primary" onClick={toggle}>{playing ? '멈춤' : ended ? '다시 재생' : '재생'}</button>
            <button type="button" className="btn" onClick={restart}>처음부터</button>
            <span className="desk-rec-time">{clock(t)} / {clock(result.duration_s)}</span>
            <button type="button" className="desk-replay" onClick={() => void analyze(result.agent === 0 ? 1 : 0)}>상담사·고객이 바뀌어 보이면 맞바꾸기</button>
          </div>
        </>}
      </section>

      <section className="desk-work" aria-label="상담 Assist">
        <div className="desk-pane-head">
          <h2>상담 Assist</h2>
          <button type="button" role="switch" aria-checked={on} className={'desk-switch' + (on ? ' on' : '')} onClick={onToggle}>
            <span className="desk-switch-knob" aria-hidden="true" />
            들어줘요 {on ? '켬' : '끔'}
          </button>
        </div>
        {!on
          ? <p className="desk-idle">들어줘요가 꺼져 있습니다. 받아 적은 글만 보입니다.</p>
          : !result || busy
            ? <p className="desk-idle">통화가 시작되면 고객 말의 뜻이 여기에 뜹니다.</p>
            : <>
              {gist
                ? <div className="card desk-gist"><span className="lbl">고객 용건 요점 <span className="ai-tag">AI</span></span><p>{gist}</p></div>
                : <p className="ws-wait" role="status"><span className="spinner" aria-hidden="true" />고객 말을 듣고 있습니다…</p>}
              {!!glossary.length && <div className="card desk-guide ok">
                <span className="lbl">이 통화에 나온 사투리</span>
                <ul className="desk-words">{glossary.map(g => <li key={g.word}><b>{g.word}</b> {g.meaning}</li>)}</ul>
              </div>}
            </>}
      </section>
    </div>
  )
}

/** 말하는 동안 받아 적힌 글이 말 길이에 맞춰 한 글자씩 나타난다 */
function typing(x: CallTurn, t: number, ended: boolean) {
  if (ended || t >= x.end) return x.a
  const span = Math.max(x.end - x.start, 0.3)
  const n = Math.floor(x.a.length * Math.min(1, Math.max(0, (t - x.start) / span)))
  return <>{x.a.slice(0, n)}<span className="desk-caret" aria-hidden="true" /></>
}

/** 고객 말풍선. 말이 끝나면 잠시 뒤 풀이(사투리 낱말 뜻 · 표준어 · 보정 전)가 붙는다 */
function Said({ x, t, ended, on }: { x: CallTurn; t: number; ended: boolean; on: boolean }) {
  const done = ended || t >= x.end
  if (!done || !on) return <div className="desk-bubble">{typing(x, t, ended)}</div>
  if (!ended && t < x.end + SETTLE) return <div className="desk-bubble">{x.a}<span className="desk-analyzing">분석 중…</span></div>
  if (x.a === x.b && x.b === x.standard) return <div className="desk-bubble">{x.a}</div>
  const d = x.a === x.b ? null : charDiff(x.a, x.b)
  return (
    <div className="desk-bubble on">
      <p className="desk-said"><Marked text={x.b} glossary={x.glossary} /></p>
      {x.standard !== x.b && <p className="desk-std"><b>표준어</b> {x.standard}</p>}
      {d && <p className="desk-was"><b>보정 전</b> <Segs segs={d.a} kind="a" /></p>}
    </div>
  )
}
