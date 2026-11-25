import { useCallback, useEffect, useRef, useState } from 'react'
import { ApiError, api } from './api'
import type { WsConfig, WsSurveyResults } from './api'
import { Icon } from './parts'

const errText = (e: unknown) => (e instanceof Error ? e.message : String(e))
const MAX_COMMENT = 1000

/** /workshop/survey : 익명 설문 (1~5점 + 남길 말) */
export function WorkshopSurvey({ nav }: { nav: (to: string) => void }) {
  const [config, setConfig] = useState<WsConfig | null>(null)
  const [answers, setAnswers] = useState<Record<string, number>>({})
  const [comment, setComment] = useState('')
  const [missing, setMissing] = useState<string[]>([])
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState(false)
  const formRef = useRef<HTMLFormElement>(null)

  useEffect(() => { api.wsConfig().then(setConfig).catch(e => setError(errText(e))) }, [])

  const ids = config?.survey.groups.flatMap(g => g.questions.map(q => q.id)) ?? []

  function pick(id: string, v: number) {
    setAnswers(a => ({ ...a, [id]: v }))
    setMissing(m => m.filter(x => x !== id))
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault()
    const notYet = ids.filter(id => !answers[id])
    setMissing(notYet)
    if (notYet.length) {
      setError(`아직 고르지 않은 질문이 ${notYet.length}개 있어요. 빨간 표시가 있는 질문을 골라 주세요.`)
      formRef.current?.querySelector(`[data-q="${notYet[0]}"]`)?.scrollIntoView({ behavior: 'smooth', block: 'center' })
      return
    }
    setBusy(true)
    setError('')
    try {
      await api.wsSurvey({ answers, comment: comment.trim() || undefined })
      setDone(true)
      window.scrollTo(0, 0)
    } catch (err) {
      setError(errText(err))
    } finally {
      setBusy(false)
    }
  }

  const back = (
    <p className="center">
      <a className="btn" href="/workshop" onClick={e => { e.preventDefault(); nav('/workshop'); window.scrollTo(0, 0) }}>
        실습 화면으로 돌아가기
      </a>
    </p>
  )

  if (done) {
    return (
      <div className="ws">
        <section className="card ws-thanks" role="status">
          <Icon name="check" size={40} />
          <h1>응답해 주셔서 고맙습니다!</h1>
          <p className="hint">설문이 잘 보내졌어요.</p>
        </section>
        {back}
      </div>
    )
  }

  return (
    <form className="ws ws-survey" onSubmit={submit} ref={formRef} noValidate>
      <p className="ws-notice">진행자가 안내한 뒤에 제출해 주세요. 이름은 받지 않습니다.</p>
      <h1>워크숍 설문</h1>
      {config?.survey.groups.map(g => (
        <section key={g.name} className="card ws-step">
          <h2 className="ws-group">{g.name}</h2>
          {g.questions.map((q, i) => (
            <fieldset key={q.id} data-q={q.id} className={'ws-q' + (missing.includes(q.id) ? ' missing' : '')}>
              <legend>{i + 1}. {q.text}</legend>
              <div className="ws-scale">
                {config.survey.scale.map(s => (
                  <label key={s.value} className={'ws-scale-opt' + (answers[q.id] === s.value ? ' on' : '')}>
                    <input type="radio" name={q.id} value={s.value} checked={answers[q.id] === s.value}
                      onChange={() => pick(q.id, s.value)} />
                    <b>{s.value}</b>
                    <small>{s.label}</small>
                  </label>
                ))}
              </div>
              {missing.includes(q.id) && <p className="ws-missing">이 질문을 골라 주세요</p>}
            </fieldset>
          ))}
        </section>
      ))}
      {config && (
        <section className="card ws-step">
          <label className="ws-comment">
            <span>하고 싶은 말 <small>(선택)</small></span>
            <textarea value={comment} maxLength={MAX_COMMENT} rows={4} onChange={e => setComment(e.target.value)}
              placeholder="좋았던 점, 아쉬웠던 점을 자유롭게 적어 주세요" />
            <small>{comment.length}/{MAX_COMMENT}자</small>
          </label>
        </section>
      )}
      {error && (
        <div className="error" role="alert"><Icon name="alert" /><span>{error}</span></div>
      )}
      {config && <button type="submit" className="big" disabled={busy}>{busy ? '보내는 중…' : '제출하기'}</button>}
      {back}
    </form>
  )
}

/** /workshop/results : 진행자 PC 에서만 보는 설문 결과 (10초마다 새로 불러옴) */
export function WorkshopResults() {
  const [data, setData] = useState<WsSurveyResults | null>(null)
  const [error, setError] = useState('')
  const [forbidden, setForbidden] = useState(false)

  const load = useCallback(() => {
    api.wsSurveyResults()
      .then(d => { setData(d); setError(''); setForbidden(false) })
      .catch(e => {
        if (e instanceof ApiError && e.status === 403) setForbidden(true)
        else setError(errText(e))
      })
  }, [])

  useEffect(() => {
    load()
    const t = window.setInterval(load, 10000)
    return () => window.clearInterval(t)
  }, [load])

  if (forbidden) {
    return (
      <div className="ws">
        <section className="card ws-thanks">
          <h1>설문 결과는 진행자 PC에서만 볼 수 있어요</h1>
          <p className="hint">참가자 휴대폰에서는 결과를 볼 수 없어요. 진행자 PC 화면을 봐 주세요.</p>
        </section>
      </div>
    )
  }

  const groups = data ? [...new Set(data.questions.map(q => q.group))] : []
  return (
    <div className="ws ws-results">
      <div className="summary-head">
        <h1>설문 결과</h1>
        <button className="btn" onClick={load}><Icon name="refresh" size={20} />새로고침</button>
      </div>
      {error && <div className="error" role="alert"><Icon name="alert" /><span>{error}</span></div>}
      {data && (
        <>
          <p className="ws-count">응답 <strong>{data.count}</strong>명 <small>(10초마다 새로 불러와요)</small></p>
          {groups.map(g => (
            <section key={g} className="card ws-step">
              <h2 className="ws-group">{g}</h2>
              {data.questions.filter(q => q.group === g).map(q => {
                const max = Math.max(1, ...q.distribution)
                return (
                  <div key={q.id} className="ws-res-q">
                    <p className="ws-res-text">{q.text}</p>
                    <p className="ws-avg">평균 <strong>{q.average == null ? '-' : q.average.toFixed(1)}</strong>점 <small>/ 5점</small></p>
                    <ul className="ws-bars">
                      {[5, 4, 3, 2, 1].map(v => (
                        <li key={v}>
                          <span className="ws-bar-lbl">{v}점</span>
                          <span className="ws-bar"><span style={{ width: `${(q.distribution[v - 1] / max) * 100}%` }} /></span>
                          <span className="ws-bar-n">{q.distribution[v - 1]}명</span>
                        </li>
                      ))}
                    </ul>
                  </div>
                )
              })}
            </section>
          ))}
          <section className="card ws-step">
            <h2 className="ws-group">남긴 말 <small>({data.comments.length}개)</small></h2>
            {data.comments.length === 0
              ? <p className="hint">아직 남긴 말이 없어요.</p>
              : <ul className="ws-comments">{data.comments.map((c, i) => <li key={i}>{c}</li>)}</ul>}
          </section>
        </>
      )}
    </div>
  )
}
