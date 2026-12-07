"""통화 녹음 한 개를 '누가 · 언제 · 무슨 말'로 나눈다 (상담사 화면의 녹음 올리기).

1) 같은 녹음을 두 번 받아 적는다: 도움 없이(끔) / 사투리 사전·상황 낱말을 알려 주고(켬).
2) 낱말마다 목소리 특징으로 두 사람 중 누구인지 정한다 (sherpa-onnx + TitaNet. 모델은 처음 쓸 때 내려받는다).
3) 화자가 바뀌는 곳마다 말풍선(차례)을 나누고, 켬 받아쓰기에서는 고객 목소리로 난 낱말만 골라 고객 말풍선에 담는다.
4) 고객 말만 표준어로 옮기고 요점을 단다.

상담사와 고객이 한 소리에 섞인 녹음이라 말이 겹치는 곳은 틀릴 수 있다. 화면에서 화자를 맞바꿀 수 있게 한다.
"""
from __future__ import annotations

import logging
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .assist import glossary
from .guard import sound_similarity
from .llm import LLMProvider
from .stt import STTProvider

log = logging.getLogger(__name__)

EMB_URL = ("https://github.com/k2-fsa/sherpa-onnx/releases/download/speaker-recongition-models/"
           "nemo_en_titanet_large.onnx")
EMB_FILE = "speaker_titanet_large.onnx"
MIN_CORRECT = 4      # 이보다 짧은 고객 말(아, 네)은 보정·요점 없이 그대로 둔다
VERSION = 9          # 분석 방식이 바뀌면 올린다 (저장해 둔 결과를 다시 만들게)
AGENT_WORDS = ("고객님", "상담", "확인", "죄송")
WINDOWS = (0.8, 0.5)  # 목소리를 견줄 소리 조각 길이 (초). 긴 조각은 안정적이고, 짧은 조각은 끼어든 한마디를 잡는다
HOP = 0.2            # 조각을 옮겨 가는 간격 (초)
QUIET = 0.25         # 전체 크기의 이 비율보다 작은 조각은 말이 없다고 보고 건너뛴다
LIVE_KEEP = 3600     # 실제 통화: 말이 끊긴 지 이만큼 지난 통화 기록은 지운다 (초)
# 실제 통화: 두 묶음의 닮음이 이보다 크면 아직 한 사람만 말한 것으로 본다. 모은 조각이 적을 때는 한 사람 목소리도
# 묶음끼리 덜 닮게 나오므로 기준을 낮춘다. (실측, 0.8초 조각: 한 사람 20조각 이하 0.43~0.74 · 40조각 이상 0.58~0.73 /
#  두 사람 20조각 이하 0.03~0.22 · 40조각 이상 0.24~0.40)
ONE_VOICE_FEW, ONE_VOICE_MANY = 0.33, 0.5
FEW, MANY = 20, 40
SECOND_MIN = 3       # 실제 통화: 둘째 목소리 조각이 이만큼은 모여야 두 사람으로 본다 (숨소리·잡음 한두 조각을 사람으로 세지 않게)
POOL_MAX = 4000      # 실제 통화: 모아 두는 목소리 조각 수
UNSURE = 0.06        # 두 목소리와의 가까움 차이가 이보다 작은 낱말은 바로 옆 낱말을 따른다

_lock = threading.Lock()
_extractor = None


class CallError(RuntimeError):
    pass


def _ensure_model(model_dir: Path) -> Path:
    model_dir.mkdir(parents=True, exist_ok=True)
    emb = model_dir / EMB_FILE
    if not emb.is_file():
        log.info("화자 구분 모델을 내려받습니다 (처음 한 번, 약 100MB)")
        try:
            part = emb.with_suffix(".part")
            urllib.request.urlretrieve(EMB_URL, part)
            part.replace(emb)
        except Exception as e:  # noqa: BLE001
            raise CallError(f"화자 구분 모델을 내려받지 못했습니다: {e}") from e
    return emb


