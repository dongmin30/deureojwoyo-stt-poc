import { useRef, useState } from 'react'
import type { ReactNode } from 'react'
import { api } from './api'
import type { Assist as AssistData, Case, KeywordScore, Region, TranscribeResult } from './api'
import InputPanel from './InputPanel'
import type { InputParams, Participant } from './InputPanel'
import { Audio, Icon, Progress, STAGES } from './parts'

// 사람 상담원 화면: 같은 어르신 말을 '시스템 없이(소리만)'와 '들어줘요 화면'으로 나란히 보여 준다.

interface Props {
  cases: Case[]
  regions: Region[]
  samples: string[]
  participant: Participant
  onParticipant: (p: Participant) => void
  onError: (msg: string) => void
}

interface Run { tr: TranscribeResult; caseId?: string }

const errMsg = (e: unknown) => (e instanceof Error ? e.message : String(e))

export default function Assist({ cases, regions, samples, participant, onParticipant, onError }: Props) {
  const [caseId, setCaseId] = useState('')
  const [freeText, setFreeText] = useState('')
  const [freeRegion, setFreeRegion] = useState('none')
  const [busy, setBusy] = useState(false)
  const [stage, setStage] = useState(0)
  const [times, setTimes] = useState<(number | null)[]>([])
  const [run, setRun] = useState<Run | null>(null)
  const progressRef = useRef<HTMLParagraphElement>(null)

  const sel = cases.find(c => c.id === caseId)
  const regionName = (id: string) => regions.find(r => r.id === id)?.name ?? '모름/표준어'
  const videos = cases.filter(c => c.url)
  const own = cases.filter(c => !c.url)

  async function go(p: Partial<InputParams> & { text?: string; region: string }, withCase: string | undefined) {
    onError('')
    setBusy(true)
    setStage(0)
    setTimes([])
    window.setTimeout(() => progressRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 50)
    const timer = window.setInterval(() => setStage(s => Math.min(s + 1, STAGES.length)), 1200)
    try {
      const tr = await api.transcribe({
        audio: p.audio, audioName: p.audioName, sample: p.sample, text: p.text, caseId: withCase,
        region: p.region, isElderly: p.isElderly ?? true, sim: 'assist', reference: p.reference || undefined,
        participantCode: participant.code || undefined, ageGroup: participant.age || undefined,
        participantRegion: participant.region || undefined,
        preLoudnorm: p.preLoudnorm ?? false, preVad: p.preVad ?? true, preTempo: p.preTempo ?? false,
        preDenoise: p.preDenoise ?? false, preClarity: p.preClarity ?? false, unclearSpeech: p.unclearSpeech ?? false,
      })
      setRun({ tr, caseId: withCase })
      const { preprocess, stt, correct, intent = 0 } = tr.b.steps_ms
      setTimes([tr.convert_ms, preprocess, stt, correct + intent, tr.assist?.ms ?? null])
    } catch (e) {
      onError(errMsg(e))
    } finally {
      window.clearInterval(timer)
      setBusy(false)
    }
  }

  const runCase = (mode: 'audio' | 'text') => {
    if (!sel) return
    // 녹음이 있으면 서버가 녹음을 쓴다. 대사로 하려면 문장을 직접 보낸다
    void go({ region: sel.region, text: mode === 'text' ? sel.caller_line : undefined }, sel.id)
  }

  const shownCase = run?.caseId ? cases.find(c => c.id === run.caseId) : undefined

  return (
    <>
      <section className="card assist-pick" aria-label="사례 고르기">
        <div className="step">
          <div className="step-head"><span className="step-no" aria-hidden="true">1</span><h2>못 알아들은 사례를 골라 주세요</h2></div>
          <p className="hint">유튜브에 올라온 '상담원이 사투리·어르신 말을 못 알아듣는' 영상들입니다. 같은 말을 들어줘요 화면으로 보면 어떻게 달라지는지 비교합니다.</p>
          <label className="case-select">
            <span className="sr-only">사례</span>
            <select value={caseId} onChange={e => setCaseId(e.target.value)} disabled={busy}>
              <option value="">사례 고르기 ({cases.length}개)</option>
              {videos.length > 0 && (
                <optgroup label="유튜브 영상 사례">
                  {videos.map(c => <option key={c.id} value={c.id}>{caseLabel(c)}</option>)}
                </optgroup>
              )}
              {own.length > 0 && (
                <optgroup label="우리 녹음·자료">
                  {own.map(c => <option key={c.id} value={c.id}>{caseLabel(c)}</option>)}
                </optgroup>
              )}
            </select>
          </label>

          {sel && (
            <div className="case-box">
              <p className="case-title">
                <b>{sel.title || sel.id}</b>
                {sel.url && <a className="btn small" href={sel.url} target="_blank" rel="noopener noreferrer">영상 보기 ↗</a>}
              </p>
              <p className="case-meta">
                <span>{regionName(sel.region)}</span>
                {sel.who_fails && <span>못 알아들은 쪽: {sel.who_fails}</span>}
                {sel.kind && <span>{sel.kind}</span>}
                {sel.channel && <span>{sel.channel}</span>}
              </p>
              {sel.note && <p className="hint">{sel.note}</p>}
              {sel.situation && <p>상황: {sel.situation}</p>}
              {sel.caller_line && <p className="case-line">어르신 말: “{sel.caller_line}”</p>}
              {sel.misheard && <p className="case-misheard">영상 속 상담원: “{sel.misheard}”</p>}
              <div className="row">
                {sel.has_audio && (
                  <button className="btn primary" disabled={busy} onClick={() => runCase('audio')}>
                    <Icon name="speaker" size={20} />녹음으로 해 보기
                  </button>
                )}
                {sel.has_line && (
                  <button className={'btn' + (sel.has_audio ? '' : ' primary')} disabled={busy} onClick={() => runCase('text')}>
                    <Icon name="chat" size={20} />대사(문장)로 해 보기
                  </button>
                )}
              </div>
              {!sel.has_audio && !sel.has_line && (
                <p className="note">아직 대사가 비어 있어요. 영상을 보고 <code>data/cases.json</code> 의 이 사례에
                  <code>caller_line</code>(어르신 말)·<code>keywords</code>(정답 핵심 낱말)를 채우거나, 아래에서 직접 녹음해 보세요.</p>
              )}
              {sel.has_line && !sel.has_audio && (
                <p className="hint">대사로 하면 듣기 단계를 빼고 풀이만 비교합니다. 실제 효과는 조원이 사투리로 읽어 녹음해서 확인하세요.</p>
              )}
            </div>
          )}
        </div>

        <div className="step">
          <div className="step-head"><span className="step-no" aria-hidden="true">2</span><h2>또는 문장을 직접 넣기</h2></div>
          <div className="free">
            <select value={freeRegion} onChange={e => setFreeRegion(e.target.value)} aria-label="화자 지역" disabled={busy}>
              {(regions.length ? regions : [{ id: 'none', name: '모름/표준어', count: 0 }]).map(r =>
                <option key={r.id} value={r.id}>{r.name}</option>)}
            </select>
            <input value={freeText} onChange={e => setFreeText(e.target.value)} maxLength={500} disabled={busy}
              placeholder="예: 우리 메누리가 정구지 찌짐을 억수로 잘 부친다 아이가" aria-label="어르신 말" />
            <button className="btn primary" disabled={busy || !freeText.trim()}
              onClick={() => void go({ region: freeRegion, text: freeText.trim() }, caseId || undefined)}>
              보기
            </button>
          </div>
        </div>
      </section>

      <InputPanel participant={participant} onParticipant={onParticipant} regions={regions} samples={samples}
        busy={busy} onRun={p => void go(p, caseId || undefined)} onError={onError}
        extra={<p className="hint">어르신 역할로 직접 말하거나 녹음 파일을 올려도 됩니다. 사례를 골라 두면 그 사례의 정답으로 채점합니다.</p>} />

      {(busy || times.length > 0) && <Progress ref={progressRef} stage={stage} busy={busy} times={times} last="상담원 화면" />}

      {run && <AssistResult tr={run.tr} kase={shownCase} />}
    </>
  )
}

