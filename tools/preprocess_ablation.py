"""전처리(손질)를 하나씩 켜고 끄며 받아쓰기 정확도(CER)가 어떻게 달라지는지 재는 도구 (12주차).

    python tools/preprocess_ablation.py run                  # AI Hub 샘플로 측정 (이어하기 가능)
    python tools/preprocess_ablation.py run --dir 폴더       # 다른 조 자료: 소리 파일 + 같은 이름의 .txt(정답 문장)
    python tools/preprocess_ablation.py summary              # results.csv → summary.json, report.md

측정 대상은 실제 서비스 코드(app.audio.preprocess)와 STT(app.stt)다. 힌트·LLM 보정 없이 소리 손질만 바꾼다.
모든 파일은 저장소 밖(기본 ../12주차_전처리실험)에만 저장한다. AI Hub 원본·받아쓰기는 재배포 금지.
"""
from __future__ import annotations

import argparse
import csv
import glob
import json
import math
import os
import random
import subprocess
import sys
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

import numpy as np  # noqa: E402

from app import audio  # noqa: E402
from app.config import Settings  # noqa: E402
from app.metrics import cer, normalize_for_cer  # noqa: E402

SR = audio.SAMPLE_RATE
AUDIO_ROOT = ROOT.parent / "음성"
DEFAULT_OUT = ROOT.parent / "12주차_전처리실험"

CONDITIONS = {"clean": "원본", "quiet": "작은 소리(-24 dB)", "noise": "잡음(SNR 10 dB)", "phone": "전화 음질(8 kHz)"}
SETTINGS = {
    "off": "손질 없음(기준)",
    "repeat": "대조: 같은 소리 재실행",  # Whisper 는 재시도 때 무작위가 섞여 같은 입력도 결과가 달라질 수 있다
    "placebo": "대조: 음량 -0.5 dB",
    "loudnorm": "음량 정규화",
    "vad": "긴 무음 단축",
    "denoise": "잡음 제거",
    "tempo": "속도 1.15배",
    "clarity": "자음 강조",
    "all": "전부 켬",
}
FIELDS = ["group", "clip", "condition", "setting", "cer", "ref_len", "hyp_len", "dur_in", "dur_out", "ms", "text"]


# ---------------------------------------------------------------- 자료 목록

def elderly_dialect_clips() -> list[dict]:
    """AI Hub 중·노년층 방언 샘플의 1인 발화 (강원·경상). 2인 발화는 화자가 섞여 뺀다."""
    out = []
    for p in sorted(glob.glob(str(AUDIO_ROOT / "Sample" / "02.라벨링데이터" / "*" / "*" / "*.json"))):
        if "2인" in p:
            continue
        j = json.loads(Path(p).read_text(encoding="utf-8"))
        wav = Path(p.replace("02.라벨링데이터", "01.원천데이터")).with_suffix(".wav")
        ref = (j["transcription"].get("dialect") or "").strip()
        if wav.is_file() and ref:
            out.append({"group": "방언 낭독" if "따라" in p else "방언 자유발화", "clip": wav.stem, "src": wav, "ref": ref,
                        "speaker": j["speaker"][0]["speakerId"]})
    return out


def elderly_command_clips(n: int, seed: int) -> list[dict]:
    """AI Hub 노년층 AI 비서 명령어(서울·경기말). 파일을 고르기 전에 시드를 정해 무작위로 뽑는다."""
    labels = sorted(glob.glob(str(AUDIO_ROOT / "노인남녀" / "라벨링데이터" / "*" / "*" / "*.json")))
    wavs = {Path(p).stem: Path(p) for p in glob.glob(str(AUDIO_ROOT / "노인남녀" / "원천데이터" / "*" / "*" / "*.wav"))}
    out = []
    for p in random.Random(seed).sample(labels, min(n, len(labels))):
        j = json.loads(Path(p).read_text(encoding="utf-8"))
        wav = wavs.get(Path(p).stem)
        if wav:
            out.append({"group": "어르신 명령어", "clip": wav.stem, "src": wav, "ref": j["전사정보"]["LabelText"].strip(),
                        "speaker": j["화자정보"]["SpeakerName"]})
    return out


def folder_clips(folder: Path) -> list[dict]:
    out = []
    for txt in sorted(folder.glob("*.txt")):
        src = next((p for p in folder.glob(txt.stem + ".*") if p.suffix.lower() != ".txt"), None)
        if src:
            out.append({"group": folder.name, "clip": txt.stem, "src": src, "ref": txt.read_text(encoding="utf-8").strip(),
                        "speaker": ""})
    return out


# ---------------------------------------------------------------- 입력 상태 만들기

