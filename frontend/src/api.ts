// Typed API client — matches .omc/plans/poc-contract.md exactly.

export interface Status {
  stt_provider: string
  llm_provider: string
  mock: boolean
  stt_model: string
  llm_model: string
  /** 외부 공유 시 접속 코드가 걸려 있는지 / 이 브라우저가 이미 통과했는지 */
  auth_required?: boolean
  authed?: boolean
}

export interface Region { id: string; name: string; count: number }
export interface Scenario { id: string; name: string; system_prompt: string; greeting: string }
export interface SearchDocMeta { id: string; category: string; title: string }
export interface ChatTurn { role: 'user' | 'assistant'; content: string }

/** 두루뭉술한 말('거시기', '그거')의 문맥 추정. 문장은 고치지 않고 가설과 확인 질문만 */
export interface Intent {
  vague: string[]
  guess: string
  reason: string
  confidence: '높음' | '중간' | '낮음'
  question: string
}

/** 상담원 화면 사례 (유튜브 등). 빈 칸은 조원이 영상을 보고 채운다 */
export interface Case {
  id: string
  title: string
  url: string
  channel: string
  kind: string
  who_fails: string
  region: string
  situation: string
  caller_line: string
  misheard: string
  meaning: string
  keywords: string[]
  source: string
  note: string
  origin: 'repo' | 'local' | 'repo+local'
  has_audio: boolean
  has_line: boolean
}

export interface KeywordScore { hit: number; total: number; missing: string[] }

/** 은행 상담원 시뮬레이션 (data/bank.json) */
export interface BankScenario {
  id: string
  who: string
  region: string
  region_name: string
  title: string
  line: string
  expected: string
  has_audio: boolean
  reply_line?: string
  has_reply_audio?: boolean
}
export interface BankTask { id: string; title: string; snippet: string; steps?: string[] }
export interface BankData { tasks: BankTask[]; scenarios: BankScenario[] }
/** 글로 찾은 업무 안내. task 가 null 이면 찾지 못함 */
export interface BankRoute { task: string | null; score: number }

/** 통화 녹음을 화자별 말풍선으로 나눈 결과. a 는 그냥 받아 적은 글, b 는 사투리 낱말을 알려 주고 받아 적어 고친 글 */
export interface CallTurn {
  speaker: number; start: number; end: number; a: string; b: string; standard: string
  glossary: { word: string; meaning: string }[]; gist: string
}
/** 실제 통화의 소리 조각 하나를 나눈 결과 (말이 없으면 turns 가 빈다) */
export interface LiveResult { agent: number; turns: CallTurn[] }
export interface CallResult { duration_s: number; words: string; region: string; region_name: string; agent: number; turns: CallTurn[] }

/** 상담사 답지 체험 문제 (data/quiz.json) */
export interface QuizProblem {
  id: string
  region: string
  place: string
  line: string
  question: string
  choices: string[]
  answer: number
  why: string
  keywords: string[]
  has_audio: boolean
}
export interface QuizData { motto: string; problems: QuizProblem[] }

/** 사람 상담원 옆 화면: 사투리 낱말 풀이(사전) + 한 줄 요점·확인 질문(AI) */
export interface Assist {
  glossary: { word: string; meaning: string }[]
  gist: string
  check: string
  ms: number
}

export interface TranscribeResult {
  run_id: number | string
  duration_s: number
  /** text: 소리 없이 문장을 넣음 (듣기 단계 건너뜀) */
  input_mode: 'audio' | 'text'
  assist?: Assist | null
  score?: { a: KeywordScore | null; b: KeywordScore | null } | null
  /** 화자 구분을 켰는데 나누지 못한 까닭 */
  speaker_note?: string | null
  a: { text: string; ms: number; cer: number | null; turns?: Turn[] | null }
  b: {
    raw_text: string
    dialect_text: string
    standard_text: string
    /** LLM 이 제안했지만 발음이 달라(지어낸 말·빠뜨린 말) 채택하지 않은 수정 */
    rejected?: { from: string; to: string; reason: string }[]
    /** 발음 보정 모드에서 상황 낱말로 되돌린 낱말 (보건서에 → 보건소에) */
    snapped?: { from: string; to: string }[]
    intent?: Intent | null
    /** dialect_text 에서 화자가 바뀌는 자리 */
    turns?: Turn[] | null
    ms: number
    cer: number | null
    cer_standard: number | null
    steps_ms: { preprocess: number; stt: number; correct: number; intent?: number }
  }
  convert_ms: number
  audio: { raw_url: string; pre_url: string } | null
}

