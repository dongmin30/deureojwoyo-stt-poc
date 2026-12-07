"""화자 구분: 목소리 높낮이가 뚜렷이 다른 두 사람만 나눈다."""
import numpy as np
import soundfile as sf

from app import speakers
from app.pipeline import PipelineInput, run_pipeline
from app.llm import MockLLM
from app.stt import STTProvider

SR = 16000


def tone(hz: float, seconds: float = 1.0) -> np.ndarray:
    t = np.arange(int(SR * seconds)) / SR
    return (0.3 * np.sign(np.sin(2 * np.pi * hz * t)) * np.hanning(len(t)) ** 0.2).astype("float32")


def make_call(path, pitches):
    """문장마다 1초짜리 소리를 0.2초 간격으로 이어 붙이고, 낱말 시각을 함께 돌려준다."""
    gap = np.zeros(int(SR * 0.2), dtype="float32")
    audio, words, at = [], [], 0.0
    for i, hz in enumerate(pitches):
        audio += [tone(hz), gap]
        words += [(at, at + 0.5, f" 말{i}"), (at + 0.5, at + 1.0, " 했다.")]
        at += 1.2
    sf.write(str(path), np.concatenate(audio), SR)
    return words


def test_two_voices_are_split_and_first_speaker_is_zero(tmp_path):
    wav = tmp_path / "call.wav"
    words = make_call(wav, [220, 120, 125, 230, 118, 225])
    found = speakers.label_speakers(wav, words)
    assert [t["speaker"] for t in found["turns"]] == [0, 1, 0, 1, 0]
    said = [found["text"][t["start"]:t["end"]] for t in found["turns"]]
    assert said == ["말0 했다.", "말1 했다. 말2 했다.", "말3 했다.", "말4 했다.", "말5 했다."]


def test_one_voice_is_not_split(tmp_path):
    wav = tmp_path / "solo.wav"
    words = make_call(wav, [200, 210, 195, 220, 205, 190])  # 한 사람의 억양 차이 정도
    assert speakers.label_speakers(wav, words) is None


def test_too_few_sentences_is_not_split(tmp_path):
    wav = tmp_path / "short.wav"
    assert speakers.label_speakers(wav, make_call(wav, [120, 220])) is None


def test_short_unvoiced_sentence_follows_nearest(tmp_path):
    wav = tmp_path / "call.wav"
    words = make_call(wav, [220, 120, 225, 118])
    words.append((4.8, 4.85, " 네."))  # 소리가 없는 자리: 바로 앞 화자를 따른다
    found = speakers.label_speakers(wav, words)
    assert found["turns"][-1]["speaker"] == 1 and found["text"].endswith("말3 했다. 네.")


def test_project_turns_keeps_boundaries_after_correction():
    src = "어, 민수야. 네, 할머니. 잘 계세요? 그래, 잘 있다."
    turns = [{"speaker": 0, "start": 0, "end": 7}, {"speaker": 1, "start": 8, "end": 23}, {"speaker": 0, "start": 24, "end": 33}]
    dst = "어, 민수야. 네, 할머니. 어. 잘, 잘 계세요? 그래, 잘 있데이."
    out = speakers.project_turns(src, dst, turns)
    assert [dst[t["start"]:t["end"]].strip() for t in out] == ["어, 민수야.", "네, 할머니. 어. 잘, 잘 계세요?", "그래, 잘 있데이."]
    assert [t["speaker"] for t in out] == [0, 1, 0]


class WordSTT(STTProvider):
    def __init__(self, words):
        self.words = words

    def transcribe(self, wav_path, prompt=None):
        return "".join(w[2] for w in self.words).strip()

    def transcribe_words(self, wav_path, prompt=None):
        return self.transcribe(wav_path), self.words


def run(tmp_path, stt, pitches, **kw):
    src = tmp_path / "in.wav"
    words = make_call(src, pitches)
    stt = stt(words) if stt is WordSTT else stt()
    inp = PipelineInput(source=src, raw_wav=tmp_path / "raw.wav", pre_wav=tmp_path / "pre.wav", **kw)
    inp.options.vad = False
    return run_pipeline(inp, stt, MockLLM())


def test_pipeline_returns_turns_only_when_asked(tmp_path):
    off = run(tmp_path, WordSTT, [220, 120, 125, 230])
    assert off["a"]["turns"] is None and off["b"]["turns"] is None and off["speaker_note"] is None
    on = run(tmp_path, WordSTT, [220, 120, 125, 230], split_speakers=True)
    assert [t["speaker"] for t in on["a"]["turns"]] == [0, 1, 0]
    b = on["b"]
    assert [t["speaker"] for t in b["turns"]] == [0, 1, 0] and b["turns"][-1]["end"] == len(b["dialect_text"])
    assert on["speaker_note"] is None


def test_pipeline_explains_when_it_cannot_split(tmp_path):
    same = run(tmp_path, WordSTT, [200, 205, 195, 210], split_speakers=True)
    assert same["a"]["turns"] is None and same["speaker_note"] == speakers.NOTE_SAME_VOICE

    class Plain(STTProvider):
        def transcribe(self, wav_path, prompt=None):
            return "말 했다."

    plain = run(tmp_path, Plain, [220, 120, 125, 230], split_speakers=True)
    assert plain["a"]["turns"] is None and plain["speaker_note"] == speakers.NOTE_UNSUPPORTED
