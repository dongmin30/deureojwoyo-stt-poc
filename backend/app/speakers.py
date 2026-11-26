"""두 사람 대화(통화 녹음)에서 누가 말했는지 나눈다.

방법: 낱말 시각으로 문장을 나누고, 문장마다 목소리 높낮이(기본 주파수)의 가운뎃값을 구해 둘로 묶는다.
두 사람의 목소리 높낮이가 뚜렷이 다를 때만 나눈다 (할머니와 손자처럼). 비슷하면 나누지 않고 None 을 돌려준다.
"""
from __future__ import annotations

import difflib
import math
import re
from pathlib import Path

import numpy as np
import soundfile as sf

Word = tuple[float, float, str]  # (시작 초, 끝 초, 낱말)

SENTENCE_END = re.compile(r"[.?!。？！]$")
F0_MIN, F0_MAX = 70, 400   # 사람 목소리 높낮이 범위 (Hz)
FRAME_S, HOP_S = 0.04, 0.01
MIN_VOICED_FRAMES = 8      # 이보다 짧게 울린 문장은 높낮이를 믿지 않는다
MIN_SENTENCES = 4          # 높낮이를 잰 문장이 이보다 적으면 나누지 않는다
MIN_RATIO = 1.3            # 두 묶음의 높낮이가 이 배수 이상 달라야 두 사람으로 본다 (한 사람의 억양 차이와 구분)
MIN_GAP = 2.5              # 두 묶음 사이 거리 / 묶음 안 흩어짐

NOTE_SAME_VOICE = "두 사람의 목소리 높낮이가 비슷하거나 한 사람만 말해서, 화자를 나누지 않았어요."
NOTE_UNSUPPORTED = "지금 쓰는 받아쓰기 방식에서는 화자 구분을 쓸 수 없어요."


def split_sentences(words: list[Word]) -> list[dict]:
    """낱말을 문장 부호에서 끊어 문장으로 묶는다."""
    out, cur = [], []
    for w in words:
        if not w[2].strip():
            continue
        cur.append(w)
        if SENTENCE_END.search(w[2].strip()):
            out.append(cur)
            cur = []
    if cur:
        out.append(cur)
    return [{"start": s[0][0], "end": s[-1][1], "text": "".join(w[2] for w in s).strip()} for s in out]


def median_f0(samples: np.ndarray, sr: int) -> float | None:
    """목소리가 울리는 구간의 높낮이 가운뎃값 (Hz). 울림이 너무 짧으면 None."""
    n, hop = int(FRAME_S * sr), int(HOP_S * sr)
    if len(samples) < n:
        return None
    lo, hi = sr // F0_MAX, sr // F0_MIN
    window = np.hanning(n)
    found = []
    for i in range(0, len(samples) - n + 1, hop):
        frame = samples[i:i + n] * window
        if math.sqrt(float(np.mean(frame ** 2))) < 0.01:
            continue
        spec = np.fft.rfft(frame, 2 * n)
        ac = np.fft.irfft(spec * np.conj(spec))[:n]
        k = lo + int(np.argmax(ac[lo:hi]))
        if ac[0] > 0 and ac[k] / ac[0] > 0.45:
            found.append(sr / k)
    return float(np.median(found)) if len(found) >= MIN_VOICED_FRAMES else None


def _two_groups(values: list[float]) -> list[int] | None:
    """높낮이(로그)를 둘로 나눈다. 뚜렷이 갈리지 않으면 None."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    x = np.array([values[i] for i in order])
    best, cut = None, None
    for c in range(2, len(x) - 1):  # 묶음마다 두 문장 이상
        cost = x[:c].var() * c + x[c:].var() * (len(x) - c)
        if best is None or cost < best:
            best, cut = cost, c
    if cut is None:
        return None
    low, high = x[:cut], x[cut:]
    spread = math.sqrt(best / len(x)) or 1e-6
    gap = high.mean() - low.mean()
    if gap < math.log(MIN_RATIO) or gap / spread < MIN_GAP:
        return None
    labels = [0] * len(values)
    for i in order[cut:]:
        labels[i] = 1
    return labels


def label_speakers(wav_path: Path, words: list[Word] | None) -> dict | None:
    """문장을 이어 붙인 글과, 글에서 화자가 바뀌는 자리를 돌려준다.

    반환: {"text": str, "turns": [{"speaker": 0|1, "start": 글자 위치, "end": 글자 위치}]} 또는 None(나눌 수 없음).
    화자 번호는 먼저 말한 사람이 0 이다.
    """
    sentences = split_sentences(words or [])
    if len(sentences) < MIN_SENTENCES:
        return None
    audio, sr = sf.read(str(wav_path), dtype="float32", always_2d=False)
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    f0 = [median_f0(audio[int(s["start"] * sr):int(s["end"] * sr)], sr) for s in sentences]
    voiced = [i for i, v in enumerate(f0) if v]
    if len(voiced) < MIN_SENTENCES:
        return None
    groups = _two_groups([math.log(f0[i]) for i in voiced])
    if groups is None:
        return None
    label = dict(zip(voiced, groups))
    # 높낮이를 못 잰 짧은 문장("네.")은 시간상 가장 가까운 문장의 화자를 따른다
    mid = [(s["start"] + s["end"]) / 2 for s in sentences]
    speakers = [label[i] if i in label else label[min(voiced, key=lambda v: abs(mid[v] - mid[i]))]
                for i in range(len(sentences))]
    if speakers[0] == 1:
        speakers = [1 - s for s in speakers]

    text, turns = "", []
    for s, who in zip(sentences, speakers):
        start = len(text) + (1 if text else 0)
        text = f"{text} {s['text']}" if text else s["text"]
        if turns and turns[-1]["speaker"] == who:
            turns[-1]["end"] = len(text)
        else:
            turns.append({"speaker": who, "start": start, "end": len(text)})
    return {"text": text, "turns": turns}


def project_turns(src: str, dst: str, turns: list[dict]) -> list[dict]:
    """src 글에서 잡은 화자 경계를, 고쳐 쓴 글 dst 의 같은 자리로 옮긴다."""
    if src == dst:
        return [dict(t) for t in turns]
    ops = difflib.SequenceMatcher(None, src, dst, autojunk=False).get_opcodes()

    def move(p: int) -> int:
        for tag, i1, i2, j1, j2 in ops:
            if i1 <= p < i2:
                q = j1 + (p - i1) if tag == "equal" else j1
                break
        else:
            return len(dst)
        if 0 < q < len(dst) and dst[q - 1] != " ":
            # 낱말 가운데에 떨어지면 가까운 낱말 첫머리로 옮긴다
            near = [k for k in range(max(1, q - 6), min(len(dst), q + 7)) if dst[k - 1] == " "]
            if near:
                q = min(near, key=lambda k: abs(k - q))
        return q

    out = []
    starts = [0] + [move(t["start"]) for t in turns[1:]]
    for t, start, end in zip(turns, starts, starts[1:] + [len(dst)]):
        start = max(start, out[-1]["end"] if out else 0)
        if end <= start or not dst[start:end].strip():
            continue
        if out and out[-1]["speaker"] == t["speaker"]:
            out[-1]["end"] = end
        else:
            out.append({"speaker": t["speaker"], "start": start, "end": end})
    return out
