import { useEffect, useRef, useState } from 'react'
import { ApiError, api } from './api'
import type { WsCondition, WsConfig, WsOption, WsOptions, WsTake, WsTry } from './api'
import { charDiff } from './diff'
import { Icon, Logo, Segs, ThemeToggle } from './parts'

/* 워크숍 실습: 같은 녹음을 '손질 전'과 '손질 후'로 받아써서 비교한다 (휴대폰 360px 기준).
   화면 글은 기술 용어 없이 쉬운 말로만 쓴다. */

const MAX_REC_S = 15
const FREE = 'free'

export const CONDITIONS: { id: WsCondition; name: string; desc: string }[] = [
  { id: 'clean', name: '원래 소리', desc: '녹음한 그대로 넣어요' },
  { id: 'quiet', name: '작은 소리', desc: '멀리서 말한 것처럼 아주 작게 줄여요' },
  { id: 'noise', name: '잡음 섞임', desc: '시끄러운 곳처럼 쉬익 소리를 섞어요' },
  { id: 'phone', name: '전화 소리', desc: '전화로 들리는 것처럼 먹먹하게 바꿔요' },
]

export const OPTIONS: { id: WsOption; name: string; desc: string }[] = [
  { id: 'vad', name: '긴 멈춤 줄이기', desc: '말 사이에 오래 쉰 부분을 짧게 줄여요' },
  { id: 'loudnorm', name: '소리 크기 맞추기', desc: '너무 작거나 큰 소리를 알맞은 크기로 맞춰요' },
  { id: 'tempo', name: '조금 빠르게', desc: '말 빠르기를 조금(1.15배) 빠르게 해요' },
  { id: 'clarity', name: '자음 또렷하게', desc: 'ㅅ·ㅊ 같은 소리가 잘 들리게 높은 소리를 키워요' },
  { id: 'denoise', name: '잡음 지우기', desc: '뒤에 깔린 쉬익 소리를 걸러 내요' },
]

const NONE: WsOptions = { vad: false, loudnorm: false, tempo: false, clarity: false, denoise: false }
const ALL: WsOptions = { vad: true, loudnorm: true, tempo: true, clarity: true, denoise: true }

// 결과를 미리 말하지 않는다: 참가자가 직접 확인하고 답하게 질문만 던진다
const MISSIONS: { title: string; does: string; question: string; condition: WsCondition; options: WsOptions }[] = [
  { title: '원래 소리 + 긴 멈춤 줄이기', does: '녹음을 그대로 넣되, 말 사이에 오래 쉰 부분만 짧게 줄여요.',
    question: '말 사이 멈춤을 줄이면 더 잘 받아썼나요?', condition: 'clean', options: { ...NONE, vad: true } },
  { title: '잡음 섞임 + 잡음 지우기', does: '녹음에 쉬익 소리를 섞은 다음, 그 잡음을 지워서 넣어요.',
    question: '잡음을 지우면 더 잘 받아썼나요?', condition: 'noise', options: { ...NONE, denoise: true } },
  { title: '잡음 섞임 + 다섯 가지 모두', does: '녹음에 쉬익 소리를 섞은 다음, 손질 다섯 가지를 모두 해서 넣어요.',
    question: '손질을 모두 켜면 더 잘 받아썼나요?', condition: 'noise', options: ALL },
]

/** 실습 카드에 남기는 한 줄 결과 */
function brief(r: WsTry): string {
  const b = r.before.errors_per_100
  const a = r.after.errors_per_100
  if (a != null && b != null) {
    return a < b ? `틀린 글자 ${num(b)}개 → ${num(a)}개 (줄었어요)`
      : a > b ? `틀린 글자 ${num(b)}개 → ${num(a)}개 (늘었어요)` : `틀린 글자 ${num(a)}개로 그대로예요`
  }
  return plain(r.before.text) === plain(r.after.text) ? '받아쓴 글이 같아요' : '받아쓴 글이 달라졌어요'
}

const MIC_HELP = '마이크를 쓸 수 없어요. 브라우저가 마이크를 쓰도록 허용해 주세요 (주소창 왼쪽 자물쇠 → 마이크 허용).'

const errText = (e: unknown) => (e instanceof Error ? e.message : String(e))
const num = (v: number) => (Number.isInteger(v) ? String(v) : v.toFixed(1))
const plain = (s: string) => s.replace(/[\s\p{P}\p{S}]/gu, '')