def word_speakers(wav: Path, word_lists: list[list], model_dir: Path, memory: dict | None = None) -> list[list[int]]:
    """낱말 목록마다, 낱말별 화자 0|1. 두 사람이라고 보고 가른다 (목록들은 같은 두 목소리 기준을 쓴다).

    소리를 짧은 조각으로 잘라 조각마다 목소리 특징을 뽑고, 두 묶음으로 나눈 뒤,
    낱말이 놓인 시각의 조각들이 어느 묶음에 더 가까운지로 정한다.
    말 구간을 먼저 찾는 방식은 긴 말 사이에 끼어든 한마디("92년생")를 놓쳐서 이렇게 바꿨다.
    memory 는 실제 통화용: 앞서 들은 조각들의 목소리를 모아 두고 같이 묶는다 (한 사람만 말한 조각도 누구인지 알 수 있게).
    """
    global _extractor
    try:
        import numpy as np
        import sherpa_onnx as so
        import soundfile as sf
    except ImportError as e:
        raise CallError("화자 구분에 sherpa-onnx 가 필요합니다: pip install sherpa-onnx") from e
    audio, sr = sf.read(str(wav), dtype="float32", always_2d=False)
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    loud = float(np.sqrt(np.mean(audio ** 2))) + 1e-9
    with _lock:
        if _extractor is None:
            _extractor = so.SpeakerEmbeddingExtractor(
                so.SpeakerEmbeddingExtractorConfig(model=str(_ensure_model(model_dir)), num_threads=4))
        extractor = _extractor

        def voices(win: float):
            at, out = [], []
            for t in np.arange(0.0, max(len(audio) / sr - win, 0.0) + 1e-6, HOP):
                piece = audio[int(t * sr):int((t + win) * sr)]
                if len(piece) < int(0.3 * sr) or float(np.sqrt(np.mean(piece ** 2))) < QUIET * loud:
                    continue
                stream = extractor.create_stream()
                stream.accept_waveform(sr, piece)
                stream.input_finished()
                v = np.array(extractor.compute(stream))
                out.append(v / (np.linalg.norm(v) + 1e-9))
                at.append(t + win / 2)
            return np.array(at), np.array(out)

        scales = [voices(w) for w in WINDOWS]
    v = scales[0][1]
    if memory is not None:
        # 이 통화에서 지금까지 들은 목소리 조각을 모두 모아 다시 묶는다
        if len(v):
            memory["pool"] = (np.vstack([memory["pool"], v]) if len(memory.get("pool", [])) else v)[-POOL_MAX:]
        v = memory.get("pool", v)
    if len(v) < 2:
        return [[0 for _ in words] for words in word_lists]
    # 가장 다른 두 조각에서 시작해 두 묶음으로 나눈다
    i, j = np.unravel_index(np.argmin(v @ v.T), (len(v), len(v)))
    centers = np.stack([v[i], v[j]])
    for _ in range(30):
        side = np.argmax(v @ centers.T, axis=1)
        if len(set(side.tolist())) < 2:
            break
        centers = np.stack([v[side == k].mean(axis=0) for k in (0, 1)])
        centers /= np.linalg.norm(centers, axis=1, keepdims=True)
    if memory is not None:
        alike = float(centers[0] @ centers[1])
        first = memory.setdefault("first", v.mean(axis=0))   # 통화에서 처음 들린 목소리 (0번)
        side = np.argmax(v @ centers.T, axis=1)
        small = int(min((side == 0).sum(), (side == 1).sum()))
        limit = ONE_VOICE_FEW + (ONE_VOICE_MANY - ONE_VOICE_FEW) * min(1.0, max(0.0, (len(v) - FEW) / (MANY - FEW)))
        if small < SECOND_MIN or alike > limit:
            # 아직 한 사람 목소리만 들렸다: 모두 0번
            log.info("실제 통화: 한 사람 목소리 (두 묶음의 닮음 %.2f, 기준 %.2f, 작은 묶음 %d, 모은 조각 %d)", alike, limit, small, len(v))
            return [[0 for _ in words] for words in word_lists]
        # 화자 번호가 조각마다 뒤바뀌지 않게, 앞서 정한 기준(없으면 처음 들린 목소리)에 맞춘다
        ref = memory["centers"][0] if memory.get("centers") is not None else first
        if float(centers[1] @ ref) > float(centers[0] @ ref):
            centers = centers[::-1]
        memory["centers"] = centers
        log.info("실제 통화: 두 묶음의 닮음 %.2f, 모은 조각 %d", alike, len(v))

    def near(start: float, end: float) -> float:
        """0번 목소리에 가까우면 +, 1번에 가까우면 -."""
        m, total = (start + end) / 2, []
        for at, v in scales:
            if not len(v):
                continue
            gap = np.abs(at - m)
            pick = gap <= max(0.25, (end - start) / 2)
            if not pick.any():
                pick = gap == gap.min()
            total.append(float((v[pick] @ centers[0] - v[pick] @ centers[1]).mean()))
        return sum(total) / len(total)

    def label(words: list) -> list[int]:
        score = [near(s, e) for s, e, _ in words]
        sure = [i for i, d in enumerate(score) if abs(d) >= UNSURE]
        out = []
        for i, d in enumerate(score):
            if abs(d) < UNSURE and sure:
                mid = (words[i][0] + words[i][1]) / 2
                d = score[min(sure, key=lambda k: abs((words[k][0] + words[k][1]) / 2 - mid))]
            out.append(0 if d > 0 else 1)
        return out

    return [label(words) for words in word_lists]


