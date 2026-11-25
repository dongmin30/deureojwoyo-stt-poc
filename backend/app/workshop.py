"""워크숍 실습: 소리 손질(전처리)만 켜고 끄며 받아쓰기가 어떻게 달라지는지 비교한다. 문맥 보정(LLM)은 쓰지 않는다.

참가자 녹음은 storage/workshop 에만 두고, 새 녹음이 들어올 때마다 30분이 지난 녹음을 지운다.
같은 녹음·같은 소리 상태의 '손질 전' 받아쓰기는 한 번만 계산해 고정한다 (Whisper 는 재실행 때 결과가 흔들릴 수 있다).
"""
from __future__ import annotations

import ipaddress
import re
import secrets
import subprocess
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from . import audio
from .metrics import cer
from .stt import STTProvider

SR = audio.SAMPLE_RATE
CONDITIONS = ("clean", "quiet", "noise", "phone")
# 응답의 options 순서이자 손질 후 파일 이름의 비트 순서
OPTION_KEYS = ("vad", "loudnorm", "tempo", "clarity", "denoise")
MAX_UPLOAD_BYTES = 8 * 1024 * 1024
MAX_TAKE_S = 20.0
KEEP_S = 30 * 60
TAKE_ID = re.compile(r"[0-9a-f]{16}")
MAX_COMMENT_CHARS = 1000


class WorkshopError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


# ---------------------------------------------------------------- 입력 상태 만들기 (tools/preprocess_ablation.py 와 같은 값)

