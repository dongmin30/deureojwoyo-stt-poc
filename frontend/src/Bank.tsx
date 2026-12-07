import { useEffect, useRef, useState } from 'react'
import { api } from './api'
import type { BankData, BankRoute, BankScenario, TranscribeResult } from './api'
import { Marked } from './Assist'
import { charDiff } from './diff'
import { Icon, Logo, Segs, ThemeToggle, speak } from './parts'

// 은행 상담원 시뮬레이션 (/bank): 같은 통화를 왼쪽 '보정 없이'와 오른쪽 '들어줘요'로 나눠 보여 준다.
// 양쪽 글을 똑같은 업무 안내 검색에 넣고, 고객이 원한 업무가 떴는지로 '문제 발생 / 해결'을 가린다.

interface Run { scenario: BankScenario; tr: TranscribeResult; route: { a: BankRoute; b: BankRoute } }

const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e))

export function BankTop({ mock, sub = '은행 상담원 시뮬레이션' }: { mock: boolean; sub?: string }) {
  return (
    <>
      <header className="topbar">
        <div className="topbar-in ws-top">
          <a className="brand" href="/"><Logo size={30} /><span>들어줘요</span></a>
          <span className="ws-top-sub">{sub}</span>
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

export default function Bank() {
  const [data, setData] = useState<BankData | null>(null)
  const [error, setError] = useState('')
  const [pick, setPick] = useState('')
  const [busy, setBusy] = useState(false)
  const [run, setRun] = useState<Run | null>(null)
  const audioRef = useRef<HTMLAudioElement>(null)
  const resultRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    api.bank().then(d => { setData(d); setPick(d.scenarios[0]?.id ?? '') }).catch(e => setError(errMsg(e)))
  }, [])

  if (error && !data) return <p className="error" role="alert">{error}</p>
  if (!data) return <p className="ws-wait" role="status"><span className="spinner" aria-hidden="true" />불러오는 중…</p>

  const scenario = data.scenarios.find(s => s.id === pick)
  const taskName = (id: string | null) => data.tasks.find(t => t.id === id)?.title ?? ''

  async function call() {
    if (!scenario) return
    setBusy(true); setError(''); setRun(null)
    // 통화가 연결되면 고객 목소리가 바로 들린다 (음성 파일이 없으면 브라우저가 대본을 읽는다)
    if (scenario.has_audio) void audioRef.current?.play().catch(() => undefined)
    else speak(scenario.line)
    try {
      const audio = scenario.has_audio
        ? await fetch(`/api/bank/${scenario.id}/audio`).then(r => (r.ok ? r.blob() : undefined)) : undefined
      const tr = await api.transcribe({
        audio, audioName: audio ? `${scenario.id}.mp3` : undefined, text: audio ? undefined : scenario.line,
        region: scenario.region, isElderly: true, sim: 'assist',
        preLoudnorm: false, preVad: true, preTempo: false, preDenoise: false, preClarity: false, unclearSpeech: false,
      })
      const route = await api.bankRoute(tr.run_id)
      setRun({ scenario, tr, route })
      window.setTimeout(() => resultRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 50)
    } catch (e) {
      setError(errMsg(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="bank">
      <section className="card bank-pick" aria-label="통화 고르기">
        <h1>같은 전화, 화면이 다르면 응대가 달라집니다</h1>
        <p className="hint">고객을 고르고 통화를 시작하세요. 왼쪽은 그대로 받아 적은 화면, 오른쪽은 들어줘요를 켠 화면입니다. 목소리는 AI로 만든 것입니다.</p>
        <div className="bank-callers" role="radiogroup" aria-label="고객">
          {data.scenarios.map(s => (
            <button key={s.id} type="button" role="radio" aria-checked={pick === s.id} disabled={busy}
              className={'ws-sentence bank-caller' + (pick === s.id ? ' on' : '')} onClick={() => { setPick(s.id); setRun(null) }}>
              <span className="ws-sentence-no">{s.who} · {s.region_name}</span>
              {s.title}
            </button>
          ))}
        </div>
        {scenario && (
          <div className="bank-call">
            <button className="btn primary big" disabled={busy} onClick={() => void call()}>
              <Icon name="speaker" size={22} />{busy ? '통화 중…' : '통화 시작'}
            </button>
            {scenario.has_audio
              ? <audio ref={audioRef} key={scenario.id} controls preload="auto" src={`/api/bank/${scenario.id}/audio`} />
              : <span className="hint">음성 파일이 없어 브라우저 목소리로 읽어요.</span>}
          </div>
        )}
        {busy && <p className="ws-wait" role="status"><span className="spinner" aria-hidden="true" />두 화면이 고객 말을 받아 적는 중…</p>}
        {error && <p className="error" role="alert">{error}</p>}
      </section>

      {run && <Result run={run} taskName={taskName} ref_={resultRef} />}
    </div>
  )
}

function Result({ run, taskName, ref_ }: { run: Run; taskName: (id: string | null) => string; ref_: React.RefObject<HTMLDivElement> }) {
  const { scenario, tr, route } = run
  const assist = tr.assist ?? { glossary: [], gist: '', check: '', ms: 0 }
  const want = scenario.expected
  const d = tr.a.text === tr.b.dialect_text ? null : charDiff(tr.a.text, tr.b.dialect_text)
  const gist = assist.gist && assist.gist !== tr.b.standard_text ? assist.gist : ''
  // 말뜻 추정 질문(tr.b.intent)은 생활 민원 문서에서 주제를 찾아 은행 통화와 맞지 않는다. 상담원 화면용 질문만 쓴다
  const ask = assist.check
  const okA = route.a.task === want
  const okB = route.b.task === want
  return (
    <div ref={ref_} className="bank-result">
      <p className="bank-want"><b>고객이 원한 것</b> {taskName(want)} <span>대본: “{scenario.line}”</span></p>
      <section className="cols assist-cols" aria-label="두 화면 비교">
        <article className="side a">
          <div className="side-head">
            <span className="tag" aria-hidden="true">✕</span>
            <h2>보정 없이</h2>
            <span className="side-sub">그대로 받아 적은 화면</span>
            <span className="side-meta">{Math.round(tr.a.ms)}ms</span>
          </div>
          <div className="heard">
            <span className="lbl">상담원 화면에 뜬 글</span>
            <p className="said">{d ? <Segs segs={d.a} kind="a" /> : tr.a.text || '(인식된 내용 없음)'}</p>
            <Guide route={route.a} ok={okA} want={taskName(want)} name={taskName(route.a.task)} />
          </div>
        </article>

        <article className="side b">
          <div className="side-head">
            <span className="tag" aria-hidden="true">✓</span>
            <h2>들어줘요</h2>
            <span className="side-sub">보정을 켠 화면</span>
            <span className="side-meta">{Math.round(tr.b.ms + assist.ms)}ms</span>
          </div>
          <div className="heard">
            <span className="lbl">상담원 화면에 뜬 글 (사투리 풀이)</span>
            <p className="said"><Marked text={tr.b.dialect_text} glossary={assist.glossary} /></p>
            <p className="std-big"><b>표준어</b> {tr.b.standard_text || '(없음)'}</p>
            {gist && <p className="gist"><b>요점</b> {gist} <span className="ai-tag">AI</span></p>}
            {ask && <p className="intent-q"><b>확인 질문</b> {ask}</p>}
            <Guide route={route.b} ok={okB} want={taskName(want)} name={taskName(route.b.task)} />
            <p className="ai-note">요점·확인 질문은 AI가 만든 것이에요. 고객께 한 번 더 확인하고 응대하세요.</p>
          </div>
        </article>
      </section>
      <p className={'bank-summary ' + (okB && !okA ? 'win' : okA === okB ? 'same' : 'lose')} aria-live="polite">
        {okB && !okA && '보정 없이는 맞는 업무가 뜨지 않았고, 들어줘요를 켜자 고객이 원한 업무가 떴습니다.'}
        {okA && okB && '이번 통화는 두 화면 모두 맞는 업무가 떴습니다. 달라진 것은 상담원이 읽는 글입니다.'}
        {!okA && !okB && '이번 통화는 두 화면 모두 맞는 업무를 찾지 못했습니다. 상담원이 다시 여쭤봐야 합니다.'}
        {okA && !okB && '이번 통화는 보정 없는 쪽만 맞는 업무가 떴습니다. 보정이 오히려 글을 바꾼 경우입니다.'}
      </p>
      <p className="hint">두 화면은 같은 업무 안내 검색을 씁니다. 다른 것은 검색에 들어간 글뿐입니다(왼쪽은 받아 적은 글, 오른쪽은 표준어 문장과 요점).</p>
    </div>
  )
}

/** 화면에 자동으로 뜬 업무 안내와, 그것이 고객이 원한 업무인지 */
function Guide({ route, ok, want, name }: { route: BankRoute; ok: boolean; want: string; name: string }) {
  return (
    <div className={'bank-guide ' + (ok ? 'ok' : 'miss')}>
      <span className="lbl">자동으로 뜬 업무 안내</span>
      <p className="bank-task">{route.task ? name : '찾지 못함'}</p>
      <p className="bank-verdict">
        {ok ? '✓ 고객이 원한 업무입니다'
          : route.task ? `✕ 문제 발생: 고객은 '${want}'를 원했는데 다른 업무로 안내됩니다`
            : '✕ 문제 발생: 무슨 업무인지 찾지 못해 고객이 다시 말해야 합니다'}
      </p>
    </div>
  )
}
