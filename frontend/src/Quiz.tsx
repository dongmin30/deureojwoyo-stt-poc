import { useEffect, useRef, useState } from 'react'
import { api } from './api'
import type { QuizData, QuizProblem, TranscribeResult } from './api'
import { Marked } from './Assist'
import { Icon, Logo, ThemeToggle, speak } from './parts'

// 상담사 답지 체험 (/quiz): 상담사가 되어 어르신 말을 듣고 먼저 답한 뒤, 들어줘요의 답지를 보고 다시 답한다.

type Step = 'first' | 'loading' | 'second' | 'done'
interface Mark { first: number; second: number; sheet: TranscribeResult }

const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e))

export function QuizTop({ mock }: { mock: boolean }) {
  return (
    <>
      <header className="topbar">
        <div className="topbar-in ws-top">
          <a className="brand" href="/"><Logo size={30} /><span>들어줘요</span></a>
          <span className="ws-top-sub">상담사 답지</span>
          <div className="top-right"><ThemeToggle /></div>
        </div>
      </header>
      {mock && (
        <div className="mock-banner" role="note">
          <span aria-hidden="true">⚠</span>
          <p><b>시험 모드:</b> 지금은 실제 AI 없이 정해진 예시로 답지를 만들어요.</p>
        </div>
      )}
    </>
  )
}