/** 한 사람이 이어서 말한 구간: 글의 start~end 글자 (speaker 0 = 먼저 말한 사람) */
export interface Turn { speaker: number; start: number; end: number }

export interface SearchResultItem { id: string; title: string; snippet: string; score: number }
export interface SearchResponse { query: string; results: SearchResultItem[]; hit: boolean | null }
export interface CounselResponse { reply: string; user_text: string }

export type FeedbackTarget = 'a_text' | 'b_text' | 'a_result' | 'b_result'

export interface PathSummary {
  text_ok_rate: number | null
  text_fb_n: number
  result_ok_rate: number | null
  result_fb_n: number
  avg_cer: number | null
  cer_n: number
  hit3_rate: number | null
  hit3_n: number
}
export interface Summary {
  total_runs: number
  by_sim: { counsel: number; search: number; assist?: number }
  a: PathSummary
  b: PathSummary
}

export interface TranscribeParams {
  audio?: Blob
  audioName?: string
  sample?: string
  region: string
  isElderly: boolean
  sim: 'counsel' | 'search' | 'assist'
  scenarioId?: string
  /** 소리 대신 문장 (사례 대사 시험) */
  text?: string
  caseId?: string
  reference?: string
  participantCode?: string
  ageGroup?: string
  participantRegion?: string
  preLoudnorm: boolean
  preVad: boolean
  preTempo: boolean
  preDenoise: boolean
  preClarity: boolean
  /** 표준어지만 발음이 어눌한 화자 */
  unclearSpeech: boolean
  /** 두 사람 대화: 누가 말했는지 나눠서 보여 준다 */
  splitSpeakers?: boolean
  /** 상담: 앞선 대화 (두루뭉술한 말의 뜻을 추정하는 근거) */
  history?: ChatTurn[]
}

// ---- 워크숍 실습 (소리 손질만 비교)
export type WsCondition = 'clean' | 'quiet' | 'noise' | 'phone'
export type WsOption = 'vad' | 'loudnorm' | 'tempo' | 'clarity' | 'denoise'
export type WsOptions = Record<WsOption, boolean>

export interface WsSentence { id: string; text: string }
export interface WsQuestion { id: string; text: string }
export interface WsConfig {
  sentences: WsSentence[]
  survey: {
    scale: { value: number; label: string }[]
    groups: { name: string; questions: WsQuestion[] }[]
  }
}
export interface WsTake { take_id: string; duration_s: number }
export interface WsTry {
  condition: WsCondition
  options: WsOptions
  before: { text: string; audio_url: string; errors_per_100: number | null }
  after: { text: string; audio_url: string; duration_s: number; errors_per_100: number | null }
  same_input: boolean
  ms: number
}
export interface WsSurveyResults {
  count: number
  /** distribution: [1점 수, 2점 수, 3점 수, 4점 수, 5점 수] */
  questions: { id: string; group: string; text: string; average: number | null; distribution: number[] }[]
  comments: string[]
}

/** 서버가 돌려준 HTTP 상태를 함께 담는다 (403 같은 경우를 화면에서 구분하려고) */
export class ApiError extends Error {
  status: number
  constructor(message: string, status: number) {
    super(message)
    this.status = status
  }
}

async function parseError(res: Response): Promise<string> {
  try {
    const j = await res.json()
    if (typeof j?.detail === 'string') return j.detail
    if (Array.isArray(j?.detail)) return j.detail.map((d: { msg?: string }) => d.msg ?? JSON.stringify(d)).join('; ')
    return JSON.stringify(j)
  } catch {
    return `서버 오류 (${res.status})`
  }
}

async function request<T>(url: string, init?: RequestInit): Promise<T> {
  let res: Response
  try {
    res = await fetch(url, init)
  } catch (e) {
    if (e instanceof DOMException && e.name === 'TimeoutError') throw new Error('받아 적는 데 너무 오래 걸려 이 마디는 건너뛰었습니다. 이어서 듣습니다.')
    throw new Error('서버에 연결할 수 없습니다. 인터넷 연결을 확인하거나, 운영자에게 서버가 켜져 있는지 물어봐 주세요.')
  }
  if (!res.ok) throw new ApiError(await parseError(res), res.status)
  return (await res.json()) as T
}

