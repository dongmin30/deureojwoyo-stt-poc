import { useEffect, useRef, useState } from 'react'
import { api } from './api'
import type { BankData, BankRoute, BankScenario, BankTask, TranscribeResult } from './api'
import { Marked } from './Assist'
import { charDiff } from './diff'
import RecordedCall from './DeskCall'
import LiveCall from './DeskLive'
import { Icon, Logo, Segs, ThemeToggle } from './parts'

// 상담사 화면 (/): 은행 상담사가 전화를 받아 고객과 주고받는 말을 대화로 보여 주고, 고객 말이 들어올 때마다 옆에서 분석한다.
// 고객 말은 음성 파일을 그 자리에서 받아 적은 것이고, 상담사 말은 화면이 추천한 답변을 눌러 보낸다 (발표자가 소리 내어 읽는다).
// '들어줘요' 스위치를 끄면 받아 적은 글만 남는다. 업무 안내 검색은 양쪽이 같고 들어가는 글만 다르다.
// 주소에 ?call=grandma 를 붙이면 그 전화를 바로 받는다. &on=0 은 스위치를 끄고, &auto=1 은 추천 답변을 끝까지 자동으로 보낸다.

interface Turn { who: 'agent' | 'customer'; at: string; text?: string; tr?: TranscribeResult; audio?: 1 | 2 }
type Stage = 'listen' | 'ask' | 'close' | 'done'
interface Call { turns: Turn[]; route?: { a: BankRoute; b: BankRoute }; stage: Stage }

const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e))
/** 고객 부르는 이름 (할머니 고객님 · 사투리 고객님) */
const sir = (who: string) => (who.endsWith('고객') ? who + '님' : who + ' 고객님')
/** 말풍선 옆에 붙는 시각 (오후 6:20) */
const now = () => new Date().toLocaleTimeString('ko-KR', { hour: 'numeric', minute: '2-digit' })
// 화면에만 쓰는 꾸밈 번호 (실제 번호가 아님)
const PHONE: Record<string, string> = { grandma: '054-***-2041', grandpa: '055-***-7718', dialect: '010-****-3352' }
const GREET = '네, 들어은행 고객센터입니다. 무엇을 도와드릴까요?'
const AGAIN = '죄송합니다. 다시 한 번 말씀해 주시겠어요?'
/** 전화 목록에서 통화 녹음을 고른 상태 */
const REC = '__rec__'
/** 전화 목록에서 실제 통화(마이크)를 고른 상태 */
const LIVE = '__live__'
const STAGE_NAME: Record<Stage, string> = { listen: '통화 중', ask: '통화 중', close: '통화 중', done: '통화 끝' }

export function DeskTop({ mock }: { mock: boolean }) {
  return (
    <>
      <header className="topbar">
        <div className="topbar-in desk-top">
          <a className="brand" href="/"><Logo size={30} /><span>들어줘요</span></a>
          <span className="ws-top-sub">상담사 화면</span>
          <div className="top-right"><ThemeToggle /></div>
        </div>
      </header>
      {mock && (
        <div className="mock-banner" role="note">
          <span aria-hidden="true">⚠</span>
          <p><b>시험 모드:</b> 지금은 실제로 받아 적지 않고 정해진 예시를 보여 줘요.</p>
        </div>
      )}
    </>
  )
}