function caseLabel(c: Case) {
  const marks = [c.has_audio ? '녹음' : '', c.has_line ? '대사' : ''].filter(Boolean).join('·') || '비어 있음'
  return `${c.id} · ${c.title || '(제목 없음)'} [${marks}]`
}

function AssistResult({ tr, kase }: { tr: TranscribeResult; kase?: Case }) {
  const assist: AssistData = tr.assist ?? { glossary: [], gist: '', check: '', ms: 0 }
  const textMode = tr.input_mode === 'text'
  const gist = assist.gist && assist.gist !== tr.b.standard_text ? assist.gist : ''
  return (
    <>
      <section className="cols assist-cols" aria-label="상담원 화면 비교">
        <article className="side a">
          <div className="side-head">
            <span className="tag" aria-hidden="true">✕</span>
            <h2>시스템 없이</h2>
            <span className="side-sub">상담원은 소리만 듣습니다</span>
          </div>
          <div className="heard">
            {tr.audio
              ? <Audio label="어르신 목소리 (상담원 귀에 들리는 것)" src={tr.audio.raw_url} />
              : <p className="hint">문장으로 넣어 소리는 없어요. 아래 말을 사투리 그대로 소리 내어 읽어 들려주세요.</p>}
            <span className="lbl">{textMode ? '어르신 말 (들리는 그대로)' : '상담원 화면에 뜨는 글자'}</span>
            <p className="said">{textMode ? tr.a.text : <span className="none">(글자 없음 — 귀로만 듣고 판단)</span>}</p>
            {kase?.misheard && <p className="case-misheard">영상 속 상담원: “{kase.misheard}”</p>}
            {!textMode && (
              <details className="fold">
                <summary>일반 받아쓰기 자막만 붙였다면</summary>
                <p>{tr.a.text || '(인식된 내용 없음)'}</p>
              </details>
            )}
            <ScoreLine s={tr.score?.a} label={textMode ? '들리는 말에 정답 낱말' : '받아쓰기 자막에 정답 낱말'} />
          </div>
        </article>

        <article className="side b">
          <div className="side-head">
            <span className="tag" aria-hidden="true">✓</span>
            <h2>들어줘요 사용</h2>
            <span className="side-sub">상담원 화면</span>
            <span className="side-meta">{Math.round(tr.b.ms + assist.ms)}ms</span>
          </div>
          <div className="heard">
            <span className="lbl">어르신 말 (받아 적기 · 사투리 풀이)</span>
            <p className="said"><Marked text={tr.b.dialect_text} glossary={assist.glossary} /></p>
            <p className="std-big"><b>표준어</b> {tr.b.standard_text || '(없음)'}</p>
            {gist && <p className="gist"><b>요점</b> {gist} <span className="ai-tag">AI</span></p>}
            {assist.glossary.length > 0 && (
              <ul className="gloss" aria-label="사투리 풀이">
                {assist.glossary.map(g => <li key={g.word}><b>{g.word}</b> = {g.meaning}</li>)}
              </ul>
            )}
            {tr.b.intent && (
              <p className="gist"><b>말뜻 추정</b> {tr.b.intent.guess || '근거가 부족해 짐작하지 않았어요'}
                <span className="ai-tag">확신 {tr.b.intent.confidence}</span></p>
            )}
            {(assist.check || tr.b.intent?.question) && (
              <p className="intent-q"><b>확인 질문</b> {assist.check || tr.b.intent?.question}</p>
            )}
            <p className="ai-note">요점·확인 질문은 AI가 만든 것이에요. 어르신께 한 번 더 확인하고 응대하세요.</p>
            <ScoreLine s={tr.score?.b} label="표준어·요점에 정답 낱말" />
          </div>
        </article>
      </section>
      {kase && (kase.meaning || kase.keywords.length > 0) && (
        <details className="card answer">
          <summary><b>정답 보기</b> (영상 속 진짜 뜻)</summary>
          {kase.meaning && <p>{kase.meaning}</p>}
          {kase.keywords.length > 0 && <p className="hint">채점 낱말: {kase.keywords.join(', ')}</p>}
        </details>
      )}
    </>
  )
}