export default function Quiz() {
  const [data, setData] = useState<QuizData | null>(null)
  const [error, setError] = useState('')
  const [at, setAt] = useState(-1) // -1: 시작 화면, problems.length: 결과 화면
  const [step, setStep] = useState<Step>('first')
  const [first, setFirst] = useState<number | null>(null)
  const [second, setSecond] = useState<number | null>(null)
  const [sheet, setSheet] = useState<TranscribeResult | null>(null)
  const [marks, setMarks] = useState<Record<string, Mark>>({})
  const topRef = useRef<HTMLDivElement>(null)

  useEffect(() => { api.quiz().then(setData).catch(e => setError(errMsg(e))) }, [])

  if (error && !data) return <p className="error" role="alert">{error}</p>
  if (!data) return <p className="ws-wait" role="status"><span className="spinner" aria-hidden="true" />불러오는 중…</p>

  const problems = data.problems
  const p: QuizProblem | undefined = problems[at]

  const open = (i: number) => {
    setAt(i); setStep('first'); setFirst(null); setSecond(null); setSheet(null); setError('')
    window.speechSynthesis?.cancel()
    window.setTimeout(() => topRef.current?.scrollIntoView({ block: 'start' }), 0)
  }

  async function showSheet() {
    if (!p || first == null) return
    setStep('loading'); setError('')
    try {
      // 녹음이 있으면 실제로 받아 적고, 없으면 문장을 받아 적었다 치고 풀이만 만든다
      const audio = p.has_audio ? await fetch(`/api/quiz/${p.id}/audio`).then(r => (r.ok ? r.blob() : undefined)) : undefined
      const tr = await api.transcribe({
        audio, audioName: audio ? `${p.id}.wav` : undefined, text: audio ? undefined : p.line,
        region: p.region, isElderly: true, sim: 'assist',
        preLoudnorm: false, preVad: true, preTempo: false, preDenoise: false, preClarity: false, unclearSpeech: false,
      })
      setSheet(tr); setStep('second')
    } catch (e) {
      setError(errMsg(e)); setStep('first')
    }
  }

  function grade() {
    if (!p || first == null || second == null || !sheet) return
    setMarks(m => ({ ...m, [p.id]: { first, second, sheet } }))
    setStep('done')
  }

  if (at < 0) {
    return (
      <div className="ws quiz" ref={topRef}>
        <section className="card ws-intro">
          <p className="ws-top-sub">최종발표 체험</p>
          <h1>{data.motto || '상담사에게 믿을 수 있는 답지 한 장'}</h1>
          <p>전화 상담사가 되어 어르신 말을 듣습니다. 문제마다 두 번 답합니다.</p>
          <ol className="quiz-how">
            <li><b>먼저 혼자</b> 듣고 답합니다.</li>
            <li><b>답지를 펼쳐</b> 들어줘요가 적어 준 풀이를 봅니다.</li>
            <li><b>다시 답하고</b> 정답을 확인합니다.</li>
          </ol>
          <p className="hint">답지는 답을 대신 정해 주지 않습니다. 사전에서 찾은 것과 AI가 만든 것을 나눠 보여 주고, 모를 때는 되묻자고 합니다.</p>
          <button className="btn primary big" onClick={() => open(0)}>시작하기 (문제 {problems.length}개)</button>
        </section>
      </div>
    )
  }

  if (!p) return <Result problems={problems} marks={marks} onAgain={() => { setMarks({}); open(0) }} />

  const done = step === 'done'
  const line = sheet && sheet.input_mode === 'audio' ? sheet.b.dialect_text : p.line

  return (
    <div className="ws quiz" ref={topRef}>
      <p className="quiz-progress">문제 {at + 1} / {problems.length} <span>{p.place}</span></p>

      <section className="card ws-step" aria-label="문제">
        <div className="step-head"><span className="step-no" aria-hidden="true">1</span><h2>어르신 말을 들어 보세요</h2></div>
        {p.has_audio
          ? <audio controls preload="none" src={`/api/quiz/${p.id}/audio`} />
          : (
            <>
              <p className="ws-read"><span>어르신 말 (들리는 그대로)</span>“{p.line}”</p>
              <button className="btn ws-play" onClick={() => speak(p.line)}><Icon name="speaker" size={20} />소리로 듣기</button>
            </>
          )}
        <h3 className="quiz-q">{p.question}</h3>
        <Choices problem={p} picked={first} onPick={step === 'first' ? setFirst : undefined} reveal={done} label="답지 없이" />
        {step === 'first' && (
          <button className="btn primary big" disabled={first == null} onClick={() => void showSheet()}>답지 펼치기</button>
        )}
        {step === 'loading' && <p className="ws-wait" role="status"><span className="spinner" aria-hidden="true" />답지를 만드는 중…</p>}
        {error && <p className="error" role="alert">{error}</p>}
      </section>

      {sheet && (
        <section className="ws-card after quiz-sheet" aria-label="들어줘요 답지">
          <h3>들어줘요 답지</h3>
          <Sheet tr={sheet} />
        </section>
      )}

      {sheet && (
        <section className="card ws-step" aria-label="다시 답하기">
          <div className="step-head"><span className="step-no" aria-hidden="true">2</span><h2>답지를 보고 다시 골라 주세요</h2></div>
          <h3 className="quiz-q">{p.question}</h3>
          <Choices problem={p} picked={second} onPick={step === 'second' ? setSecond : undefined} reveal={done} label="답지 보고" />
          {step === 'second' && <button className="btn primary big" disabled={second == null} onClick={grade}>정답 확인</button>}
        </section>
      )}

      {done && first != null && second != null && (
        <section className="card quiz-verdict" aria-live="polite">
          <p className="ws-verdict">
            답지 없이 <b className={first === p.answer ? 'ok' : 'miss'}>{first === p.answer ? '맞음' : '틀림'}</b>
            {' → '}답지 보고 <b className={second === p.answer ? 'ok' : 'miss'}>{second === p.answer ? '맞음' : '틀림'}</b>
          </p>
          <p><b>정답</b> {p.choices[p.answer]}</p>
          <p className="hint">어르신 말: “{line}”</p>
          <p>{p.why}</p>
          <button className="btn primary big" onClick={() => open(at + 1)}>
            {at + 1 < problems.length ? '다음 문제' : '결과 보기'}
          </button>
        </section>
      )}
    </div>
  )
}

function Choices({ problem, picked, onPick, reveal, label }: {
  problem: QuizProblem; picked: number | null; onPick?: (i: number) => void; reveal: boolean; label: string
}) {
  return (
    <div className="ws-sentences" role="radiogroup" aria-label={`${label} 고르기`}>
      {problem.choices.map((c, i) => {
        const state = reveal ? (i === problem.answer ? ' right' : i === picked ? ' wrong' : '') : ''
        return (
          <button key={i} type="button" role="radio" aria-checked={picked === i} disabled={!onPick}
            className={'ws-sentence quiz-choice' + (picked === i ? ' on' : '') + state} onClick={() => onPick?.(i)}>
            <span className="ws-sentence-no">{i + 1}{reveal && i === problem.answer ? ' · 정답' : ''}{picked === i ? ` · ${label} 고른 답` : ''}</span>
            {c}
          </button>
        )
      })}
    </div>
  )
}

