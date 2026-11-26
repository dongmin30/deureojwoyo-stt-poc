import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'
import type { Region } from './api'
import { Icon } from './parts'

export interface Participant { code: string; age: string; region: string }

export interface InputParams {
  audio?: Blob
  audioName?: string
  sample?: string
  region: string
  isElderly: boolean
  reference: string
  preLoudnorm: boolean
  preVad: boolean
  preTempo: boolean
  preDenoise: boolean
  preClarity: boolean
  unclearSpeech: boolean
  splitSpeakers: boolean
}

const STORAGE_KEY = 'poc.participant'
const EMPTY: Participant = { code: '', age: '', region: '' }

export function loadParticipant(): Participant {
  try {
    const raw = localStorage.getItem(STORAGE_KEY)
    if (raw) {
      const { code = '', age = '', region = '' } = JSON.parse(raw) as Partial<Participant>
      return { code, age, region }
    }
  } catch { /* storage unavailable */ }
  return EMPTY
}

export function saveParticipant(p: Participant) {
  try { localStorage.setItem(STORAGE_KEY, JSON.stringify(p)) } catch { /* ignore */ }
}

const AGE_GROUPS = ['60대', '70대', '80대 이상', '기타']

const MIC_HELP =
  '마이크를 사용할 수 없습니다. 브라우저의 마이크 권한을 허용했는지 확인해 주세요 ' +
  '(마이크는 http://localhost:5173 처럼 localhost 또는 HTTPS 주소에서만 동작합니다). ' +
  '마이크가 없으면 "음성 파일 올리기"를 사용하세요.'

interface Props {
  participant: Participant
  onParticipant: (p: Participant) => void
  regions: Region[]
  samples: string[]
  busy: boolean
  onRun: (p: InputParams) => void
  onError: (msg: string) => void
  /** 탭별 선택 항목 (상담 상황 / 찾으려던 것) */
  extra?: ReactNode
}

const AUDIO_EXT = /\.(wav|mp3|m4a|webm|ogg|flac|aac|mp4)$/i
function isAudio(f: File) {
  return f.type.startsWith('audio/') || AUDIO_EXT.test(f.name)
}

