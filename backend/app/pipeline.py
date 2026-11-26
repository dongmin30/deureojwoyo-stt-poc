"""A(그냥 STT) / B(전처리 + 힌트 STT + 문맥 보정) 두 경로를 한 번에 실행하는 엔진."""
from __future__ import annotations

import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import audio, speakers
from .intent import find_vague, strip_vague
from .llm import LLMProvider
from .metrics import cer
from .stt import STTProvider


def _ms(start: float) -> int:
    return int(round((time.perf_counter() - start) * 1000))


@dataclass
class PipelineInput:
    source: Path | None   # 업로드/샘플 원본 (아무 포맷). 문장 입력(text)이면 None
    raw_wav: Path | None  # 16k 모노 wav 저장 위치
    pre_wav: Path | None  # 전처리본 저장 위치
    is_elderly: bool = True
    region_name: str = "모름/표준어"
    stt_hint: str = ""
    dictionary: str = ""
    context: str = ""
    reference: str | None = None
    options: audio.PreprocessOptions = field(default_factory=audio.PreprocessOptions)
    # 발음 보정 모드: 표준어라도 발음이 어눌한 화자 (상황 낱말로 되돌리고, 헷갈리기 쉬운 소리를 같게 봄)
    unclear_speech: bool = False
    # 말과 관련 있는 상황 낱말을 찾는 함수 (검색엔진 문서의 제목·키워드). 없으면 상황 낱말 없이 보정
    vocabulary: Callable[[str], list[str]] | None = None
    # 말뜻 추정: 앞선 대화와, 말과 관련 있는 주제(문서 제목)를 찾는 함수
    history: list[dict] = field(default_factory=list)
    topics: Callable[[str], list[str]] | None = None
    # 문장 입력: 소리 대신 '받아 적었다 치고' 문장을 넣는다 (사례 대사를 녹음 전에 시험할 때). 듣기 단계는 건너뛴다
    text: str | None = None
    # 두 사람 대화: 목소리 높낮이로 누가 말했는지 나눈다 (낱말 시각을 주는 받아쓰기에서만)
    split_speakers: bool = False


def run_pipeline(inp: PipelineInput, stt: STTProvider, llm: LLMProvider) -> dict:
    text_mode = inp.text is not None
    convert_ms, duration = 0, 0.0
    if not text_mode:
        # [공통] 16 kHz · 16 bit · 모노 변환
        t0 = time.perf_counter()
        audio.convert_to_wav(inp.source, inp.raw_wav)
        convert_ms = _ms(t0)
        duration = audio.duration_s(inp.raw_wav)

    split = inp.split_speakers and not text_mode
    notes: list[str | None] = []  # 화자를 나누지 못한 까닭 (A 기준)

    def heard(wav, prompt) -> tuple[str, list | None]:
        return stt.transcribe_words(wav, prompt) if split else (stt.transcribe(wav, prompt), None)

    def path_a() -> dict:
        if text_mode:
            return {"text": inp.text.strip(), "ms": 0}
        t = time.perf_counter()
        text, words = heard(inp.raw_wav, None)
        ms = _ms(t)
        turns = None
        if split:
            found = speakers.label_speakers(inp.raw_wav, words) if words else None
            notes.append(None if found else speakers.NOTE_SAME_VOICE if words else speakers.NOTE_UNSUPPORTED)
            if found:
                text, turns = found["text"], found["turns"]
        return {"text": text, "ms": ms, "turns": turns}

    def path_b() -> dict:
        steps = {"preprocess": 0, "stt": 0}
        turns = None
        if text_mode:
            raw_text = inp.text.strip()
        else:
            t = time.perf_counter()
            audio.preprocess(inp.raw_wav, inp.pre_wav, inp.options)
            steps["preprocess"] = _ms(t)

            t = time.perf_counter()
            raw_text, words = heard(inp.pre_wav, inp.stt_hint or None)
            steps["stt"] = _ms(t)
            found = speakers.label_speakers(inp.pre_wav, words) if split and words else None
            if found:
                raw_text, turns = found["text"], found["turns"]

        t = time.perf_counter()
        vocabulary = inp.vocabulary(raw_text) if inp.unclear_speech and inp.vocabulary else None
        corrected = llm.correct(
            raw_text,
            is_elderly=inp.is_elderly,
            region_name=inp.region_name,
            context=inp.context,
            dictionary=inp.dictionary,
            unclear_speech=inp.unclear_speech,
            vocabulary=vocabulary,
        )
        steps["correct"] = _ms(t)

        # 두루뭉술한 말이 있을 때만 문맥으로 뜻을 추정한다 (문장은 고치지 않고 추정·확인 질문만 따로)
        intent = None
        # 방언 문장도 함께 본다: 사전이 '거시기'를 '그거'로 옮겨도 원래 말을 보여 주도록
        vague = find_vague(f"{corrected['dialect_text']} {corrected['standard_text']}")
        if vague:
            t = time.perf_counter()
            said = " ".join(h["content"] for h in inp.history if h["role"] == "user")
            intent = llm.infer_intent(
                corrected["standard_text"],
                vague=vague,
                context=inp.context,
                history=inp.history,
                candidates=inp.topics(strip_vague(f"{said} {corrected['standard_text']}")) if inp.topics else [],
            )
            steps["intent"] = _ms(t)
        return {
            "raw_text": raw_text,
            "dialect_text": corrected["dialect_text"],
            "standard_text": corrected["standard_text"],
            "rejected": corrected.get("rejected", []),  # 발음이 달라 채택하지 않은 LLM 수정
            "snapped": corrected.get("snapped", []),  # 발음 보정 모드에서 상황 낱말로 되돌린 낱말
            "intent": intent,
            # 화자 경계는 보정 전 글에서 잡았으므로, 보정한 글의 같은 자리로 옮긴다
            "turns": speakers.project_turns(raw_text, corrected["dialect_text"], turns) if turns else None,
            # A 와 같은 기준(받아 적기까지)으로 비교하도록 말뜻 추정 시간은 steps_ms.intent 로만 따로 둔다
            "ms": sum(v for k, v in steps.items() if k != "intent"),
            "steps_ms": steps,
        }

    # A 와 B 는 서로 독립이므로 동시에 실행 (각 경로의 ms 는 자기 작업 시간만 잰다)
    with ThreadPoolExecutor(max_workers=2) as pool:
        fa, fb = pool.submit(path_a), pool.submit(path_b)
        a, b = fa.result(), fb.result()

    a["cer"] = cer(inp.reference, a["text"])
    b["cer"] = cer(inp.reference, b["dialect_text"])
    b["cer_standard"] = cer(inp.reference, b["standard_text"])
    speaker_note = next((n for n in notes if n), None) if split else None
    return {"speaker_note": speaker_note, "duration_s": duration, "convert_ms": convert_ms, "a": a, "b": b, "input_mode": "text" if text_mode else "audio"}