def pink_noise(n: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    spec = np.fft.rfft(rng.standard_normal(n))
    spec /= np.sqrt(np.maximum(np.fft.rfftfreq(n, 1 / SR), 20.0))
    x = np.fft.irfft(spec, n)
    return x / (np.sqrt(np.mean(x**2)) + 1e-12)


def degrade(base: Path, dst: Path, condition: str, clip: str) -> None:
    """quiet: -24 dB, noise: 핑크 잡음 SNR 10 dB(말소리 구간 기준), phone: 300~3400 Hz · 8 kHz μ-law."""
    if condition == "phone":
        tmp = dst.with_name(dst.stem + "_8k.wav")
        subprocess.run([audio.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", "-i", str(base),
                        "-af", "highpass=f=300,lowpass=f=3400", "-ar", "8000", "-c:a", "pcm_mulaw", str(tmp)],
                       check=True, capture_output=True)
        audio.convert_to_wav(tmp, dst)
        tmp.unlink(missing_ok=True)
        return
    x, _ = audio.read_wav(base)
    if condition == "quiet":
        x = x * 10 ** (-24 / 20)
    elif condition == "noise":
        flags, frame = audio.speech_flags(x, SR)
        voiced = x[: len(flags) * frame].reshape(len(flags), frame)[flags] if flags.any() else x
        rms = float(np.sqrt(np.mean(voiced.astype(np.float64) ** 2)))
        x = x + pink_noise(len(x), zlib.crc32(clip.encode())) * rms * 10 ** (-10 / 20)
    audio.write_wav(dst, x)


# ---------------------------------------------------------------- 실습 저장소

class WorkshopStore:
    def __init__(self, root: Path, stt: STTProvider, config: dict):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.stt = stt
        self.config = config
        self.sentences = {s["id"]: s["text"] for s in config["sentences"]}
        self.question_ids = [q["id"] for g in config["survey"]["groups"] for q in g["questions"]]
        self._texts: dict[str, str] = {}             # 받아쓰기 캐시: '<take>_<condition>' / '<take>_<condition>_<bits>'
        self._take_sentence: dict[str, str | None] = {}
        self._locks: dict[str, threading.Lock] = {}  # 같은 계산을 여러 요청이 동시에 하지 않도록
        self._lock = threading.Lock()
        self.cleanup()  # 지난 실행에서 남은 녹음도 30분이 지났으면 지운다

    def public_config(self) -> dict:
        return {"sentences": self.config["sentences"], "survey": self.config["survey"]}

    def _key_lock(self, key: str) -> threading.Lock:
        with self._lock:
            return self._locks.setdefault(key, threading.Lock())

    def cleanup(self, now: float | None = None) -> set[str]:
        """30분이 지난 녹음과 그 녹음에서 만든 파일·받아쓰기 기록을 모두 지운다. 지운 take_id 를 돌려준다."""
        cutoff = (time.time() if now is None else now) - KEEP_S
        files = [p for p in self.root.iterdir() if p.is_file()]
        expired = set()
        for p in files:
            try:
                if p.stat().st_mtime < cutoff:
                    expired.add(p.name.split("_")[0])
            except FileNotFoundError:
                pass  # 다른 요청이 먼저 지움
        for p in files:
            if p.name.split("_")[0] in expired:
                p.unlink(missing_ok=True)
        with self._lock:
            for store in (self._texts, self._locks):
                for k in [k for k in store if k.split("_")[0] in expired]:
                    del store[k]
            for t in expired:
                self._take_sentence.pop(t, None)
        return expired

    def add_take(self, upload: Path, sentence_id: str | None) -> dict:
        self.cleanup()
        take_id = secrets.token_hex(8)
        raw = self.root / f"{take_id}_raw.wav"
        try:
            audio.convert_to_wav(upload, raw)
            duration = audio.duration_s(raw)
        except Exception as e:  # noqa: BLE001  (ffmpeg 가 읽지 못하는 파일, 깨진 녹음)
            raw.unlink(missing_ok=True)
            raise WorkshopError(400, "녹음을 읽지 못했어요. 다시 녹음해 주세요.") from e
        if duration > MAX_TAKE_S:
            raw.unlink(missing_ok=True)
            raise WorkshopError(400, f"녹음이 너무 길어요 ({duration:.0f}초). {MAX_TAKE_S:.0f}초 안으로 다시 녹음해 주세요.")
        with self._lock:
            self._take_sentence[take_id] = sentence_id if sentence_id in self.sentences else None
        return {"take_id": take_id, "duration_s": duration}

    def _input_wav(self, take_id: str, condition: str) -> Path:
        raw = self.root / f"{take_id}_raw.wav"
        if condition == "clean":
            return raw
        dst = self.root / f"{take_id}_{condition}.wav"
        with self._key_lock(dst.name):
            if not dst.is_file():
                degrade(raw, dst, condition, take_id)
        return dst

    def _transcribe_once(self, key: str, wav: Path) -> str:
        with self._key_lock(key + ":text"):  # 키가 take_id 로 시작해야 cleanup 이 함께 지운다
            if key not in self._texts:
                # 힌트(prompt) 없이: 손질 전과 후의 차이가 오직 소리 손질에서만 나오도록
                self._texts[key] = self.stt.transcribe(wav)
            return self._texts[key]

    def try_options(self, take_id: str, condition: str, options: dict[str, bool], sentence_id: str | None = None) -> dict:
        t0 = time.perf_counter()
        if condition not in CONDITIONS:
            raise WorkshopError(400, "소리 상태는 원래 소리 / 작은 소리 / 잡음 섞임 / 전화 소리 중에서 골라 주세요.")
        raw = self.root / f"{take_id}_raw.wav"
        if not TAKE_ID.fullmatch(take_id or "") or not raw.is_file():
            raise WorkshopError(404, "녹음을 찾을 수 없어요. 30분이 지나 지워졌을 수 있으니 다시 녹음해 주세요.")
        if sentence_id is None:
            sentence_id = self._take_sentence.get(take_id)
        reference = self.sentences.get(sentence_id) if sentence_id else None
        opts = {k: bool(options.get(k)) for k in OPTION_KEYS}
        same_input = not any(opts.values())

        inp = self._input_wav(take_id, condition)
        before_key = f"{take_id}_{condition}"

        def after() -> tuple[Path, str]:
            bits = "".join("1" if opts[k] else "0" for k in OPTION_KEYS)
            out = self.root / f"{before_key}_{bits}.wav"
            with self._key_lock(out.name):
                if not out.is_file():
                    audio.preprocess(inp, out, audio.PreprocessOptions(**opts))
            return out, self._transcribe_once(out.stem, out)

        if same_input:
            before_text = self._transcribe_once(before_key, inp)
            after_wav, after_text = inp, before_text
        else:
            with ThreadPoolExecutor(max_workers=2) as pool:  # 손질 전 받아쓰기와 손질 후 처리는 서로 독립
                fb, fa = pool.submit(self._transcribe_once, before_key, inp), pool.submit(after)
                before_text = fb.result()
                after_wav, after_text = fa.result()

        def per_100(text: str) -> float | None:
            v = cer(reference, text) if reference else None
            # 다른 문장을 읽으면 100 을 넘을 수 있어 "100글자 중 N개" 표현에 맞게 100 에서 자른다
            return None if v is None else min(100.0, round(v * 100, 1))

        return {
            "condition": condition,
            "options": opts,
            "before": {"text": before_text, "audio_url": audio_url(inp), "errors_per_100": per_100(before_text)},
            "after": {"text": after_text, "audio_url": audio_url(after_wav), "duration_s": audio.duration_s(after_wav),
                      "errors_per_100": per_100(after_text)},
            "same_input": same_input,
            "ms": int(round((time.perf_counter() - t0) * 1000)),
        }

    # ------------------------------------------------------------ 설문

    def validate_survey(self, answers: dict, comment: str | None) -> tuple[dict[str, int], str | None]:
        unknown = [k for k in answers if k not in self.question_ids]
        if unknown:
            raise WorkshopError(400, "설문에 없는 질문이 들어 있어요. 화면을 새로고침해 주세요.")
        missing = [q for q in self.question_ids if q not in answers]
        if missing:
            raise WorkshopError(400, f"아직 답하지 않은 질문이 {len(missing)}개 있어요.")
        # bool 은 int 의 하위형이라 따로 막는다 (true 가 1점으로 들어가지 않도록)
        if any(type(v) is not int or not 1 <= v <= 5 for v in answers.values()):
            raise WorkshopError(400, "답은 1부터 5 사이에서 골라 주세요.")
        comment = (comment or "").strip() or None
        if comment and len(comment) > MAX_COMMENT_CHARS:
            raise WorkshopError(400, f"남기실 말은 {MAX_COMMENT_CHARS}자까지 쓸 수 있어요.")
        return {q: answers[q] for q in self.question_ids}, comment

    def survey_results(self, rows: list[dict]) -> dict:
        questions = []
        for g in self.config["survey"]["groups"]:
            for q in g["questions"]:
                vals = [r["answers"][q["id"]] for r in rows if q["id"] in r["answers"]]
                questions.append({
                    "id": q["id"], "group": g["name"], "text": q["text"],
                    "average": round(sum(vals) / len(vals), 2) if vals else None,
                    "distribution": [vals.count(v) for v in range(1, 6)],  # [1점 수, 2점 수, … 5점 수]
                })
        return {"count": len(rows), "questions": questions, "comments": [r["comment"] for r in rows if r["comment"]]}


def audio_url(path: Path) -> str:
    return f"/api/workshop/audio/{path.name}"


def is_local_request(client_host: str | None, headers) -> bool:
    """진행자 PC 에서 직접 연 경우만. 터널(cloudflared·Tailscale)은 127.0.0.1 로 들어오지만 전달 헤더를 붙인다."""
    if headers.get("cf-connecting-ip") or headers.get("x-forwarded-for"):
        return False
    try:
        ip = ipaddress.ip_address(client_host or "")
    except ValueError:
        return False
    mapped = getattr(ip, "ipv4_mapped", None)
    return ip.is_loopback or bool(mapped and mapped.is_loopback)