/** 답지 한 장: 무엇이 사전에서 왔고 무엇을 AI가 만들었는지 나눠 보여 준다 */
function Sheet({ tr }: { tr: TranscribeResult }) {
  const assist = tr.assist ?? { glossary: [], gist: '', check: '', ms: 0 }
  const intent = tr.b.intent
  const unsure = !!intent && !intent.guess
  const gist = !unsure && assist.gist && assist.gist !== tr.b.standard_text ? assist.gist : ''
  const ask = intent?.question || assist.check
  return (
    <>
      <div className="quiz-row">
        <span className="quiz-tag">받아 적은 말</span>
        <p className="ws-text"><Marked text={tr.b.dialect_text} glossary={assist.glossary} /></p>
      </div>
      {assist.glossary.length > 0 && (
        <div className="quiz-row">
          <span className="quiz-tag dict">사전에서 찾음</span>
          <ul className="gloss" aria-label="사투리 풀이">
            {assist.glossary.map(g => <li key={g.word}><b>{g.word}</b> = {g.meaning}</li>)}
          </ul>
        </div>
      )}
      <div className="quiz-row">
        <span className="quiz-tag">표준어로</span>
        <p className="ws-text">{tr.b.standard_text || '(없음)'}</p>
      </div>
      {gist && (
        <div className="quiz-row">
          <span className="quiz-tag ai">AI가 만든 요점</span>
          <p>{gist}</p>
        </div>
      )}
      {intent && (
        <div className="quiz-row">
          <span className="quiz-tag ai">{unsure ? '짐작하지 않음' : `AI의 추정 · 확신 ${intent.confidence}`}</span>
          <p>{unsure ? '무엇을 가리키는지 말에 근거가 없어서 짐작하지 않았어요.' : intent.guess}</p>
        </div>
      )}
      {ask && (
        <div className="quiz-row quiz-ask">
          <span className="quiz-tag">이렇게 되물어 보세요</span>
          <p>{ask}</p>
        </div>
      )}
      <p className="ai-note">AI가 만든 부분은 틀릴 수 있어요. 어르신께 한 번 더 확인하고 응대하세요.</p>
    </>
  )
}

function Result({ problems, marks, onAgain }: { problems: QuizProblem[]; marks: Record<string, Mark>; onAgain: () => void }) {
  const rows = problems.map(p => ({ p, m: marks[p.id] })).filter(r => r.m)
  const before = rows.filter(r => r.m.first === r.p.answer).length
  const after = rows.filter(r => r.m.second === r.p.answer).length
  return (
    <div className="ws quiz">
      <section className="card ws-intro">
        <p className="ws-top-sub">결과</p>
        <h1>답지 없이 {before}개 → 답지 보고 {after}개 <small>(문제 {rows.length}개)</small></h1>
        <p>{after > before
          ? '같은 말을 들었는데, 답지 한 장이 있으니 더 많이 맞혔습니다.'
          : after === before
            ? '답지가 없어도 잘 알아들으셨네요. 답지는 헷갈릴 때 확인하는 용도로 쓰입니다.'
            : '답지를 보고 오히려 틀린 문제가 있습니다. 답지도 틀릴 수 있어서 확인 질문이 함께 나옵니다.'}</p>
      </section>
      <section className="card">
        <table className="quiz-table">
          <thead><tr><th>문제</th><th>답지 없이</th><th>답지 보고</th></tr></thead>
          <tbody>
            {rows.map(({ p, m }, i) => (
              <tr key={p.id}>
                <td><b>{i + 1}.</b> “{p.line}”<small>{p.choices[p.answer]}</small></td>
                <td className={m.first === p.answer ? 'ok' : 'miss'}>{m.first === p.answer ? '맞음' : '틀림'}</td>
                <td className={m.second === p.answer ? 'ok' : 'miss'}>{m.second === p.answer ? '맞음' : '틀림'}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <button className="btn big" onClick={onAgain}>처음부터 다시</button>
      </section>
    </div>
  )
}