def pink_noise(n: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    spec = np.fft.rfft(rng.standard_normal(n))
    spec /= np.sqrt(np.maximum(np.fft.rfftfreq(n, 1 / SR), 20.0))
    x = np.fft.irfft(spec, n)
    return x / (np.sqrt(np.mean(x**2)) + 1e-12)


def degrade(base: Path, dst: Path, condition: str, clip: str) -> None:
    if condition == "phone":
        tmp = dst.with_name(dst.stem + "_8k.wav")
        subprocess.run([audio.ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y", "-i", str(base),
                        "-af", "highpass=f=300,lowpass=f=3400", "-ar", "8000", "-c:a", "pcm_mulaw", str(tmp)], check=True)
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


def options_for(setting: str) -> audio.PreprocessOptions:
    if setting == "all":
        return audio.PreprocessOptions(loudnorm=True, vad=True, denoise=True, tempo=True, clarity=True)
    flags = {k: k == setting for k in ("loudnorm", "vad", "denoise", "tempo", "clarity")}
    return audio.PreprocessOptions(**flags)


def apply_setting(src: Path, dst: Path, setting: str) -> None:
    if setting == "placebo":
        x, _ = audio.read_wav(src)
        audio.write_wav(dst, x * 10 ** (-0.5 / 20))
    else:
        audio.preprocess(src, dst, options_for(setting))


# ---------------------------------------------------------------- 측정

def cmd_run(args) -> int:
    import time

    from app.stt import LocalWhisperSTT

    settings = Settings.from_env()
    if settings.stt_provider != "local":
        sys.exit("STT_PROVIDER=local 일 때만 측정합니다")
    out: Path = args.out
    work = out / "_work"
    work.mkdir(parents=True, exist_ok=True)
    if args.dir:
        clips = folder_clips(Path(args.dir))
    else:
        clips = elderly_dialect_clips() + elderly_command_clips(args.commands, args.seed)
    if args.limit:
        clips = clips[: args.limit]
    if not clips:
        sys.exit("자료를 찾지 못했습니다")
    (out / "clips.json").write_text(json.dumps([{**c, "src": str(c["src"])} for c in clips], ensure_ascii=False, indent=1),
                                    encoding="utf-8")

    results = out / args.results
    done = set()
    if results.is_file():
        with results.open(encoding="utf-8-sig", newline="") as f:
            done = {(r["clip"], r["condition"], r["setting"]) for r in csv.DictReader(f)}
    new_file = not results.is_file()
    stt = LocalWhisperSTT(settings.local_whisper_model, os.getenv("LOCAL_WHISPER_DEVICE", "cpu").strip() or "cpu")
    total = len(clips) * len(CONDITIONS) * len(SETTINGS)
    print(f"자료 {len(clips)}개 × 입력 상태 {len(CONDITIONS)} × 손질 {len(SETTINGS)} = {total}회 (이미 {len(done)}회 완료)", flush=True)
    t_start, count = time.perf_counter(), 0
    with results.open("a", encoding="utf-8-sig" if new_file else "utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        if new_file:
            w.writeheader()
        for c in clips:
            if all((c["clip"], cond, s) in done for cond in CONDITIONS for s in SETTINGS):
                continue
            base = work / "base.wav"
            audio.convert_to_wav(c["src"], base)
            for cond in CONDITIONS:
                deg = work / f"deg_{cond}.wav"
                degrade(base, deg, cond, c["clip"])
                for s in SETTINGS:
                    if (c["clip"], cond, s) in done:
                        continue
                    pre = work / "pre.wav"
                    apply_setting(deg, pre, s)
                    t = time.perf_counter()
                    text = stt.transcribe(pre)
                    w.writerow({"group": c["group"], "clip": c["clip"], "condition": cond, "setting": s,
                                "cer": cer(c["ref"], text), "ref_len": len(normalize_for_cer(c["ref"])),
                                "hyp_len": len(normalize_for_cer(text)), "dur_in": audio.duration_s(deg),
                                "dur_out": audio.duration_s(pre), "ms": int((time.perf_counter() - t) * 1000), "text": text})
                    count += 1
            f.flush()
            print(f"{c['clip']}  ({count}회, {time.perf_counter() - t_start:.0f}초)", flush=True)
    return 0


# ---------------------------------------------------------------- 집계

def boot_ci(diff: np.ndarray, seed: int = 0, reps: int = 4000) -> tuple[float, float]:
    rng = np.random.default_rng(seed)
    means = diff[rng.integers(0, len(diff), (reps, len(diff)))].mean(axis=1)
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def compare(rows: list[dict], setting: str) -> dict | None:
    """같은 파일끼리 짝지어 setting - off 의 CER 차이를 낸다. 음수면 좋아진 것."""
    base = {r["clip"]: float(r["cer"]) for r in rows if r["setting"] == "off"}
    pair = [(r["clip"], float(r["cer"]) - base[r["clip"]], r) for r in rows if r["setting"] == setting and r["clip"] in base]
    if not pair:
        return None
    d = np.array([p[1] for p in pair])
    low, high = boot_ci(d)
    better, worse = int((d < -1e-9).sum()), int((d > 1e-9).sum())
    return {"n": len(d), "mean_cer": float(np.mean([base[p[0]] + p[1] for p in pair])), "delta": float(d.mean()),
            "ci_low": low, "ci_high": high, "better": better, "worse": worse,
            "same": int((np.abs(d) <= 1e-9).sum()), "p": sign_test(better, worse),
            "too_long": int(sum(float(p[2]["hyp_len"]) > 1.3 * float(p[2]["ref_len"]) for p in pair))}


def sign_test(better: int, worse: int) -> float:
    """좋아진 파일 수와 나빠진 파일 수가 반반에서 벗어난 정도 (양측 부호 검정)."""
    n = better + worse
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, i) for i in range(min(better, worse) + 1)) / 2**n
    return min(1.0, 2 * tail)