function ScoreLine({ s, label }: { s?: KeywordScore | null; label: string }) {
  if (!s) return null
  const ok = s.hit === s.total
  return (
    <p className={'score ' + (ok ? 'ok' : 'miss')}>
      {label} <strong>{s.hit}/{s.total}</strong>
      {!ok && <span> · 빠짐: {s.missing.join(', ')}</span>}
    </p>
  )
}

/** 받아 적은 문장에서 사투리 낱말에 뜻을 달아 보여 준다 (메누리<small>며느리</small>) */
export function Marked({ text, glossary }: { text: string; glossary: { word: string; meaning: string }[] }) {
  if (!text) return <span className="none">(인식된 내용 없음)</span>
  if (!glossary.length) return <>{text}</>
  const esc = (w: string) => w.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const words = [...glossary].sort((x, y) => y.word.length - x.word.length)
  const re = new RegExp(words.map(g => esc(g.word)).join('|'), 'g')
  const meaning = new Map(glossary.map(g => [g.word, g.meaning]))
  const isHangul = (ch: string | undefined) => !!ch && /[가-힣]/.test(ch)
  const out: ReactNode[] = []
  let last = 0
  for (const m of text.matchAll(re)) {
    const word = m[0]
    const at = m.index ?? 0
    // 한 음절 낱말(와 → 왜)은 낱말 전체일 때만 (사과와 ↛ 사과왜): 서버 풀이와 같은 규칙.
    // lookbehind 는 오래된 Safari 에서 오류가 나므로 앞뒤 글자를 직접 본다
    if (word.length === 1 && (isHangul(text[at - 1]) || isHangul(text[at + 1]))) continue
    if (at > last) out.push(text.slice(last, at))
    const mean = meaning.get(word) ?? ''
    out.push(<mark key={at} className="dia" title={mean}>{word}<small>{mean}</small></mark>)
    last = at + word.length
  }
  out.push(text.slice(last))
  return <>{out}</>
}
