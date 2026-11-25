"""사례 영상에서 어르신(사투리) 말만 잘라 상담원 화면 사례로 넣는 도구.

    python tools/clip_case.py get yt01
        → 영상 소리를 받아(../음성/사례/원본/) 시간별로 받아 적은 초안을 보여 준다.
    python tools/clip_case.py cut yt01 --range 0:03.2-0:07.8 --range 0:12-0:15 \\
        --line "어르신이 한 말" --meaning "진짜 뜻" --misheard "상담원 반응" --keywords 배추 어머니 --region gyeongsang
        → 그 구간(여러 개면 이어 붙임)만 ../음성/사례/yt01.wav 로 저장하고 cases_local.json 에 적는다.

받은 소리와 자른 파일은 저장소 밖(CASES_AUDIO_DIR)에만 둔다. 수업 발표용으로만 쓰고 GitHub·외부에 올리지 않는다.
초안 받아쓰기는 Whisper 결과라 사투리를 틀리게 적는다 (그걸 고치는 게 우리 시스템). --line 은 영상 자막·귀로 확인해 직접 적는다.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app import audio  # noqa: E402
from app.assist import load_cases  # noqa: E402
from app.config import Settings  # noqa: E402

SR = audio.SAMPLE_RATE


def parse_time(t: str) -> float:
    """'83.5', '1:23.5', '0:01:23' → 초."""
    parts = t.strip().split(":")
    if not parts or len(parts) > 3:
        raise ValueError(t)
    sec = 0.0
    for p in parts:
        sec = sec * 60 + float(p)
    return sec


def parse_range(r: str) -> tuple[float, float]:
    m = re.fullmatch(r"\s*([\d:.]+)\s*-\s*([\d:.]+)\s*", r)
    if not m:
        raise argparse.ArgumentTypeError(f"구간은 시작-끝 형식이어야 합니다 (예: 0:03.2-0:07.8): {r}")
    s, e = parse_time(m.group(1)), parse_time(m.group(2))
    if e <= s:
        raise argparse.ArgumentTypeError(f"끝이 시작보다 뒤여야 합니다: {r}")
    return s, e


def mmss(sec: float) -> str:
    return f"{int(sec // 60)}:{sec % 60:04.1f}"


def find_case(settings: Settings, case_id: str) -> dict:
    case = next((c for c in load_cases(settings.data_dir, settings.cases_audio_dir) if c["id"] == case_id), None)
    if not case:
        sys.exit(f"없는 사례 id: {case_id} (python tools/run_cases.py --list 로 확인)")
    return case


def cmd_get(settings: Settings, args) -> int:
    case = find_case(settings, args.case_id)
    if not case["url"]:
        sys.exit(f"{args.case_id} 에는 영상 주소(url)가 없습니다")
    src_dir = settings.cases_audio_dir / "원본"
    src_dir.mkdir(parents=True, exist_ok=True)
    full = src_dir / f"{args.case_id}_full.wav"
    if not full.is_file() or args.force:
        print(f"영상 소리 받는 중: {case['url']}")
        tmpl = str(src_dir / f"{args.case_id}.%(ext)s")
        r = subprocess.run([sys.executable, "-m", "yt_dlp", "-f", "bestaudio/best", "--no-playlist",
                            "--ffmpeg-location", audio.ffmpeg_exe(), "-o", tmpl, case["url"]])
        if r.returncode != 0:
            sys.exit("내려받기 실패 (python -m pip install -U yt-dlp 로 최신판을 받아 다시 해 보세요)")
        got = [p for p in src_dir.glob(f"{args.case_id}.*") if p.suffix not in (".wav", ".txt", ".part")]
        if not got:
            sys.exit("받은 파일을 찾지 못했습니다")
        audio.convert_to_wav(got[0], full)
        for p in got:
            p.unlink(missing_ok=True)  # 16k 모노 wav 하나만 남긴다
    print(f"원본 소리: {full} ({audio.duration_s(full):.1f}초)\n")

    if args.no_draft:
        return 0
    if settings.stt_provider != "local":
        print("초안 받아쓰기는 STT_PROVIDER=local 일 때만 합니다. 소리를 들으며 구간을 직접 정하세요.")
        return 0
    import os

    import soundfile as sf

    from app.stt import LocalWhisperSTT

    stt = LocalWhisperSTT(settings.local_whisper_model, os.getenv("LOCAL_WHISPER_DEVICE", "cpu").strip() or "cpu")
    data, _ = sf.read(str(full), dtype="float32", always_2d=False)
    segments, _ = stt._get_model().transcribe(data, language="ko", beam_size=5, vad_filter=True)
    lines = [f"{i:>2}. {mmss(s.start)}-{mmss(s.end)}  {s.text.strip()}" for i, s in enumerate(segments, 1)]
    note = src_dir / f"{args.case_id}_초안.txt"
    note.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("시간별 받아쓰기 초안 (Whisper 그대로 — 사투리는 틀리게 적혀 있을 수 있음):")
    print("\n".join(lines))
    print(f"\n저장: {note}")
    print("어르신이 말한 구간만 골라 다음처럼 자르세요:\n"
          f"  python tools/clip_case.py cut {args.case_id} --range 시작-끝 [--range ...] --line \"어르신 말\" --keywords 낱말 ...")
    return 0


def cmd_cut(settings: Settings, args) -> int:
    case = find_case(settings, args.case_id)
    full = settings.cases_audio_dir / "원본" / f"{args.case_id}_full.wav"
    if not full.is_file():
        sys.exit(f"먼저 받으세요: python tools/clip_case.py get {args.case_id}")
    import numpy as np
    import soundfile as sf

    data, sr = sf.read(str(full), dtype="float32", always_2d=False)
    gap = np.zeros(int(0.4 * sr), dtype=np.float32)  # 구간 사이 짧은 쉼
    pieces = []
    for s, e in args.range:
        a, b = int(s * sr), min(int(e * sr), len(data))
        if a >= len(data):
            sys.exit(f"구간이 영상 길이({len(data) / sr:.1f}초)를 넘습니다: {mmss(s)}")
        if pieces:
            pieces.append(gap)
        pieces.append(data[a:b])
    out = settings.cases_audio_dir / f"{args.case_id}.wav"
    sf.write(out, np.concatenate(pieces), sr, subtype="PCM_16")
    print(f"저장: {out} ({sum(len(p) for p in pieces) / sr:.1f}초, 구간 {len(args.range)}개)")

    # cases_local.json 에 이 사례의 녹음·대사를 적는다 (저장소의 data/cases.json 은 건드리지 않음)
    local = settings.cases_audio_dir / "cases_local.json"
    items = json.loads(local.read_text(encoding="utf-8")) if local.is_file() else []
    entry = next((x for x in items if x.get("id") == args.case_id), None)
    if entry is None:
        entry = {"id": args.case_id}
        items.append(entry)
    entry["audio"] = out.name
    entry["clip"] = ", ".join(f"{mmss(s)}-{mmss(e)}" for s, e in args.range)
    for key, val in (("caller_line", args.line), ("meaning", args.meaning), ("misheard", args.misheard),
                     ("region", args.region), ("situation", args.situation)):
        if val:
            entry[key] = val
    if args.keywords:
        entry["keywords"] = args.keywords
    local.write_text(json.dumps(items, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"적음: {local} 의 {args.case_id}")
    missing = [k for k in ("caller_line", "keywords") if not entry.get(k) and not case.get(k)]
    if missing:
        print(f"아직 빈 칸: {', '.join(missing)} (채점하려면 --keywords, 화면에 대사를 띄우려면 --line)")
    if not entry.get("region") and case["region"] == "none":
        print("지역이 '모름/표준어'입니다. 사투리 사전을 쓰려면 --region gyeongsang 처럼 지정하세요.")
    print("서버를 다시 켜면(stop.bat → start.bat) 상담원 화면에 '녹음으로 해 보기'가 생깁니다.")
    return 0


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    g = sub.add_parser("get", help="영상 소리 받기 + 시간별 받아쓰기 초안")
    g.add_argument("case_id")
    g.add_argument("--force", action="store_true", help="이미 받았어도 다시 받기")
    g.add_argument("--no-draft", action="store_true", help="받아쓰기 초안 없이 소리만")
    c = sub.add_parser("cut", help="어르신 말 구간만 잘라 사례 녹음으로")
    c.add_argument("case_id")
    c.add_argument("--range", type=parse_range, action="append", required=True, help="시작-끝 (예: 0:03.2-0:07.8), 여러 번 가능")
    c.add_argument("--line", help="어르신 말 (사투리 그대로)")
    c.add_argument("--meaning", help="진짜 뜻 (표준어)")
    c.add_argument("--misheard", help="영상 속 상담원이 잘못 알아들은 말")
    c.add_argument("--situation", help="상황")
    c.add_argument("--keywords", nargs="+", help="채점용 정답 낱말 (표준어)")
    c.add_argument("--region", choices=["gyeongsang", "jeolla", "chungcheong", "jeju", "none"])
    args = ap.parse_args()
    settings = Settings.from_env()
    return cmd_get(settings, args) if args.cmd == "get" else cmd_cut(settings, args)


if __name__ == "__main__":
    sys.exit(main())