def build_turns(words: list, speakers: list[int]) -> list[dict]:
    """낱말 시각과 낱말별 화자로 말풍선을 만든다. 화자가 바뀔 때마다 새 말풍선."""
    turns: list[dict] = []
    for (start, end, word), sp in zip(words, speakers):
        if not turns or sp != turns[-1]["speaker"]:
            turns.append({"speaker": sp, "start": start, "end": end, "words": []})
        turns[-1]["words"].append(word)
        turns[-1]["end"] = end
    for t in turns:
        t["a"] = "".join(t.pop("words")).strip()
    return [t for t in turns if t["a"]]


def place(words: list, turns: list[dict], only: list[int]) -> None:
    """두 번째 받아쓰기의 낱말을 시각이 가장 가까운 말풍선에 넣는다 (only 에 든 말풍선에만. t["b"] 에 담는다)."""
    out: dict[int, list[str]] = {i: [] for i in only}
    for start, end, word in words:
        m = (start + end) / 2
        if only:
            out[min(only, key=lambda k: max(turns[k]["start"] - m, m - turns[k]["end"], 0.0))].append(word)
    for i, t in enumerate(turns):
        t["b"] = "".join(out.get(i, [])).strip() or t["a"]


FIELD_SOUND = 0.5   # 분야 낱말로 바꿔 적을 때 두 글이 이만큼은 소리가 닮아야 한다 (나우타 ↔ 라우터 0.67)


def field_words(words_a: list, words_b: list, field: list[str]) -> list:
    """도움 없이 받아 적은 낱말 가운데, 분야 낱말을 알려 준 받아쓰기가 같은 때에 분야 낱말로 들은 것을 그 낱말로 바꾼다.

    (나우타를 → 라우터를) 글자 수가 같고 소리가 닮은 때만 바꾼다. 상담사 말풍선에 쓴다.
    """
    keys = sorted({k for k in field if len(k) >= 2}, key=len, reverse=True)
    out = []
    for start, end, word in words_a:
        body = word.lstrip()
        for key in keys:
            head = body[:len(key)]
            if len(head) != len(key) or head == key or sound_similarity(head, key) < FIELD_SOUND:
                continue
            if any(b.lstrip().startswith(key) and min(end, be) - max(start, bs) > 0 for bs, be, b in words_b):
                word = word[:len(word) - len(body)] + key + body[len(key):]
                break
        out.append((start, end, word))
    return out


def agent_speaker(turns: list[dict]) -> int:
    """상담사는 '고객님'처럼 응대하는 말을 더 많이 한 쪽. 가릴 수 없으면 먼저 말한 쪽."""
    score = {0: 0, 1: 0}
    for t in turns:
        score[t["speaker"]] = score.get(t["speaker"], 0) + sum(t["a"].count(w) for w in AGENT_WORDS)
    if score[0] != score[1]:
        return 0 if score[0] > score[1] else 1
    return turns[0]["speaker"] if turns else 0


def _compact(text: str) -> int:
    return sum(1 for c in text if c.isalnum())