function postJson<T>(url: string, body: unknown): Promise<T> {
  return request<T>(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
}

export const api = {
  status: () => request<Status>('/api/status'),
  login: (code: string) => postJson<{ ok: boolean }>('/api/login', { code }),
  regions: () => request<Region[]>('/api/regions'),
  scenarios: () => request<Scenario[]>('/api/scenarios'),
  searchDocs: () => request<SearchDocMeta[]>('/api/search_docs'),
  samples: () => request<string[]>('/api/samples'),
  cases: () => request<Case[]>('/api/cases'),
  quiz: () => request<QuizData>('/api/quiz'),
  bank: () => request<BankData>('/api/bank'),
  deskRecordings: () => request<string[]>('/api/desk/recordings'),
  deskCall(audio: Blob, name: string, region: string, words: string, agent?: number, fresh = false): Promise<CallResult> {
    const f = new FormData()
    f.append('audio', audio, name)
    f.append('region', region)
    f.append('words', words)
    if (agent !== undefined) f.append('agent', String(agent))
    if (fresh) f.append('fresh', '1')
    return request<CallResult>('/api/desk/call', { method: 'POST', body: f })
  },
  deskLive(audio: Blob, call: string, region: string, words: string, agent?: number): Promise<LiveResult> {
    const f = new FormData()
    f.append('audio', audio, 'turn.wav')
    f.append('call', call)
    f.append('region', region)
    f.append('words', words)
    if (agent !== undefined) f.append('agent', String(agent))
    // 한 조각이 오래 걸리면 그 조각만 버리고 다음 말로 넘어간다 (뒤의 말풍선까지 멈추지 않게)
    return request<LiveResult>('/api/desk/live', { method: 'POST', body: f, signal: AbortSignal.timeout(30000) })
  },
  bankRoute: (runId: number | string) => postJson<{ a: BankRoute; b: BankRoute }>('/api/bank/route', { run_id: runId }),

  transcribe(p: TranscribeParams): Promise<TranscribeResult> {
    const f = new FormData()
    if (p.audio) f.append('audio', p.audio, p.audioName ?? 'recording.webm')
    if (p.sample) f.append('sample', p.sample)
    f.append('region', p.region)
    f.append('is_elderly', String(p.isElderly))
    f.append('sim', p.sim)
    if (p.scenarioId) f.append('scenario_id', p.scenarioId)
    if (p.reference) f.append('reference', p.reference)
    if (p.participantCode) f.append('participant_code', p.participantCode)
    if (p.ageGroup) f.append('age_group', p.ageGroup)
    if (p.participantRegion) f.append('participant_region', p.participantRegion)
    f.append('pre_loudnorm', String(p.preLoudnorm))
    f.append('pre_vad', String(p.preVad))
    f.append('pre_tempo', String(p.preTempo))
    f.append('pre_denoise', String(p.preDenoise))
    f.append('pre_clarity', String(p.preClarity))
    f.append('unclear_speech', String(p.unclearSpeech))
    if (p.splitSpeakers) f.append('split_speakers', 'true')
    if (p.history?.length) f.append('history', JSON.stringify(p.history))
    if (p.text) f.append('text', p.text)
    if (p.caseId) f.append('case_id', p.caseId)
    return request<TranscribeResult>('/api/transcribe', { method: 'POST', body: f })
  },

  counsel: (b: { run_id: number | string; path: 'a' | 'b'; scenario_id: string; history: ChatTurn[] }) =>
    postJson<CounselResponse>('/api/counsel', b),
  search: (b: { run_id: number | string; path: 'a' | 'b'; target_doc_id?: string }) =>
    postJson<SearchResponse>('/api/search', b),
  feedback: (b: { run_id: number | string; target: FeedbackTarget; ok: boolean }) =>
    postJson<{ ok: boolean }>('/api/feedback', b),
  summary: () => request<Summary>('/api/summary'),

  wsConfig: () => request<WsConfig>('/api/workshop/config'),
  wsTake(audio: Blob, name: string, sentenceId?: string): Promise<WsTake> {
    const f = new FormData()
    f.append('audio', audio, name)
    if (sentenceId) f.append('sentence_id', sentenceId)
    return request<WsTake>('/api/workshop/take', { method: 'POST', body: f })
  },
  wsTry: (b: { take_id: string; condition: WsCondition; sentence_id?: string } & WsOptions) =>
    postJson<WsTry>('/api/workshop/try', b),
  wsSurvey: (b: { answers: Record<string, number>; comment?: string }) =>
    postJson<{ ok: boolean }>('/api/workshop/survey', b),
  wsSurveyResults: () => request<WsSurveyResults>('/api/workshop/survey/results'),
}