export default function Desk() {
  const [data, setData] = useState<BankData | null>(null)
  const [error, setError] = useState('')
  const [pick, setPick] = useState('')
  const [busy, setBusy] = useState(false)
  const [calls, setCalls] = useState<Record<string, Call>>({})
  const [saved, setSaved] = useState<Record<string, boolean>>({})
  const [on, setOn] = useState(true)
  const [reveal, setReveal] = useState(false)
  const [rec, setRec] = useState<File | null>(null)
  const [recs, setRecs] = useState<string[]>([])
  const audioRef = useRef<HTMLAudioElement>(null)
  const chatRef = useRef<HTMLDivElement>(null)
  const auto = useRef(false)

  useEffect(() => {
    api.bank().then(setData).catch(e => setError(errMsg(e)))
    api.deskRecordings().then(setRecs).catch(() => undefined)
  }, [])

  const call = pick ? calls[pick] : undefined
  // 말풍선이 늘거나 커질 때마다 대화 맨 아래를 보여 준다
  useEffect(() => {
    const el = chatRef.current
    if (!el) return
    const down = () => { el.scrollTop = el.scrollHeight }
    down()
    const ob = new MutationObserver(down)
    ob.observe(el, { childList: true, subtree: true, characterData: true })
    return () => ob.disconnect()
  }, [pick, !!call])

  const patch = (id: string, f: (c: Call) => Call) => setCalls(cs => (cs[id] ? { ...cs, [id]: f(cs[id]) } : cs))
  const fill = (id: string, tr: TranscribeResult) =>
    patch(id, c => ({ ...c, turns: c.turns.map((t, i) => (i === c.turns.length - 1 ? { ...t, tr } : t)) }))

  /** 고객 말소리를 틀고 끝날 때까지 기다린다 */
  function play(id: string, turn: 1 | 2) {
    const el = audioRef.current
    if (!el) return Promise.resolve()
    el.src = `/api/bank/${id}/audio?turn=${turn}`
    return new Promise<void>(done => {
      const stop = () => { window.clearTimeout(timer); el.onended = null; done() }
      const timer = window.setTimeout(stop, 12000)
      el.onended = stop
      void el.play().catch(stop)
    })
  }

  /** 고객 말소리를 틀면서 그 자리에서 받아 적는다 */
  async function hear(s: BankScenario, turn: 1 | 2) {
    const playing = play(s.id, turn)
    const audio = await fetch(`/api/bank/${s.id}/audio?turn=${turn}`).then(r => (r.ok ? r.blob() : undefined))
    const tr = await api.transcribe({
      audio, audioName: audio ? `${s.id}_${turn}.mp3` : undefined, text: audio ? undefined : (turn === 1 ? s.line : s.reply_line),
      region: s.region, isElderly: true, sim: 'assist',
      preLoudnorm: false, preVad: true, preTempo: false, preDenoise: false, preClarity: false, unclearSpeech: false,
    })
    fill(s.id, tr)
    await playing
    return tr
  }

  async function step(f: () => Promise<void>) {
    setBusy(true); setError('')
    try { await f() } catch (e) { setError(errMsg(e)) } finally { setBusy(false) }
  }

  /** 전화를 받는다: 상담사 인사 → 고객 첫 말 */
  async function answer(s: BankScenario) {
    setPick(s.id); setReveal(false)
    if (calls[s.id] || busy) return
    setCalls(cs => ({ ...cs, [s.id]: { stage: 'listen', turns: [{ who: 'agent', at: now(), text: GREET }, { who: 'customer', at: now(), audio: 1 }] } }))
    await step(async () => {
      const tr = await hear(s, 1)
      const route = await api.bankRoute(tr.run_id)
      patch(s.id, c => ({ ...c, route, stage: 'ask' }))
    })
  }

  /** 들어줘요가 추천한 확인 질문을 보낸다 → 고객이 답한다 */
  async function askCheck(s: BankScenario, text: string) {
    const more = !!s.has_reply_audio
    patch(s.id, c => ({ ...c, stage: more ? 'listen' : 'close', turns: [...c.turns, { who: 'agent', at: now(), text }, ...(more ? [{ who: 'customer' as const, at: now(), audio: 2 as const }] : [])] }))
    if (!more) return
    await step(async () => {
      await hear(s, 2)
      patch(s.id, c => ({ ...c, stage: 'close' }))
    })
  }

  /** 답지 없이: 알아듣지 못해 다시 여쭙는다 → 고객이 같은 말을 되풀이한다 */
  async function askAgain(s: BankScenario) {
    const first = calls[s.id]?.turns.find(t => t.tr)?.tr
    patch(s.id, c => ({ ...c, stage: 'listen', turns: [...c.turns, { who: 'agent', at: now(), text: AGAIN }, { who: 'customer', at: now(), audio: 1 }] }))
    await step(async () => {
      await play(s.id, 1)
      if (first) fill(s.id, first)
      patch(s.id, c => ({ ...c, stage: 'ask' }))
    })
  }

  /** 통화 녹음을 연다: 올린 파일이거나 녹음 폴더(../음성/통화사례)에 둔 파일 */
  async function openRec(src: File | string) {
    audioRef.current?.pause()
    setError('')
    try {
      const file = typeof src === 'string'
        ? new File([await fetch(`/api/desk/recordings/${encodeURIComponent(src)}`).then(r => { if (!r.ok) throw new Error('녹음 파일을 열지 못했습니다'); return r.blob() })], src)
        : src
      setRec(file); setPick(REC)
    } catch (e) { setError(errMsg(e)) }
  }

  const close = (s: BankScenario, text: string) =>
    patch(s.id, c => ({ ...c, stage: 'done', turns: [...c.turns, { who: 'agent', at: now(), text }] }))

  // 주소로 바로 열기 (발표 중 바로 가기 · 화면 점검)
  const q = new URLSearchParams(window.location.search)
  useEffect(() => {
    if (!data || auto.current) return
    auto.current = true
    if (q.get('on') === '0') setOn(false)
    const s = data.scenarios.find(x => x.id === q.get('call'))
    if (s) void answer(s)
    if (q.get('live')) setPick(LIVE)
    if (q.get('rec')) void api.deskRecordings().then(names => { if (names[0]) void openRec(names[0]) }).catch(() => undefined)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [data])

  if (error && !data) return <p className="error" role="alert">{error}</p>
  if (!data) return <p className="ws-wait" role="status"><span className="spinner" aria-hidden="true" />불러오는 중…</p>

  const scenario = data.scenarios.find(s => s.id === pick)
  const task = (id: string | null | undefined) => data.tasks.find(t => t.id === id)
  const first = call?.turns.find(t => t.tr)?.tr
  const route = call?.route ? (on ? call.route.b : call.route.a) : undefined
  const state = (s: BankScenario) => (saved[s.id] ? '기록 저장' : calls[s.id] ? STAGE_NAME[calls[s.id].stage] : '대기 중')
  const check = first?.assist?.check || '말씀하신 내용을 제가 맞게 들었는지 확인하겠습니다.'
  const closing = route?.task
    ? `네, ${task(route.task)?.title} 도와드리겠습니다. 먼저 본인 확인을 하겠습니다.`
    : '네, 담당 업무를 확인해 드리겠습니다. 잠시만 기다려 주세요.'

  return (
    <div className="desk">
      <audio ref={audioRef} preload="auto" />
      <aside className="desk-queue" aria-label="걸려 온 전화">
        <h2>걸려 온 전화</h2>
        {data.scenarios.map(s => (
          <button key={s.id} type="button" disabled={busy && pick !== s.id} aria-pressed={pick === s.id}
            className={'desk-caller' + (pick === s.id ? ' on' : '') + (calls[s.id] ? '' : ' ring')} onClick={() => void answer(s)}>
            <span className="desk-caller-who"><Icon name="speaker" size={20} />{s.who}</span>
            <span className="desk-caller-no">{PHONE[s.id] ?? '010-****-0000'} · {s.region_name}</span>
            <span className="desk-chip">{state(s)}</span>
          </button>
        ))}
        {recs.map(name => (
          <button key={name} type="button" disabled={busy} aria-pressed={pick === REC && rec?.name === name}
            className={'desk-caller rec' + (pick === REC && rec?.name === name ? ' on' : '')} onClick={() => void openRec(name)}>
            <span className="desk-caller-who"><Icon name="speaker" size={20} />통화 녹음</span>
            <span className="desk-caller-no">{name}</span>
          </button>
        ))}
        <button type="button" disabled={busy} aria-pressed={pick === LIVE}
          className={'desk-caller rec live' + (pick === LIVE ? ' on' : '')} onClick={() => { audioRef.current?.pause(); setPick(LIVE) }}>
          <span className="desk-caller-who"><i className="desk-live-dot" aria-hidden="true" />실제 통화</span>
        </button>
        <label className={'desk-caller rec up' + (busy ? ' off' : '')}>
          <input type="file" accept="audio/*,.mp3,.m4a,.wav,.ogg,.webm,.flac" disabled={busy} hidden
            onChange={e => { const f = e.target.files?.[0]; e.target.value = ''; if (f) void openRec(f) }} />
          <span className="desk-caller-who">＋ 녹음 올리기</span>
        </label>
      </aside>

      {pick === LIVE ? <LiveCall on={on} onToggle={() => setOn(v => !v)} /> : pick === REC && rec ? <RecordedCall file={rec} on={on} onToggle={() => setOn(v => !v)} /> : <div className={'desk-win' + (on ? ' on' : '')}>
        <div className="desk-win-bar">
          <b>들어줘요 상담 어드바이저</b>
          <span>상담사에게만 보이는 화면 · 목소리는 AI로 만든 것이고 번호는 꾸민 것입니다 <a href="/lab">실험 도구</a></span>
        </div>
        <section className="desk-call" aria-label="실시간 상담">
          <div className="desk-pane-head">
            <h2>실시간 상담</h2>
            {scenario && call && <span className="desk-with">{sir(scenario.who)} · {PHONE[scenario.id]} · {scenario.region_name}</span>}
          </div>
          {scenario && call
            ? <>
              <div ref={chatRef} className="desk-chat" aria-live="polite">
                <p className="desk-line">통화가 연결되었습니다</p>
                {call.turns.map((t, i) => t.who === 'agent'
                  ? <div key={i} className="desk-msg agent">
                    <div className="desk-row"><time>{t.at}</time><p className="desk-bubble">{t.text}</p></div>
                  </div>
                  : <div key={i} className="desk-msg customer">
                    <span className="desk-who">{sir(scenario.who)}
                      {t.tr && <button type="button" className="desk-replay" onClick={() => void play(scenario.id, t.audio ?? 1)}>다시 듣기</button>}
                    </span>
                    <div className="desk-row"><Said tr={t.tr} on={on} /><time>{t.at}</time></div>
                  </div>)}
                {call.stage === 'done' && <p className="desk-line">통화가 끝났습니다</p>}
              </div>
              {error && <p className="error" role="alert">{error}</p>}
              <Reply call={call} on={on} busy={busy} check={check} closing={closing}
                auto={q.get('auto') === '1'}
                onCheck={() => void askCheck(scenario, check)} onAgain={() => void askAgain(scenario)} onClose={() => close(scenario, closing)} />
              <div className="desk-reveal">
                <button type="button" className="desk-replay" onClick={() => setReveal(v => !v)}>{reveal ? '대본 가리기' : '고객이 실제로 한 말 보기'}</button>
                {reveal && <p><b>“{scenario.line}”</b> 원한 업무: {task(scenario.expected)?.title}</p>}
              </div>
            </>
            : <div className="desk-empty">
              <h1>전화를 기다리는 중입니다</h1>
              <p>위에서 전화를 받으면 고객과 상담사의 말이 여기에 대화로 적힙니다.</p>
            </div>}
        </section>

        <section className="desk-work" aria-label="상담 Assist">
          <div className="desk-pane-head">
            <h2>상담 Assist</h2>
            <button type="button" role="switch" aria-checked={on} className={'desk-switch' + (on ? ' on' : '')} onClick={() => setOn(v => !v)}>
              <span className="desk-switch-knob" aria-hidden="true" />
              들어줘요 {on ? '켬' : '끔'}
            </button>
          </div>
          {!scenario || !call
            ? <p className="desk-idle">통화가 시작되면 고객 말의 뜻과 맞는 업무 안내가 여기에 뜹니다.</p>
            : first && call.route
              ? <>
                {on
                  ? first.assist?.gist && <div className="card desk-gist"><span className="lbl">고객 용건 요점</span><p>{first.assist.gist}</p></div>
                  : <p className="desk-idle">들어줘요가 꺼져 있습니다. 받아 적은 글 그대로 업무를 찾습니다.</p>}
                <Guide t={task(route?.task)} ok={route?.task === scenario.expected} />
                <Note key={scenario.id + (on ? 'b' : 'a')} tr={first} taskId={on ? call.route.b.task : null} on={on} tasks={data.tasks}
                  done={!!saved[scenario.id]} onSave={() => setSaved(v => ({ ...v, [scenario.id]: true }))} />
              </>
              : <p className="ws-wait" role="status"><span className="spinner" aria-hidden="true" />고객 말을 듣고 있습니다…</p>}
        </section>
      </div>}
    </div>
  )
}

/** 고객 말풍선. 듣는 동안은 물결, 받아 적힌 글이 한 글자씩 나타나고, 다 적히면 잠시 뒤 풀이가 붙는다 */
function Said({ tr, on }: { tr?: TranscribeResult; on: boolean }) {
  const [n, setN] = useState(0)
  const [ready, setReady] = useState(false)
  const raw = tr ? tr.a.text || '(인식된 내용 없음)' : ''
  const typed = !!tr && n >= raw.length
  useEffect(() => {
    if (!tr) return
    const id = window.setInterval(() => setN(v => v + 1), 55)
    const stop = window.setTimeout(() => window.clearInterval(id), 55 * (raw.length + 2))
    return () => { window.clearInterval(id); window.clearTimeout(stop) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tr])
  useEffect(() => {
    if (!typed) return
    const t = window.setTimeout(() => setReady(true), 800)
    return () => window.clearTimeout(t)
  }, [typed])
  const wave = <span className="desk-wave" aria-hidden="true"><i /><i /><i /><i /></span>
  if (!tr) return <div className="desk-bubble wait">{wave}듣는 중…</div>
  if (!typed) return <div className="desk-bubble">{raw.slice(0, n)}<span className="desk-caret" aria-hidden="true" /></div>
  if (!on) return <div className="desk-bubble">{raw}</div>
  if (!ready) return <div className="desk-bubble">{raw}<span className="desk-analyzing">분석 중…</span></div>
  const glossary = tr.assist?.glossary ?? []
  const d = tr.a.text === tr.b.dialect_text ? null : charDiff(tr.a.text, tr.b.dialect_text)
  return (
    <div className="desk-bubble on">
      <p className="desk-said"><Marked text={tr.b.dialect_text} glossary={glossary} /></p>
      <p className="desk-std"><b>표준어</b> {tr.b.standard_text || '(없음)'}</p>
      {d && <p className="desk-was"><b>보정 전</b> <Segs segs={d.a} kind="a" /></p>}
    </div>
  )
}

/** 상담사가 다음에 할 말. 켜면 추천 답변을 눌러 보내고, 끄면 다시 여쭐 수밖에 없다 */
function Reply({ call, on, busy, check, closing, auto, onCheck, onAgain, onClose }: {
  call: Call; on: boolean; busy: boolean; check: string; closing: string; auto: boolean
  onCheck: () => void; onAgain: () => void; onClose: () => void
}) {
  const next = busy ? null : call.stage === 'ask' && on ? onCheck : call.stage === 'close' ? onClose : null
  useEffect(() => {
    if (!auto || !next) return
    const t = window.setTimeout(next, 1500)
    return () => window.clearTimeout(t)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [auto, call.stage, busy])
  if (call.stage === 'listen') return <div className="desk-reply"><p className="hint">고객이 말하고 있습니다…</p></div>
  if (call.stage === 'done') return <div className="desk-reply"><p className="hint">통화를 마쳤습니다. 오른쪽 상담 기록을 읽고 저장하세요.</p></div>
  if (call.stage === 'ask' && !on) {
    return (
      <div className="desk-reply">
        <div><span className="lbl">상담사가 할 말</span><p>적힌 글로는 용건을 알 수 없습니다.</p></div>
        <button type="button" className="btn" disabled={busy} onClick={onAgain}>다시 여쭙기</button>
      </div>
    )
  }
  const text = call.stage === 'ask' ? check : closing
  return (
    <div className="desk-reply on">
      <div><span className="lbl">추천 답변 {call.stage === 'ask' && <span className="ai-tag">AI · 확인 질문</span>}</span><p>{text}</p></div>
      <button type="button" className="btn primary" disabled={busy} onClick={call.stage === 'ask' ? onCheck : onClose}>이렇게 말하기</button>
    </div>
  )
}

/** 고객 말로 자동으로 찾은 업무 안내와 처리 순서 */
function Guide({ t, ok }: { t: BankTask | undefined; ok: boolean }) {
  return (
    <div className={'card desk-guide ' + (t && ok ? 'ok' : 'miss')}>
      <span className="lbl">자동으로 뜬 업무 안내</span>
      {t
        ? <>
          <p className="bank-task">{t.title}</p>
          <p>{t.snippet}</p>
          {!!t.steps?.length && <ol className="desk-steps">{t.steps.map(x => <li key={x}>{x}</li>)}</ol>}
        </>
        : <>
          <p className="bank-task">찾지 못함</p>
          <p>적힌 글로는 어느 업무인지 알 수 없습니다. 고객께 다시 여쭤봐야 합니다.</p>
        </>}
    </div>
  )
}

/** 통화 뒤에 남기는 상담 기록. 끄면 빈칸, 켜면 분석 내용으로 채운 초안 (상담사가 고쳐서 저장) */
function Note({ tr, taskId, on, tasks, done, onSave }: {
  tr: TranscribeResult; taskId: string | null; on: boolean; tasks: BankTask[]; done: boolean; onSave: () => void
}) {
  const [task, setTask] = useState(taskId ?? '')
  const [text, setText] = useState(on ? (tr.assist?.gist || tr.b.standard_text || '') : '')
  return (
    <div className="card desk-note">
      <div className="desk-note-head">
        <span className="lbl">상담 기록</span>
        {on ? <span className="ai-tag">AI 초안 · 읽고 고쳐서 저장</span> : <span className="desk-chip">직접 적기</span>}
      </div>
      <label>용건
        <select value={task} onChange={e => setTask(e.target.value)}>
          <option value="">고르세요</option>
          {tasks.map(t => <option key={t.id} value={t.id}>{t.title}</option>)}
        </select>
      </label>
      <label>고객 말씀
        <textarea rows={2} value={text} onChange={e => setText(e.target.value)} placeholder="상담사가 통화 내용을 떠올려 직접 적습니다" />
      </label>
      <button type="button" className="btn primary" disabled={!task || !text.trim()} onClick={onSave}>
        {done ? '저장했습니다' : '확인하고 저장'}
      </button>
    </div>
  )
}