export default function InputPanel({ participant, onParticipant, regions, samples, busy, onRun, onError, extra }: Props) {
  const [region, setRegion] = useState('none')
  const [isElderly, setIsElderly] = useState(true)
  const [unclear, setUnclear] = useState(false)
  const [twoSpeakers, setTwoSpeakers] = useState(false)
  const [reference, setReference] = useState('')
  const [pre, setPre] = useState({ loudnorm: false, vad: true, tempo: false, denoise: false, clarity: false })
  const [recording, setRecording] = useState(false)
  const [seconds, setSeconds] = useState(0)
  const recRef = useRef<MediaRecorder | null>(null)
  const chunksRef = useRef<Blob[]>([])
  const timerRef = useRef<number | undefined>(undefined)
  const fileRef = useRef<HTMLInputElement>(null)
  const paramsRef = useRef<() => InputParams>(() => ({}) as InputParams)
  const runRef = useRef(onRun)
  runRef.current = onRun

  const base = (): InputParams => ({
    region, isElderly, reference: reference.trim(),
    preLoudnorm: pre.loudnorm, preVad: pre.vad, preTempo: pre.tempo, preDenoise: pre.denoise,
    preClarity: pre.clarity, unclearSpeech: unclear, splitSpeakers: twoSpeakers,
  })
  paramsRef.current = base

  useEffect(() => () => {
    window.clearInterval(timerRef.current)
    recRef.current?.stream.getTracks().forEach(t => t.stop())
  }, [])

  const setP = (patch: Partial<Participant>) => onParticipant({ ...participant, ...patch })

  async function startRec() {
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      onError(MIC_HELP)
      return
    }
    let stream: MediaStream
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true })
    } catch {
      onError(MIC_HELP)
      return
    }
    const mime = ['audio/webm;codecs=opus', 'audio/webm', 'audio/ogg;codecs=opus'].find(m => MediaRecorder.isTypeSupported(m))
    const rec = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream)
    chunksRef.current = []
    rec.ondataavailable = e => { if (e.data.size) chunksRef.current.push(e.data) }
    rec.onstop = () => {
      stream.getTracks().forEach(t => t.stop())
      window.clearInterval(timerRef.current)
      setRecording(false)
      const blob = new Blob(chunksRef.current, { type: rec.mimeType || 'audio/webm' })
      if (blob.size === 0) { onError('녹음된 소리가 없습니다. 다시 시도해 주세요.'); return }
      runRef.current({ ...paramsRef.current(), audio: blob, audioName: 'recording.webm' })
    }
    recRef.current = rec
    rec.start()
    setSeconds(0)
    setRecording(true)
    timerRef.current = window.setInterval(() => setSeconds(s => s + 1), 1000)
  }

  function toggleRec() {
    if (recording) recRef.current?.stop()
    else void startRec()
  }

  function pickFile() {
    fileRef.current?.click()
  }

  function onFile(f: File | null) {
    if (fileRef.current) fileRef.current.value = ''  // 같은 파일을 다시 골라도 동작하도록
    if (!f) return
    onRun({ ...base(), audio: f, audioName: f.name })
  }

  // ---- 끌어서 놓기: 페이지 어디에 놓아도 분석한다 (작은 상자를 정확히 겨냥하지 않아도 되게)
  const [dragging, setDragging] = useState(false)
  const dropRef = useRef({ busy, recording, onFile, onError })
  dropRef.current = { busy, recording, onFile, onError }
  useEffect(() => {
    let depth = 0
    const hasFiles = (e: DragEvent) => Array.from(e.dataTransfer?.types ?? []).includes('Files')
    const enter = (e: DragEvent) => { if (!hasFiles(e)) return; depth++; setDragging(true) }
    const leave = (e: DragEvent) => { if (!hasFiles(e)) return; depth = Math.max(0, depth - 1); if (!depth) setDragging(false) }
    const over = (e: DragEvent) => { if (hasFiles(e)) e.preventDefault() }  // 브라우저가 파일을 열어 버리지 않도록
    const drop = (e: DragEvent) => {
      if (!hasFiles(e)) return
      e.preventDefault()
      depth = 0
      setDragging(false)
      const { busy, recording, onFile, onError } = dropRef.current
      const f = e.dataTransfer?.files?.[0]
      if (!f) return
      if (busy || recording) { onError('분석이나 녹음이 끝난 뒤에 다시 놓아 주세요.'); return }
      if (!isAudio(f)) { onError(`음성 파일만 넣을 수 있어요 (wav, mp3, m4a 등). 넣은 파일: ${f.name}`); return }
      onFile(f)
    }
    window.addEventListener('dragenter', enter)
    window.addEventListener('dragleave', leave)
    window.addEventListener('dragover', over)
    window.addEventListener('drop', drop)
    return () => {
      window.removeEventListener('dragenter', enter)
      window.removeEventListener('dragleave', leave)
      window.removeEventListener('dragover', over)
      window.removeEventListener('drop', drop)
    }
  }, [])

  function onSample(name: string) {
    if (!name) return
    onRun({ ...base(), sample: name })
  }

  const mmss = `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`

  return (
    <section className="card input" aria-label="음성 입력">
      <div className="step">
        <div className="step-head"><span className="step-no" aria-hidden="true">1</span><h2>누가 말하나요?</h2></div>
        <div className="opts">
          <div className="field grow" role="radiogroup" aria-label="화자 지역">
            <span className="field-lbl">화자 지역</span>
            <div className="chips">
              {(regions.length ? regions : [{ id: 'none', name: '모름/표준어', count: 0 }]).map(r => (
                <button key={r.id} type="button" role="radio" aria-checked={region === r.id}
                  className={'chip' + (region === r.id ? ' on' : '')} onClick={() => setRegion(r.id)}>
                  {r.name}
                </button>
              ))}
            </div>
          </div>
          <div className="field">
            <span className="field-lbl">고령자</span>
            <button type="button" role="switch" aria-checked={isElderly} className={'toggle' + (isElderly ? ' on' : '')}
              onClick={() => setIsElderly(v => !v)}>
              <span className="knob" aria-hidden="true" />
              {isElderly ? '예' : '아니요'}
            </button>
          </div>
          <div className="field">
            <span className="field-lbl">발음이 또렷하지 않음</span>
            <button type="button" role="switch" aria-checked={unclear} className={'toggle' + (unclear ? ' on' : '')}
              onClick={() => setUnclear(v => !v)}>
              <span className="knob" aria-hidden="true" />
              {unclear ? '예' : '아니요'}
            </button>
          </div>
          <div className="field">
            <span className="field-lbl">두 사람 대화 (화자 구분)</span>
            <button type="button" role="switch" aria-checked={twoSpeakers} className={'toggle' + (twoSpeakers ? ' on' : '')}
              onClick={() => setTwoSpeakers(v => !v)}>
              <span className="knob" aria-hidden="true" />
              {twoSpeakers ? '예' : '아니요'}
            </button>
          </div>
          {extra && <div className="extra">{extra}</div>}
        </div>
      </div>

      <div className="step">
        <div className="step-head"><span className="step-no" aria-hidden="true">2</span><h2>말소리를 넣어 주세요</h2></div>
        <div className="actions">
          <button type="button" className={'tile rec' + (recording ? ' on' : '')} disabled={busy && !recording}
            onClick={toggleRec} aria-pressed={recording}>
            <span className="tile-ic">{recording ? <span className="rec-stop" aria-hidden="true" /> : <Icon name="mic" size={28} />}</span>
            <span className="tile-txt">
              <b>{recording ? <>녹음 끝내기 <span className="mono">{mmss}</span></> : '녹음하기'}</b>
              <small>{recording ? '말씀이 끝나면 누르세요' : '누르고 말한 뒤 한 번 더 누르세요'}</small>
            </span>
          </button>
          <button type="button" className="tile file" disabled={busy || recording} onClick={pickFile}>
            <span className="tile-ic"><Icon name="upload" size={28} /></span>
            <span className="tile-txt">
              <b>음성 파일 올리기</b>
              <small>또는 화면 어디에나 끌어다 놓기</small>
            </span>
          </button>
          <input ref={fileRef} className="file-input" type="file" accept=".wav,.mp3,.m4a,.webm,.ogg,.flac,audio/*"
            aria-label="음성 파일 선택" tabIndex={-1}
            onChange={e => onFile(e.target.files?.[0] ?? null)} />
        </div>
        {samples.length > 0 && (
          <label className="sample">
            <span className="sample-lbl"><Icon name="music" size={20} />샘플 음성으로 해 보기</span>
            <select value="" disabled={busy || recording} onChange={e => onSample(e.target.value)}>
              <option value="">골라 주세요</option>
              {samples.map(s => <option key={s}>{s}</option>)}
            </select>
          </label>
        )}
      </div>
      {dragging && (
        <div className="drop-overlay" aria-hidden="true">
          <div className="drop-box">
            <Icon name="upload" size={48} />
            <b>여기에 음성 파일을 놓으세요</b>
            <span>놓으면 바로 분석합니다</span>
          </div>
        </div>
      )}

      <details className="more">
        <summary>
          <Icon name="sliders" size={20} />
          <span>추가 설정</span>
          <small>정답 문장 · 참여자 정보 · 전처리</small>
          <span className="chev"><Icon name="chevron" size={20} /></span>
        </summary>
        <div className="more-body">
          <label><span>정답 문장 <small>(적으면 정확도 CER 계산)</small></span>
            <input value={reference} onChange={e => setReference(e.target.value)} placeholder="실제로 말한 문장" />
          </label>
          <div className="row3">
            <label>참여자 코드
              <input value={participant.code} onChange={e => setP({ code: e.target.value })} placeholder="예: P01" />
            </label>
            <label>연령대
              <select value={participant.age} onChange={e => setP({ age: e.target.value })}>
                <option value="">선택 안 함</option>
                {AGE_GROUPS.map(a => <option key={a}>{a}</option>)}
              </select>
            </label>
            <label>참여자 지역
              <input value={participant.region} onChange={e => setP({ region: e.target.value })} placeholder="예: 대구" />
            </label>
          </div>
          <fieldset className="checks">
            <legend>B 전처리</legend>
            <label><input type="checkbox" checked={pre.loudnorm} onChange={e => setPre({ ...pre, loudnorm: e.target.checked })} /> 음량 정규화</label>
            <label><input type="checkbox" checked={pre.vad} onChange={e => setPre({ ...pre, vad: e.target.checked })} /> 긴 무음 줄이기</label>
            <label><input type="checkbox" checked={pre.tempo} onChange={e => setPre({ ...pre, tempo: e.target.checked })} /> 말 속도 보정</label>
            <label><input type="checkbox" checked={pre.denoise} onChange={e => setPre({ ...pre, denoise: e.target.checked })} /> 잡음 제거</label>
            <label><input type="checkbox" checked={pre.clarity} onChange={e => setPre({ ...pre, clarity: e.target.checked })} /> 자음 또렷하게 (실험)</label>
          </fieldset>
        </div>
      </details>
    </section>
  )
}
