"""피드백으로 추가한 기능: 두루뭉술한 말 뜻 추정, 발음 보정 모드(발음이 어눌한 표준어 화자)."""
import csv
import io
import json

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app import audio
from app.guard import guard_correction, lenient_similarity, snap_to_vocabulary, sound_similarity
from app.intent import counsel_hint, find_vague, normalize_intent, parse_history
from app.llm import LLMProvider, MockLLM
from app.main import create_app
from app.stt import STTProvider
from tests.conftest import SR, silence, voice_like

VOCAB = ["보건소", "기초연금", "예방접종", "주민센터", "독감", "보건지소"]


# ---------------------------------------------------------------- 두루뭉술한 말 찾기

@pytest.mark.parametrize("text, expected", [
    ("거시기 그거 있잖아 노인네들 돈 주는 거", ["거시기", "그거", "있잖아"]),
    ("저번에 맞은 그 주사 또 맞아야 되나", ["저번에"]),
    ("그 뭐냐 보건소 가면 되나", ["그 뭐냐"]),
    ("버스 요금 얼마예요", []),
    ("그런데 병원은 어디", []),  # '그런데' 는 '그런 거' 가 아님
    ("저번에 받은 혈압약 다시 받고 싶어요", []),  # 대상을 말했으면 분명한 말
    ("지난번에 그 사람 또 왔어", ["지난번에", "그 사람"]),
    ("그것참 좋네", []),
    ("이거든요", []),
])
def test_find_vague(text, expected):
    assert find_vague(text) == expected


def test_parse_history_keeps_recent_valid_turns_only():
    raw = json.dumps([{"role": "system", "content": "x"}, {"role": "user", "content": "  "},
                      *[{"role": "user", "content": f"말 {i}"} for i in range(10)]])
    turns = parse_history(raw)
    assert len(turns) == 6 and turns[-1] == {"role": "user", "content": "말 9"}
    assert parse_history("not json") == [] and parse_history('{"a": 1}') == [] and parse_history(None) == []
    assert parse_history("[" * 100000) == []  # 깊게 중첩된 JSON 도 서버 오류 없이 무시


def test_normalize_intent_without_guess_is_low_confidence_with_question():
    r = normalize_intent({"guess": "", "confidence": "높음"}, ["그거"])
    assert r["confidence"] == "낮음" and r["question"] and r["vague"] == ["그거"]
    assert normalize_intent({"guess": "기초연금 신청", "confidence": "아주 높음"}, [])["confidence"] == "낮음"


def test_counsel_hint_asks_to_confirm_not_assert():
    hint = counsel_hint({"vague": ["거시기"], "guess": "기초연금 신청 방법을 알고 싶어요.", "confidence": "중간",
                         "question": "혹시 기초연금 말씀이세요?"})
    assert "단정하지 말고" in hint and "혹시 기초연금 말씀이세요?" in hint and "'거시기'" in hint
    assert "되물어라" in counsel_hint({"vague": ["그거"], "guess": "", "question": "어떤 것 말씀이세요?"})
    # DB 에서 읽은 값이 비어 있어도(NULL) 문장이 깨지지 않는다
    hint = counsel_hint({"vague": ["그거"], "guess": "기초연금 신청", "confidence": None, "question": None})
    assert "None" not in hint and '""' not in hint


class _ScriptedLLM(LLMProvider):
    def __init__(self, *outputs):
        self.outputs, self.calls = list(outputs), []

    def complete(self, system, messages, max_tokens=1024, temperature=None):
        self.calls.append((system, messages))
        out = self.outputs.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


def test_infer_intent_uses_history_and_topics():
    llm = _ScriptedLLM('```json\n{"guess": "독감 예방접종을 또 맞아야 하나요?", "reason": "앞에서 독감 주사를 물어봄",'
                       ' "confidence": "높음", "question": "혹시 독감 예방접종 말씀이세요?"}\n```')
    r = llm.infer_intent("저번에 맞은 그거 또 맞아야 되나", vague=["저번에", "그거"], context="상담",
                         history=[{"role": "user", "content": "독감 주사 어디서 맞아요"}],
                         candidates=["보건소 독감 예방접종"])
    assert r["guess"].startswith("독감 예방접종") and r["confidence"] == "높음"
    system, messages = llm.calls[0]
    # 화면이 보낸 앞선 대화는 지시(system)가 아니라 자료(user 메시지)로 넘긴다
    assert "독감 주사 어디서 맞아요" not in system
    assert "사용자: 독감 주사 어디서 맞아요" in messages[0]["content"] and "- 보건소 독감 예방접종" in messages[0]["content"]


def test_infer_intent_failure_still_returns_a_question():
    r = _ScriptedLLM(RuntimeError("timeout")).infer_intent("그거 신청", vague=["그거"], context="", history=[],
                                                          candidates=["기초연금 신청 안내"])
    assert r["guess"] == "" and r["confidence"] == "낮음" and r["question"]


