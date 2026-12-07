import { useEffect, useRef, useState } from 'react'
import { api } from './api'
import type { CallTurn, Region } from './api'
import { Marked } from './Assist'
import { charDiff } from './diff'
import { Segs } from './parts'

// 상담사 화면의 '실제 통화': 통화 시작을 누르면 마이크로 듣고, 말이 잠깐 쉴 때마다(길어지면 몇 초마다) 그때까지의 소리를 보내
// 받아 적은 말풍선을 띄운다. 누구 말인지는 서버가 낱말마다 목소리로 가른다 (먼저 들린 목소리가 0번). 말소리는 서버에 저장하지 않는다.
// 마이크 하나로 두 사람 말을 같이 듣기 때문에 말이 겹치면 틀릴 수 있다. 말풍선은 말이 끝나고 몇 초 뒤에 뜬다.

const BLOCK = 2048          // 한 번에 살피는 소리 조각 (48kHz 에서 0.04초)
const QUIET_S = 0.5         // 이만큼 조용하면 여기까지를 보낸다
const SOFT_S = 6            // 말이 이보다 길게 이어지면 다음 숨 쉬는 곳에서 끊어 보낸다
const MIN_S = 0.4           // 이보다 짧은 소리는 말로 치지 않는다 (기침 · 탁 소리)
const MAX_S = 10            // 숨 쉬는 곳이 없어도 여기서는 끊어 보낸다
const FLOOR = 0.005         // 말소리로 보는 최소 크기 (소리가 작은 마이크도 잡히게 낮게 두고, 주변 소음의 세 배를 넘어야 말로 본다)
const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e))
const clock = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, '0')}`

interface Row extends CallTurn { at: number }

/** 소리 조각들을 16kHz 한 채널 wav 로 만든다 */
function toWav(blocks: Float32Array[], rate: number): Blob {
  const all = new Float32Array(blocks.reduce((n, b) => n + b.length, 0))
  let at = 0
  for (const b of blocks) { all.set(b, at); at += b.length }
  const step = rate / 16000
  const n = Math.floor(all.length / step)
  const view = new DataView(new ArrayBuffer(44 + n * 2))
  const text = (o: number, s: string) => { for (let i = 0; i < s.length; i++) view.setUint8(o + i, s.charCodeAt(i)) }
  text(0, 'RIFF'); view.setUint32(4, 36 + n * 2, true); text(8, 'WAVEfmt ')
  view.setUint32(16, 16, true); view.setUint16(20, 1, true); view.setUint16(22, 1, true)
  view.setUint32(24, 16000, true); view.setUint32(28, 32000, true); view.setUint16(32, 2, true); view.setUint16(34, 16, true)
  text(36, 'data'); view.setUint32(40, n * 2, true)
  for (let i = 0; i < n; i++) {
    // 여러 값을 평균 내어 줄인다 (그냥 건너뛰면 소리가 거칠어진다)
    const from = Math.floor(i * step), to = Math.max(from + 1, Math.floor((i + 1) * step))
    let sum = 0
    for (let k = from; k < to; k++) sum += all[k]
    view.setInt16(44 + i * 2, Math.max(-1, Math.min(1, sum / (to - from))) * 0x7fff, true)
  }
  return new Blob([view], { type: 'audio/wav' })
}

export default function LiveCall({ on, onToggle }: { on: boolean; onToggle: () => void }) {
  const [regions, setRegions] = useState<Region[]>([])
  const [region, setRegion] = useState('gyeongsang')
  const [words, setWords] = useState('')
  const [rows, setRows] = useState<Row[]>([])
  const [live, setLive] = useState(false)
  const [ended, setEnded] = useState(false)
  const [speaking, setSpeaking] = useState(false)
  const [waiting, setWaiting] = useState(0)
  const [level, setLevel] = useState(0)
  const [agent, setAgent] = useState(0)
  const [forced, setForced] = useState<number | null>(null)
  const [error, setError] = useState('')
  const [mic, setMic] = useState('')
  const [silent, setSilent] = useState(false)
  // 가상 마이크가 여럿 깔린 PC 는 기본 마이크가 소리 없는 장치일 수 있어, 쓸 마이크를 고르게 한다 (고른 것은 이 브라우저에 기억)
  const [mics, setMics] = useState<MediaDeviceInfo[]>([])
  const [micId, setMicId] = useState(() => localStorage.getItem('desk-mic') ?? '')
  const listMics = () => navigator.mediaDevices?.enumerateDevices?.()
    .then(all => setMics(all.filter(d => d.kind === 'audioinput' && d.label && d.deviceId !== 'communications'))).catch(() => undefined)
  useEffect(() => { void listMics() }, [])
  function pickMic(id: string) {
    setMicId(id); localStorage.setItem('desk-mic', id)
    if (live) { stopRef.current(); void start(id) }
  }
  const [sec, setSec] = useState(0)
  const chatRef = useRef<HTMLDivElement>(null)
  const stopRef = useRef<() => void>(() => undefined)
  const setup = useRef({ region, words, forced })
  setup.current = { region, words, forced }
  useEffect(() => { api.regions().then(setRegions).catch(() => undefined) }, [])
  useEffect(() => () => stopRef.current(), [])

  useEffect(() => {
    const el = chatRef.current
    if (!el) return
    const down = () => { el.scrollTop = el.scrollHeight }
    down()
    const ob = new MutationObserver(down)
    ob.observe(el, { childList: true, subtree: true, characterData: true })
    return () => ob.disconnect()
  }, [live, ended])

  async function start(useMic = micId) {
    setError(''); setRows([]); setEnded(false); setAgent(0); setForced(null); setSec(0); setWaiting(0); setSilent(false); setMic('')
    if (!navigator.mediaDevices?.getUserMedia) {
      setError('이 주소에서는 브라우저가 마이크를 열어 주지 않습니다. 이 PC 에서 http://127.0.0.1:8765 로 열거나, https 로 시작하는 공유 주소로 열어 주세요.')
      return
    }
    let stream: MediaStream
    try {
      const want = { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 }
      try {
        stream = await navigator.mediaDevices.getUserMedia({ audio: useMic ? { ...want, deviceId: { exact: useMic } } : want })
      } catch (e) {
        // 기억해 둔 마이크가 빠져 있으면 기본 마이크로 연다
        if (!useMic || !(e instanceof DOMException) || (e.name !== 'OverconstrainedError' && e.name !== 'NotFoundError')) throw e
        stream = await navigator.mediaDevices.getUserMedia({ audio: want })
      }
    } catch (e) {
      const name = e instanceof DOMException ? e.name : ''
      setError(name === 'NotFoundError' ? '이 기기에 연결된 마이크가 없습니다. 마이크(또는 마이크 달린 이어폰)를 꽂고 다시 눌러 주세요.'
        : name === 'NotAllowedError' ? '마이크 사용이 막혀 있습니다. 주소창 왼쪽의 자물쇠(또는 마이크) 아이콘을 눌러 마이크를 허용한 뒤 다시 눌러 주세요.'
        : name === 'NotReadableError' ? '다른 프로그램이 마이크를 쓰고 있어 열 수 없습니다. 그 프로그램을 닫고 다시 눌러 주세요.'
        : `마이크를 열지 못했습니다 (${name || errMsg(e)}).`)
      return
    }
    setMic(stream.getAudioTracks()[0]?.label ?? '')
    void listMics()
    const call = `live-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`
    const ctx = new AudioContext()
    if (ctx.state === 'suspended') await ctx.resume()
    const source = ctx.createMediaStreamSource(stream)
    const node = ctx.createScriptProcessor(BLOCK, 1, 1)
    const blockS = BLOCK / ctx.sampleRate
    const began = performance.now()
    let noise = FLOOR / 3                 // 조용할 때의 소리 크기 (계속 고쳐 간다)
    let recent: Float32Array[] = []       // 말이 시작되기 직전 조각 (첫 소리가 잘리지 않게)
    let said: Float32Array[] = []
    let talking = false, quiet = 0, loud = 0, voiced = 0, startAt = 0
    let line: Promise<void> = Promise.resolve()   // 보낸 차례대로 말풍선이 뜨도록 한 줄로 세운다
    let open = true
    let heardAny = false

    const send = (blocks: Float32Array[], at: number) => {
      const wav = toWav(blocks, ctx.sampleRate)
      setWaiting(v => v + 1)
      line = line.then(async () => {
        try {
          const r = await api.deskLive(wav, call, setup.current.region, setup.current.words, setup.current.forced ?? undefined)
          setAgent(r.agent)
          if (r.turns.length) setRows(v => [...v, ...r.turns.map(x => ({ ...x, at: at + x.start }))])
        } catch (e) {
          setError(errMsg(e))
        } finally { setWaiting(v => v - 1) }
      })
    }
    const finish = () => {
      if (voiced * blockS >= MIN_S) send(said, startAt)
      said = []; talking = false; quiet = 0; voiced = 0
      setSpeaking(false)
    }
    node.onaudioprocess = e => {
      if (!open) return
      const d = new Float32Array(e.inputBuffer.getChannelData(0))
      let sum = 0
      for (let i = 0; i < d.length; i++) sum += d[i] * d[i]
      const rms = Math.sqrt(sum / d.length)
      const gate = Math.max(FLOOR, noise * 3)
      const isLoud = rms > gate
      setLevel(Math.min(1, rms / 0.15))
      // 5초 동안 말소리가 한 번도 안 잡히면 마이크를 살펴보라고 알린다
      if (!heardAny && (performance.now() - began) / 1000 > 5) setSilent(true)
      if (!talking) {
        if (!isLoud) noise = noise * 0.95 + rms * 0.05
        recent.push(d)
        if (recent.length > 6) recent.shift()
        loud = isLoud ? loud + 1 : 0
        if (loud >= 2) {
          talking = true; said = recent; recent = []; quiet = 0; voiced = loud
          startAt = (performance.now() - began) / 1000 - said.length * blockS
          heardAny = true; setSilent(false)
          setSpeaking(true)
        }
        return
      }
      said.push(d)
      if (isLoud) { voiced++; quiet = 0 } else quiet++
      const long = said.length * blockS
      if (quiet * blockS >= QUIET_S || (long >= SOFT_S && quiet >= 2) || long >= MAX_S) finish()
    }
    source.connect(node)
    node.connect(ctx.destination)   // 소리는 내보내지 않는다 (출력 칸을 채우지 않음). 이어 두어야 조각이 계속 들어온다
    const timer = window.setInterval(() => setSec((performance.now() - began) / 1000), 500)
    stopRef.current = () => {
      if (!open) return
      if (talking) finish()
      open = false
      window.clearInterval(timer)
      node.disconnect(); source.disconnect()
      stream.getTracks().forEach(t => t.stop())
      void ctx.close()
      setLive(false); setEnded(true); setSpeaking(false); setLevel(0)
    }
    setLive(true)
  }

  const isAgent = (x: Row) => x.speaker === (forced ?? agent)
  const heard = rows.filter(x => !isAgent(x))
  const gist = [...heard].reverse().find(x => x.gist)?.gist
  const glossary = [...new Map(heard.flatMap(x => x.glossary).map(g => [g.word, g])).values()]

  return (
    <div className={'desk-win' + (on ? ' on' : '')}>
      <div className="desk-win-bar">
        <b>들어줘요 상담 어드바이저</b>
        <span>상담사에게만 보이는 화면 · 마이크로 들은 말을 한 마디씩 받아 적습니다. 말소리는 저장하지 않습니다 <a href="/lab">실험 도구</a></span>
      </div>
      <section className="desk-call" aria-label="실시간 상담">
        <div className="desk-pane-head">
          <h2>실시간 상담</h2>
          <span className="desk-with">실제 통화{live ? ` · ${clock(sec)}` : ''}</span>
        </div>
        <div className="desk-rec-set">
          <label>말씨
            <select value={region} onChange={e => setRegion(e.target.value)}>
              {(regions.length ? regions : [{ id: 'gyeongsang', name: '경상도' } as Region]).map(r => <option key={r.id} value={r.id}>{r.name}</option>)}
            </select>
          </label>
          <label className="grow">상담 분야 낱말
            <input value={words} onChange={e => setWords(e.target.value)} placeholder="예: 라우터, 통신사, 분실" />
          </label>
          {live
            ? <button type="button" className="btn" onClick={() => stopRef.current()}>통화 끝내기</button>
            : <button type="button" className="btn primary" onClick={() => void start()}>{ended ? '새 통화 시작' : '통화 시작'}</button>}
        </div>
        {error && <p className="error" role="alert">{error}</p>}
        {live && silent && <p className="error" role="status">마이크에서 말소리가 들리지 않습니다. 아래 소리 크기 막대가 말할 때 움직이는지 보세요. 안 움직이면 아래 <b>마이크</b> 칸에서 실제로 쓰는 마이크를 골라 주세요{mic ? ` (지금: ${mic})` : ''}.</p>}
        {live || ended
          ? <>
            <div ref={chatRef} className="desk-chat" aria-live="polite">
              <p className="desk-line">통화가 연결되었습니다</p>
              {rows.map((x, i) => isAgent(x)
                ? <div key={i} className="desk-msg agent">
                  <span className="desk-who">상담사</span>
                  <div className="desk-row"><time>{clock(x.at)}</time><Said x={x} on={false} text={on ? x.b : x.a} /></div>
                </div>
                : <div key={i} className="desk-msg customer">
                  <span className="desk-who">고객님</span>
                  <div className="desk-row"><Said x={x} on={on} /><time>{clock(x.at)}</time></div>
                </div>)}
              {(speaking || waiting > 0) && <p className="desk-line">
                <span className="desk-wave" aria-hidden="true"><i /><i /><i /><i /></span>{speaking ? '듣는 중…' : '받아 적는 중…'}
              </p>}
              {ended && waiting === 0 && <p className="desk-line">통화가 끝났습니다</p>}
            </div>
            <div className="desk-reply desk-rec-ctl">
              <span className="desk-level" aria-hidden="true"><i style={{ width: `${Math.round(level * 100)}%` }} /></span>
              <span className="desk-rec-time">{live ? '마이크 켜짐' : '마이크 꺼짐'}</span>
              {mics.length > 0 && <select className="desk-mic" aria-label="마이크" value={mics.some(d => d.deviceId === micId) ? micId : ''} onChange={e => pickMic(e.target.value)}>
                <option value="">기본 마이크</option>
                {mics.filter(d => d.deviceId !== 'default').map(d => <option key={d.deviceId} value={d.deviceId}>{d.label}</option>)}
              </select>}
              <button type="button" className="desk-replay" onClick={() => setForced(1 - (forced ?? agent))}>상담사·고객이 바뀌어 보이면 맞바꾸기</button>
            </div>
          </>
          : <div className="desk-empty">
            <h1>통화 시작을 누르세요</h1>
            <p>마이크로 두 사람의 말을 듣고, 누구 말인지 나눠 여기에 적습니다. 말풍선은 말이 끝나고 몇 초 뒤에 뜹니다.</p>
          </div>}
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
          : !live && !ended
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

/** 말풍선. 받아 적힌 글이 한 글자씩 나타나고, 고객 말이면 잠시 뒤 풀이(사투리 낱말 뜻 · 표준어 · 보정 전)가 붙는다 */
function Said({ x, on, text }: { x: Row; on: boolean; text?: string }) {
  const [n, setN] = useState(0)
  const [ready, setReady] = useState(false)
  const typed = n >= x.a.length
  useEffect(() => {
    const id = window.setInterval(() => setN(v => v + 1), 40)
    const stop = window.setTimeout(() => window.clearInterval(id), 40 * (x.a.length + 2))
    return () => { window.clearInterval(id); window.clearTimeout(stop) }
  }, [x.a])
  useEffect(() => {
    if (!typed) return
    const t = window.setTimeout(() => setReady(true), 600)
    return () => window.clearTimeout(t)
  }, [typed])
  if (!typed) return <div className="desk-bubble">{x.a.slice(0, n)}<span className="desk-caret" aria-hidden="true" /></div>
  if (!on || (x.a === x.b && x.b === x.standard)) return <div className="desk-bubble">{text ?? x.a}</div>
  if (!ready) return <div className="desk-bubble">{x.a}<span className="desk-analyzing">분석 중…</span></div>
  const d = x.a === x.b ? null : charDiff(x.a, x.b)
  return (
    <div className="desk-bubble on">
      <p className="desk-said"><Marked text={x.b} glossary={x.glossary} /></p>
      {x.standard !== x.b && <p className="desk-std"><b>표준어</b> {x.standard}</p>}
      {d && <p className="desk-was"><b>보정 전</b> <Segs segs={d.a} kind="a" /></p>}
    </div>
  )
}