def analyze(wav: Path, stt: STTProvider, llm: LLMProvider, *, hint: str, dictionary: str, entries: dict[str, str],
            region_name: str, context: str, model_dir: Path, agent: int | None = None, memory: dict | None = None,
            field: list[str] | None = None) -> dict:
    """memory 를 주면 실제 통화의 한 조각으로 다룬다: 화자와 상담사 쪽을 통화 전체로 이어서 정하고, 말이 없으면 빈 결과를 낸다."""
    # 받아쓰기 두 번은 GPU 를 같이 쓰므로 차례로 돈다
    _, words_a = stt.transcribe_words(wav, None)
    _, words_b = stt.transcribe_words(wav, hint or None)
    if words_a is None:
        raise CallError("이 받아쓰기 설정으로는 말한 시각을 알 수 없어 통화를 나눌 수 없습니다 (PC 안 받아쓰기에서만 됩니다)")
    who_a, who_b = word_speakers(wav, [words_a, words_b or []], model_dir, memory)
    turns = build_turns(words_a, who_a)
    if not turns:
        if memory is not None:
            return {"agent": agent or 0, "turns": []}
        raise CallError("녹음에서 말소리를 찾지 못했습니다")
    if memory is not None:
        # 상담사는 통화 전체에서 응대하는 말을 더 많이 한 쪽. 가릴 수 없으면 먼저 말한 쪽(0번)
        polite = memory.setdefault("polite", [0, 0])
        for t in turns:
            polite[t["speaker"]] += sum(t["a"].count(w) for w in AGENT_WORDS)
        if agent is None:
            agent = 1 if polite[1] > polite[0] else 0
    if agent is None:
        agent = agent_speaker(turns)
    # 사투리 낱말을 알려 준 받아쓰기에서는 고객 목소리로 난 낱말만 골라 고객 말풍선에 담는다.
    # (상담사 말까지 사투리로 적히거나, 상담사 말이 고객 말풍선에 섞이는 것을 막는다)
    place([w for w, sp in zip(words_b or [], who_b) if sp != agent], turns,
          [i for i, t in enumerate(turns) if t["speaker"] != agent])
    # 상담사 말은 도움 없이 받아 적은 글을 그대로 두되, 분야 낱말만 바로잡는다 (나우타 → 라우터)
    if field and words_b:
        fixed = build_turns(field_words(words_a, words_b, field), who_a)
        if len(fixed) == len(turns):
            for t, f in zip(turns, fixed):
                if t["speaker"] == agent:
                    t["b"] = f["a"]

    def fix(i: int) -> None:
        t = turns[i]
        t["standard"], t["glossary"], t["gist"] = t["b"], [], ""
        if t["speaker"] == agent or _compact(t["b"]) < MIN_CORRECT:
            return
        try:
            fixed = llm.correct(t["b"], is_elderly=True, region_name=region_name, context=context, dictionary=dictionary)
        except Exception as e:  # noqa: BLE001  말 하나를 풀지 못해도 통화 전체를 버리지 않는다 (받아 적은 글 그대로 둔다)
            log.warning("고객 말 풀이 실패: %s", e)
            return
        t["b"], t["standard"] = fixed["dialect_text"] or t["b"], fixed["standard_text"] or t["b"]
        t["glossary"] = glossary(t["b"], entries)

    def gist(i: int) -> None:
        t = turns[i]
        history = [{"role": "assistant" if p["speaker"] == agent else "user", "content": p["b"]} for p in turns[:i]][-6:]
        try:
            t["gist"] = llm.assist(t["b"], t["standard"], context=context, history=history)["gist"]
        except Exception as e:  # noqa: BLE001
            log.warning("요점 만들기 실패: %s", e)

    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(fix, range(len(turns))))
        # 요점은 사투리 낱말이 나온 고객 말에만 단다 (표준어로 한 짧은 대꾸까지 풀이하면 엉뚱한 요점이 뜬다).
        # 사투리 낱말이 한 번도 안 나온 통화는 고객이 가장 길게 한 말 하나에 단다
        mine = [i for i, t in enumerate(turns) if t["speaker"] != agent]
        need = [i for i in mine if turns[i]["glossary"]]
        if not need and memory is None:
            need = sorted(mine, key=lambda i: -_compact(turns[i]["b"]))[:1]
        list(pool.map(gist, need))
    return {
        "agent": agent,
        "turns": [{"speaker": t["speaker"], "start": round(t["start"], 2), "end": round(t["end"], 2), "a": t["a"],
                   "b": t["b"], "standard": t["standard"], "glossary": t["glossary"], "gist": t["gist"]} for t in turns],
    }


# ------------------------------------------------------------ 실제 통화 (마이크로 들어온 소리 조각)

_live: dict[str, dict] = {}


def live_memory(call_id: str) -> dict:
    """통화 번호마다 지금까지 들은 목소리를 기억해 둔다. 오래 조용한 통화는 지운다 (말소리와 글은 담지 않는다)."""
    now = time.time()
    for old in [k for k, c in _live.items() if now - c["at"] > LIVE_KEEP]:
        _live.pop(old, None)
    memory = _live.setdefault(call_id, {"at": now})
    memory["at"] = now
    return memory