def test_infer_intent_without_any_evidence_only_asks_back():
    # 실측: 주제·앞선 대화가 없으면 7.8B LLM 은 그럴듯한 뜻을 지어낸다 → LLM 을 부르지 않고 되묻기만
    llm = _ScriptedLLM()
    r = llm.infer_intent("그거 좀 해 주세요", vague=["그거"], context="상담", history=[], candidates=[])
    assert llm.calls == [] and r["guess"] == "" and r["confidence"] == "낮음"


# ---------------------------------------------------------------- 발음 보정 모드

def test_lenient_similarity_treats_confusable_sounds_alike():
    for a, b in [("토감", "독감"), ("뻐스", "버스"), ("주민샌터", "주민센터")]:
        assert lenient_similarity(a, b) > sound_similarity(a, b)
    assert lenient_similarity("맨누리", "할아버지") < 0.5  # 지어낸 말은 여전히 다른 소리


def test_snap_to_vocabulary_restores_misheard_service_words():
    text, fixes = snap_to_vocabulary("보건서에 가서 기초연극 신청하고 예방전종 맞을라고요", VOCAB)
    assert text == "보건소에 가서 기초연금 신청하고 예방접종 맞을라고요"
    assert [f["to"] for f in fixes] == ["보건소에", "기초연금", "예방접종"]
    # 두 음절 낱말(독감)은 비슷한 말이 많아 건드리지 않고, 이미 상황 낱말이거나 첫 소리가 다르면 그대로
    assert snap_to_vocabulary("독간 주사 보건지소 고건소", VOCAB) == ("독간 주사 보건지소 고건소", [])
    assert snap_to_vocabulary("보건복지 상담", VOCAB) == ("보건복지 상담", [])


def test_guard_lenient_mode_accepts_confusable_sound_fixes_only():
    # 때↔데 는 자모가 하나도 같지 않지만(0.0) 된소리·ㅐ/ㅔ 를 같게 보면 같은 소리(1.0)
    assert guard_correction("약 살 때 있어요", "약 살 데 있어요")[0] == "약 살 때 있어요"
    assert guard_correction("약 살 때 있어요", "약 살 데 있어요", lenient=True)[0] == "약 살 데 있어요"
    assert guard_correction("맨누리 왔다", "할아버지 왔다", lenient=True)[0] == "맨누리 왔다"


@pytest.mark.parametrize("word, sounds_like", [
    ("진료가", "진료과"), ("복지과에", "복지관에"), ("노인층", "노인정"), ("기초연구", "기초연금"), ("응급시", "응급실"),
])
def test_correctly_written_words_are_only_suggestions_and_kept_when_llm_keeps_them(word, sounds_like):
    # 실측: 맞게 적힌 말도 상황 낱말과 소리가 거의 같다 → 바로 바꾸지 않고 후보로만 알려 주고, LLM 이 문맥상 그대로 두면 그대로
    vocab = ["진료과", "복지관", "노인정", "기초연금", "응급실"]
    assert snap_to_vocabulary(word, vocab)[1][0]["to"] == sounds_like
    text = f"{word} 몇 시에 끝나요"
    llm = _ScriptedLLM(json.dumps({"dialect_text": text, "standard_text": text}, ensure_ascii=False))
    r = llm.correct(text, is_elderly=True, region_name="모름/표준어", context="", dictionary="",
                    unclear_speech=True, vocabulary=vocab)
    assert r["dialect_text"] == text and r["snapped"] == []
    system, messages = llm.calls[0]
    assert f"- {word} → {sounds_like}" in system and messages[0]["content"] == f"STT 결과: {text}"


def test_correct_in_unclear_mode_snaps_and_adds_pronunciation_rules():
    llm = _ScriptedLLM('{"dialect_text": "보건소에 가서 기초연금 신청할라고요", "standard_text": "보건소에 가서 기초연금 신청하려고요"}')
    r = llm.correct("보건서에 가서 기초연극 신청할라고요", is_elderly=True, region_name="모름/표준어", context="",
                    dictionary="", unclear_speech=True, vocabulary=VOCAB)
    assert r["dialect_text"] == "보건소에 가서 기초연금 신청할라고요"
    assert {f["to"] for f in r["snapped"]} == {"보건소에", "기초연금"}  # 후보 중 실제로 반영된 것
    system, messages = llm.calls[0]
    assert "발음이 또렷하지 않은 화자" in system and "- 기초연극 → 기초연금" in system
    assert messages[0]["content"] == "STT 결과: 보건서에 가서 기초연극 신청할라고요"  # 원문은 그대로 넘기고 후보만 알려 줌


def test_correct_default_mode_has_no_pronunciation_rules():
    llm = _ScriptedLLM('{"dialect_text": "보건서에 가요", "standard_text": "보건서에 가요"}')
    r = llm.correct("보건서에 가요", is_elderly=True, region_name="모름/표준어", context="", dictionary="",
                    vocabulary=VOCAB)
    assert r["snapped"] == [] and "발음 특성" not in llm.calls[0][0]