function verdict(r: WsTry): string {
  if (r.same_input) return '손질을 하나도 고르지 않아서 손질 전과 똑같아요. ③에서 손질을 골라 보세요.'
  let s = r.before.text === r.after.text
    ? '받아쓰기 결과가 같아요.'
    : plain(r.before.text) === plain(r.after.text)
      ? '글자는 같고 띄어쓰기나 문장부호만 달라졌어요.'
      : '받아쓰기 결과가 달라졌어요.'
  const b = r.before.errors_per_100
  const a = r.after.errors_per_100
  if (a != null && b != null) {
    if (a < b) s += ` 100글자 중 틀린 글자가 ${num(b)}개에서 ${num(a)}개로 줄었어요.`
    else if (a > b) s += ` 100글자 중 틀린 글자가 ${num(b)}개에서 ${num(a)}개로 늘었어요.`
    else s += ` 100글자 중 틀린 글자는 ${num(a)}개로 그대로예요.`
  }
  return s
}

/** 큰 재생 버튼 (휴대폰에서 기본 재생 막대는 너무 작다) */
function PlayButton({ src, label }: { src: string; label: string }) {
  const ref = useRef<HTMLAudioElement>(null)
  const [playing, setPlaying] = useState(false)
  useEffect(() => setPlaying(false), [src])
  function toggle() {
    const el = ref.current
    if (!el) return
    if (playing) { el.pause(); el.currentTime = 0 }
    else void el.play().catch(() => setPlaying(false))
  }
  return (
    <>
      <button type="button" className={'btn ws-play' + (playing ? ' on' : '')} onClick={toggle} aria-pressed={playing}>
        {playing ? <><span className="ws-stop" aria-hidden="true" />멈추기</> : <><Icon name="speaker" size={20} />{label}</>}
      </button>
      <audio ref={ref} src={src} preload="none" onPlay={() => setPlaying(true)} onPause={() => setPlaying(false)}
        onEnded={() => setPlaying(false)} />
    </>
  )
}

export function WorkshopTop({ mock }: { mock: boolean }) {
  return (
    <>
      <header className="topbar">
        <div className="topbar-in ws-top">
          <a className="brand" href="/workshop"><Logo size={30} /><span>들어줘요</span></a>
          <span className="ws-top-sub">워크숍 실습</span>
          <div className="top-right"><ThemeToggle /></div>
        </div>
      </header>
      {mock && (
        <div className="mock-banner" role="note">
          <span aria-hidden="true">⚠</span>
          <p><b>시험 모드:</b> 지금은 실제로 받아쓰지 않고 정해진 문장을 보여 줘요.</p>
        </div>
      )}
    </>
  )
}