def add_verdicts(by_condition: dict) -> None:
    """여러 비교를 한꺼번에 하므로 Holm 보정을 통과해야 '확실'로 본다. 통과하지 못하면 '의심'까지만 쓴다."""
    tests = sorted((v["p"], c, s) for c, d in by_condition.items() for s, v in d.items() if v and s != "off")
    adj = 0.0
    for i, (p, c, s) in enumerate(tests):
        adj = max(adj, min(1.0, p * (len(tests) - i)))
        v = by_condition[c][s]
        v["p_holm"] = adj
        helped = v["better"] > v["worse"] if v["better"] != v["worse"] else v["delta"] < 0
        direction = "도움" if helped else "해"
        suspected = p < 0.05 or v["ci_high"] < 0 or v["ci_low"] > 0
        v["verdict"] = f"{direction} 확실" if adj < 0.05 else f"{direction} 의심" if suspected else "차이 불분명"


def cmd_summary(args) -> int:
    out: Path = args.out
    with (out / args.results).open(encoding="utf-8-sig", newline="") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        sys.exit("결과가 없습니다")
    conds = [c for c in CONDITIONS if any(r["condition"] == c for r in rows)]
    groups = sorted({r["group"] for r in rows})
    summary: dict = {"n_clips": len({r["clip"] for r in rows}), "n_runs": len(rows), "groups": {},
                     "by_condition": {}, "by_group": {}}
    for g in groups:
        summary["groups"][g] = len({r["clip"] for r in rows if r["group"] == g})
    for cond in conds:
        cr = [r for r in rows if r["condition"] == cond]
        summary["by_condition"][cond] = {s: compare(cr, s) for s in SETTINGS}
        summary["by_group"][cond] = {
            g: {s: compare([r for r in cr if r["group"] == g], s) for s in SETTINGS} for g in groups}
    add_verdicts(summary["by_condition"])
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")

    lines = [f"# 전처리 켜고 끄기 결과 (파일 {summary['n_clips']}개, 측정 {summary['n_runs']}회)", "",
             "CER 은 낮을수록 좋다. 변화는 손질 없음 대비 차이(%p)이고 괄호는 95% 신뢰구간(파일 단위 부트스트랩)이다.", ""]
    for cond in conds:
        lines += [f"## {CONDITIONS[cond]}", "", "| 손질 | 평균 CER | 변화 | 좋아짐/나빠짐/같음 | 판정 |", "|---|---|---|---|---|"]
        for s, label in SETTINGS.items():
            v = summary["by_condition"][cond][s]
            if v:
                lines.append(f"| {label} | {v['mean_cer'] * 100:.1f}% | {v['delta'] * 100:+.1f}%p "
                             f"({v['ci_low'] * 100:+.1f}~{v['ci_high'] * 100:+.1f}) | {v['better']}/{v['worse']}/{v['same']} | "
                             f"{'-' if s == 'off' else v['verdict']} |")
        lines.append("")
    (out / "report.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines))
    return 0


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["run", "summary"])
    ap.add_argument("--out", type=Path, default=DEFAULT_OUT)
    ap.add_argument("--results", default="results.csv")
    ap.add_argument("--dir", help="다른 조 자료 폴더 (소리 파일 + 같은 이름 .txt)")
    ap.add_argument("--commands", type=int, default=40, help="어르신 명령어 표본 수")
    ap.add_argument("--seed", type=int, default=12)
    ap.add_argument("--limit", type=int, help="앞의 N개만 (시험용)")
    args = ap.parse_args()
    return cmd_run(args) if args.cmd == "run" else cmd_summary(args)


if __name__ == "__main__":
    sys.exit(main())