def test_preprocess_clarity_filter_keeps_length(tmp_path):
    src, dst = tmp_path / "in.wav", tmp_path / "out.wav"
    audio.write_wav(src, np.concatenate([voice_like(1.0), silence(0.2), voice_like(1.0)]))
    audio.preprocess(src, dst, audio.PreprocessOptions(vad=False, clarity=True))
    assert audio.duration_s(dst) == pytest.approx(2.2, abs=0.02)
    out, _ = audio.read_wav(dst)
    assert np.abs(out).max() > 0.01


# ---------------------------------------------------------------- API

class _FixedSTT(STTProvider):
    """정해진 문장을 돌려주고, 받은 STT 힌트를 기록한다."""

    name = "fixed"

    def __init__(self, text):
        self.text, self.prompts = text, []

    def transcribe(self, wav_path, prompt=None):
        self.prompts.append(prompt)
        return self.text


class _RecordingLLM(MockLLM):
    def __init__(self):
        self.systems = []

    def counsel(self, system_prompt, history):
        self.systems.append(system_prompt)
        return super().counsel(system_prompt, history)


def _client(settings, text):
    stt, llm = _FixedSTT(text), _RecordingLLM()
    return TestClient(create_app(settings, stt=stt, llm=llm)), stt, llm


def test_vague_utterance_gets_intent_and_b_counselor_confirms(settings):
    c, _, llm = _client(settings, "거시기 그 연금 그거 신청할라믄 어데 가요")
    with c:
        history = [{"role": "user", "content": "노인 연금 물어볼라꼬요"}, {"role": "assistant", "content": "네, 말씀하세요."}]
        r = c.post("/api/transcribe", data={"sample": "demo.wav", "region": "none", "sim": "counsel",
                                            "scenario_id": "general", "history": json.dumps(history)})
        assert r.status_code == 200, r.text
        b = r.json()["b"]
        assert b["intent"]["vague"] == ["거시기", "그거"]
        assert "기초연금" in b["intent"]["guess"] and "intent" in b["steps_ms"]
        # B 처리 시간은 A 와 같은 기준(받아 적기까지): 말뜻 추정 시간은 따로
        assert b["ms"] == b["steps_ms"]["preprocess"] + b["steps_ms"]["stt"] + b["steps_ms"]["correct"]
        assert b["dialect_text"] == "거시기 그 연금 그거 신청할라믄 어데 가요"  # 받아 적은 문장은 고치지 않음
        run_id = r.json()["run_id"]
        for path in ("a", "b"):
            c.post("/api/counsel", json={"run_id": run_id, "path": path, "scenario_id": "general", "history": []})
        rows = list(csv.DictReader(io.StringIO(c.get("/api/export.csv").content.decode("utf-8-sig"))))
    assert "말뜻 추정" not in llm.systems[0] and "말뜻 추정" in llm.systems[1]  # A 는 그대로, B 만 확인 지시
    assert json.loads(rows[0]["b_vague"]) == ["거시기", "그거"] and rows[0]["b_intent_question"]


def test_clear_utterance_skips_intent(settings):
    c, _, _ = _client(settings, "기초연금 신청은 어디서 해요")
    with c:
        b = c.post("/api/transcribe", data={"sample": "demo.wav", "region": "none"}).json()["b"]
    assert b["intent"] is None and "intent" not in b["steps_ms"]


def test_unclear_speech_mode_end_to_end(settings):
    c, stt, _ = _client(settings, "보건서에 가서 기초연극 신청할라고요")
    with c:
        body = c.post("/api/transcribe", data={"sample": "demo.wav", "region": "none", "sim": "search",
                                               "unclear_speech": "true", "pre_clarity": "true"}).json()
        plain = c.post("/api/transcribe", data={"sample": "demo.wav", "region": "none", "sim": "search"}).json()
        rows = list(csv.DictReader(io.StringIO(c.get("/api/export.csv").content.decode("utf-8-sig"))))
    assert body["b"]["dialect_text"] == "보건소에 가서 기초연금 신청할라고요"
    assert body["a"]["text"] == "보건서에 가서 기초연극 신청할라고요"  # A(그냥 STT)는 그대로
    assert plain["b"]["dialect_text"] == plain["a"]["text"] and plain["b"]["snapped"] == []  # 모드를 끄면 기존 동작
    # B 의 STT 힌트에 상황 낱말이 들어간다 (A 와 모드를 끈 B 는 힌트 없음)
    hints = [p for p in stt.prompts if p]
    assert len(hints) == 1 and hints[0].startswith("어르신 상담 전화.") and "보건소" in hints[0]
    assert rows[0]["unclear_speech"] == "1" and rows[0]["pre_clarity"] == "1" and "기초연금" in rows[0]["b_snapped"]
    assert rows[1]["unclear_speech"] == "0"