export default function Workshop({ nav }: { nav: (to: string) => void }) {
  const [config, setConfig] = useState<WsConfig | null>(null)
  const [error, setError] = useState('')
  const [sentenceId, setSentenceId] = useState('')

  const [recording, setRecording] = useState(false)
  const [left, setLeft] = useState(MAX_REC_S)
  const [clipUrl, setClipUrl] = useState('')
  const [uploading, setUploading] = useState(false)
  const [take, setTake] = useState<(WsTake & { sentenceId: string }) | null>(null)
  const recRef = useRef<MediaRecorder | null>(null)
  const timersRef = useRef<{ tick?: number; stop?: number }>({})
  const clipRef = useRef('')

  const [condition, setCondition] = useState<WsCondition>('clean')
  const [options, setOptions] = useState<WsOptions>(NONE)
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState<WsTry | null>(null)
  const [done, setDone] = useState<Record<number, string>>({})
  const [running, setRunning] = useState<number | null>(null)
  const resultRef = useRef<HTMLDivElement>(null)
  const recordRef = useRef<HTMLElement>(null)

  useEffect(() => {
    api.wsConfig().then(c => { setConfig(c); setSentenceId(c.sentences[0]?.id ?? FREE) }).catch(e => setError(errText(e)))
  }, [])

  useEffect(() => () => {
    window.clearInterval(timersRef.current.tick)
    window.clearTimeout(timersRef.current.stop)
    recRef.current?.stream.getTracks().forEach(t => t.stop())
    if (clipRef.current) URL.revokeObjectURL(clipRef.current)
  }, [])

  function setClip(url: string) {
    if (clipRef.current) URL.revokeObjectURL(clipRef.current)
    clipRef.current = url
    setClipUrl(url)
  }

  function resetTake() {
    setTake(null)
    setResult(null)
    setDone({})
    setClip('')
  }

  function pickSentence(id: string) {
    if (id === sentenceId || recording) return
    setSentenceId(id)
    resetTake()  // 다른 문장을 읽으려면 새로 녹음해야 한다
  }

  async function upload(blob: Blob, sid: string) {
    setUploading(true)
    const ext = blob.type.includes('mp4') ? 'm4a' : blob.type.includes('ogg') ? 'ogg' : 'webm'
    try {
      const t = await api.wsTake(blob, `recording.${ext}`, sid === FREE ? undefined : sid)
      setTake({ ...t, sentenceId: sid })
    } catch (e) {
      setError(errText(e))
    } finally {
      setUploading(false)
    }
  }

  async function startRec() {
    setError('')
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') { setError(MIC_HELP); return }
    let stream: MediaStream
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true })
    } catch {
      setError(MIC_HELP)
      return
    }
    const mime = ['audio/webm;codecs=opus', 'audio/webm', 'audio/ogg;codecs=opus', 'audio/mp4']
      .find(m => MediaRecorder.isTypeSupported(m))
    const rec = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream)
    const chunks: Blob[] = []
    const sid = sentenceId
    rec.ondataavailable = e => { if (e.data.size) chunks.push(e.data) }
    rec.onstop = () => {
      stream.getTracks().forEach(t => t.stop())
      window.clearInterval(timersRef.current.tick)
      window.clearTimeout(timersRef.current.stop)
      setRecording(false)
      const blob = new Blob(chunks, { type: rec.mimeType || mime || 'audio/webm' })
      if (blob.size === 0) { setError('녹음된 소리가 없어요. 다시 녹음해 주세요.'); return }
      setClip(URL.createObjectURL(blob))
      void upload(blob, sid)
    }
    resetTake()
    recRef.current = rec
    rec.start()
    const started = Date.now()
    setLeft(MAX_REC_S)
    setRecording(true)
    timersRef.current.tick = window.setInterval(
      () => setLeft(Math.max(0, MAX_REC_S - Math.floor((Date.now() - started) / 1000))), 250)
    // 15초가 되면 저절로 멈춘다
    timersRef.current.stop = window.setTimeout(() => { if (rec.state !== 'inactive') rec.stop() }, MAX_REC_S * 1000)
  }

  function stopRec() {
    if (recRef.current && recRef.current.state !== 'inactive') recRef.current.stop()
  }

  function toggleOption(id: WsOption) {
    setOptions(o => ({ ...o, [id]: !o[id] }))
  }

  /** 실습 카드: 소리와 손질을 맞추고 바로 비교까지 한다 */
  async function runMission(i: number) {
    const m = MISSIONS[i]
    if (!take) {
      setError('먼저 ①에서 문장을 읽고 녹음해 주세요.')
      recordRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' })
      return
    }
    setCondition(m.condition)
    setOptions(m.options)
    setRunning(i)
    const r = await compare(m.condition, m.options)
    setRunning(null)
    if (r) setDone(d => ({ ...d, [i]: brief(r) }))
  }

  async function compare(cond: WsCondition = condition, opts: WsOptions = options): Promise<WsTry | null> {
    if (!take) return null
    setBusy(true)
    setError('')
    setResult(null)
    window.setTimeout(() => resultRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 50)
    try {
      const r = await api.wsTry({
        take_id: take.take_id, condition: cond, ...opts,
        sentence_id: take.sentenceId === FREE ? undefined : take.sentenceId,
      })
      setResult(r)
      return r
    } catch (e) {
      if (e instanceof ApiError && e.status === 404) {
        resetTake()
        setError('녹음이 지워졌어요 (30분이 지났어요). ①에서 다시 녹음해 주세요.')
      } else {
        setError(errText(e))
      }
      return null
    } finally {
      setBusy(false)
    }
  }

  const sentence = config?.sentences.find(s => s.id === sentenceId)
  const resultSentence = result && take && take.sentenceId !== FREE ? config?.sentences.find(s => s.id === take.sentenceId) : undefined
  const diff = result && !result.same_input && result.before.text !== result.after.text
    ? charDiff(result.before.text, result.after.text) : null
  const condName = (id: WsCondition) => CONDITIONS.find(c => c.id === id)?.name ?? id
  const onNames = (o: WsOptions) => OPTIONS.filter(x => o[x.id]).map(x => x.name)

  return (
    <div className="ws">
      <div className="ws-intro">
        <h1>AI에 넣기 전에 손보기</h1>
      </div>

      {/* 무슨 실습인지 */}
      <section className="card ws-about" aria-labelledby="ws-about">
        <p className="ws-about-kicker">오늘 실습</p>
        <h2 id="ws-about">소리를 손보면 AI가 더 잘 받아쓸까요?</h2>
        <p>사람이 듣기 좋게 소리를 다듬으면 AI도 더 잘 알아들을 것 같아요. 정말 그런지 <b>내 목소리로 직접 확인</b>해 봅니다.</p>
        <ol className="ws-about-steps">
          <li><b>녹음</b>문장 하나를 읽고 녹음해요.</li>
          <li><b>실습 세 가지</b>실습 카드를 하나씩 눌러요. 같은 녹음을 손질 전과 손질 후로 AI가 받아써요.</li>
          <li><b>비교</b>받아쓴 글이 어떻게 달라졌는지 보고, 두 소리를 들어 봐요.</li>
        </ol>
        <p className="hint">5분이면 돼요. <a href="/guide/index.html" target="_blank" rel="noopener">그림으로 보는 사용법</a></p>
      </section>

      {error && (
        <div className="error" role="alert">
          <Icon name="alert" />
          <span>{error}</span>
          <button className="x" onClick={() => setError('')} aria-label="닫기">×</button>
        </div>
      )}

      {/* ① 녹음 */}
      <section className="card ws-step" aria-labelledby="ws-s1" ref={recordRef}>
        <div className="step-head"><span className="step-no" aria-hidden="true">①</span><h2 id="ws-s1">문장을 골라 읽어 주세요</h2></div>
        <div className="ws-sentences" role="radiogroup" aria-label="읽을 문장">
          {config?.sentences.map((s, i) => (
            <button key={s.id} type="button" role="radio" aria-checked={sentenceId === s.id} disabled={recording}
              className={'ws-sentence' + (sentenceId === s.id ? ' on' : '')} onClick={() => pickSentence(s.id)}>
              <span className="ws-sentence-no">문장 {i + 1}</span>{s.text}
            </button>
          ))}
          <button type="button" role="radio" aria-checked={sentenceId === FREE} disabled={recording}
            className={'ws-sentence' + (sentenceId === FREE ? ' on' : '')} onClick={() => pickSentence(FREE)}>
            <span className="ws-sentence-no">직접</span>자유롭게 말하기
          </button>
        </div>
        {sentence && <p className="ws-read"><span>읽을 문장</span>{sentence.text}</p>}
        {sentenceId === FREE && <p className="hint">하고 싶은 말을 자유롭게 해 보세요. 이때는 틀린 글자 수를 셀 수 없어요.</p>}

        {!take && !uploading && (
          <button type="button" className={'tile rec ws-rec' + (recording ? ' on' : '')} disabled={!config}
            onClick={recording ? stopRec : () => void startRec()} aria-pressed={recording}>
            <span className="tile-ic">{recording ? <span className="rec-stop" aria-hidden="true" /> : <Icon name="mic" size={28} />}</span>
            <span className="tile-txt">
              <b>{recording ? <>녹음 끝내기 <span className="mono">· 남은 시간 {left}초</span></> : '녹음하기'}</b>
              <small>{recording ? '다 읽으면 누르세요' : `누르고 읽은 뒤 한 번 더 누르세요 (${MAX_REC_S}초까지)`}</small>
            </span>
          </button>
        )}
        {uploading && <p className="ws-wait" role="status"><span className="spinner" aria-hidden="true" />녹음을 올리는 중…</p>}
        {take && (
          <div className="ws-take">
            <p className="ws-take-ok"><Icon name="check" size={20} />녹음 완료 <span className="mono">({num(Math.round(take.duration_s * 10) / 10)}초)</span></p>
            <div className="ws-row">
              {clipUrl && <PlayButton src={clipUrl} label="내 녹음 듣기" />}
              <button type="button" className="btn" onClick={() => void startRec()} disabled={busy}>
                <Icon name="refresh" size={20} />다시 녹음
              </button>
            </div>
          </div>
        )}
        <p className="ws-consent">녹음은 이 실습에만 쓰이고 30분 안에 지워집니다.</p>
      </section>

      {/* ② 실습 세 가지 */}
      <section className="card ws-step" aria-labelledby="ws-s2">
        <div className="step-head"><span className="step-no" aria-hidden="true">②</span><h2 id="ws-s2">실습 세 가지를 차례로 눌러 보세요</h2></div>
        <p className="hint">누르면 방금 녹음을 손질 전과 손질 후로 받아써서 바로 아래에 보여 줘요.</p>
        <div className="ws-missions">
          {MISSIONS.map((m, i) => (
            <button key={m.title} type="button" className={'ws-mission' + (done[i] ? ' done' : '') + (running === i ? ' on' : '')}
              onClick={() => void runMission(i)} disabled={busy || recording || uploading}>
              <span className="ws-mission-no">실습 {i + 1}{done[i] && <Icon name="check" size={18} />}</span>
              <b>{m.title}</b>
              <span>{m.does}</span>
              <span className="ws-mission-q">{m.question}</span>
              {done[i] && <small>내 결과: {done[i]}</small>}
            </button>
          ))}
        </div>
        {!take && !uploading && <p className="hint center">먼저 ①에서 녹음해 주세요.</p>}
      </section>

      <div ref={resultRef} className="ws-result-anchor" />
      {busy && (
        <p className="ws-wait" role="status"><span className="spinner" aria-hidden="true" />받아쓰는 중… 여러 명이 함께 쓰면 조금 기다릴 수 있어요</p>
      )}

      {result && (
        <section className="ws-result" aria-label="받아쓰기 비교 결과" aria-live="polite">
          <p className="ws-verdict">{verdict(result)}</p>
          <p className="hint">
            소리: {condName(result.condition)} · 손질: {onNames(result.options).join(', ') || '없음'}
          </p>
          {resultSentence && <p className="ws-read"><span>읽은 문장</span>{resultSentence.text}</p>}
          <div className="ws-cols">
            {(['before', 'after'] as const).map(k => {
              const side = result[k]
              return (
                <article key={k} className={'ws-card ' + k}>
                  <h3>{k === 'before' ? '손질 전' : '손질 후'}</h3>
                  <PlayButton src={side.audio_url} label="들어 보기" />
                  <p className="ws-text">
                    {diff ? <Segs segs={k === 'before' ? diff.a : diff.b} kind={k === 'before' ? 'a' : 'b'} />
                      : side.text || <span className="none">(받아쓴 글자가 없어요)</span>}
                  </p>
                  {side.errors_per_100 != null && (
                    <p className="ws-err">100글자 중 틀린 글자 <strong>{num(side.errors_per_100)}개</strong></p>
                  )}
                </article>
              )
            })}
          </div>
          <p className="hint">색이 칠해진 글자가 서로 다른 부분이에요. "들어 보기"로 두 소리도 꼭 비교해 보세요.</p>
        </section>
      )}

      {Object.keys(done).length === MISSIONS.length && (
        <section className="card ws-wrap" aria-labelledby="ws-wrap">
          <h2 id="ws-wrap">세 가지를 다 해 봤어요</h2>
          <p>사람 귀에 더 깨끗하게 들린 소리를 AI도 더 잘 받아썼나요? 잠시 뒤 발표에서, 같은 일을 어르신 음성 109개로 해 본 결과를 보여 드려요.</p>
        </section>
      )}

      {/* ③ 직접 바꿔 보기 */}
      <section className="card ws-step" aria-labelledby="ws-s3">
        <div className="step-head"><span className="step-no" aria-hidden="true">③</span><h2 id="ws-s3">시간이 남으면 직접 바꿔 보세요</h2></div>
        <p className="hint">소리와 손질을 마음대로 골라 비교할 수 있어요.</p>
        <h3 className="ws-sub">어떤 소리로 넣을까요</h3>
        <div className="ws-choices" role="radiogroup" aria-label="소리 상태">
          {CONDITIONS.map(c => (
            <button key={c.id} type="button" role="radio" aria-checked={condition === c.id}
              className={'ws-choice' + (condition === c.id ? ' on' : '')} onClick={() => setCondition(c.id)}>
              <b>{c.name}</b><small>{c.desc}</small>
            </button>
          ))}
        </div>
        <h3 className="ws-sub">어떤 손질을 할까요</h3>
        <div className="ws-row">
          <button type="button" className="btn" onClick={() => setOptions(ALL)}>다섯 가지 모두</button>
          <button type="button" className="btn" onClick={() => setOptions(NONE)}>모두 끄기</button>
        </div>
        <div className="ws-opts">
          {OPTIONS.map(o => (
            <button key={o.id} type="button" role="switch" aria-checked={options[o.id]}
              className={'ws-opt' + (options[o.id] ? ' on' : '')} onClick={() => toggleOption(o.id)}>
              <span className="knob" aria-hidden="true" />
              <span className="ws-opt-txt"><b>{o.name}</b><small>{o.desc}</small></span>
            </button>
          ))}
        </div>
        <div className="ws-compare">
          <button type="button" className="big" onClick={() => void compare()} disabled={!take || busy || recording || uploading}>
            받아쓰기 비교
          </button>
          {!take && !uploading && <p className="hint center">먼저 ①에서 녹음해 주세요.</p>}
        </div>
      </section>

      <p className="center">
        <a className="btn ws-survey-link" href="/workshop/survey" onClick={e => { e.preventDefault(); nav('/workshop/survey'); window.scrollTo(0, 0) }}>
          설문 (진행자가 안내하면 눌러 주세요)
        </a>
      </p>
    </div>
  )
}
