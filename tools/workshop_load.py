"""워크숍 실습 동시 사용 시험: 참가자 N명이 한꺼번에 녹음을 올리고 손질 비교를 누를 때 얼마나 기다리는지 잰다.

    python tools/workshop_load.py --wav 경로.wav                       # 30명, 1인당 2번 비교, 0~20초 사이에 흩어져 시작
    python tools/workshop_load.py --wav 경로.wav --jitter 0            # 최악: 모두 같은 순간에 시작
    python tools/workshop_load.py --wav 경로.wav --url http://127.0.0.1:8013 --users 30 --tries 2

소리 파일은 읽기만 한다 (저장소에 복사하지 않음). 서버에 접속 코드가 걸려 있으면 --code 로 넣는다.
"""
from __future__ import annotations

import argparse
import random
import sys
import threading
import time
from pathlib import Path

import httpx

# 참가자마다 다른 조합을 고르도록 돌려 쓴다 (실습 화면의 '이렇게 해 보세요' 조합 포함)
TRY_PLANS = [
    ("clean", {"vad": True}),
    ("noise", {"denoise": True}),
    ("noise", {"vad": True, "loudnorm": True, "tempo": True, "clarity": True, "denoise": True}),
    ("quiet", {"loudnorm": True}),
    ("phone", {"clarity": True}),
    ("clean", {"tempo": True}),
]


def percentile(values: list[float], q: float) -> float:
    s = sorted(values)
    k = (len(s) - 1) * q
    lo, hi = int(k), min(int(k) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://127.0.0.1:8013")
    ap.add_argument("--wav", type=Path, required=True)
    ap.add_argument("--users", type=int, default=30)
    ap.add_argument("--tries", type=int, default=2)
    ap.add_argument("--jitter", type=float, default=20.0, help="시작 시각을 0~N초 사이로 흩뜨림 (0 = 모두 동시에)")
    ap.add_argument("--sentence", default="s1", help="녹음과 함께 보낼 문장 id (빈칸이면 보내지 않음)")
    ap.add_argument("--code", help="서버 접속 코드 (ACCESS_CODE 가 걸려 있을 때)")
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("--seed", type=int, default=1)
    args = ap.parse_args()

    data = args.wav.read_bytes()
    rng = random.Random(args.seed)
    starts = [rng.uniform(0, args.jitter) if args.jitter > 0 else 0.0 for _ in range(args.users)]
    lock = threading.Lock()
    waits: dict[str, list[float]] = {"take": [], "try": []}
    failures: list[str] = []
    gate = threading.Barrier(args.users)

    def user(i: int) -> None:
        with httpx.Client(base_url=args.url, timeout=args.timeout) as c:
            try:
                if args.code:
                    c.post("/api/login", json={"code": args.code}).raise_for_status()
                gate.wait()  # 모두 준비된 뒤 같은 기준 시각에서 출발
            except Exception as e:  # noqa: BLE001  (한 명이라도 준비에 실패하면 모두 멈춘다)
                gate.abort()
                with lock:
                    failures.append(f"user {i}: 준비 실패 {e!r}")
                return
            time.sleep(starts[i])
            try:
                t = time.perf_counter()
                form = {"sentence_id": args.sentence} if args.sentence else {}
                r = c.post("/api/workshop/take", files={"audio": (args.wav.name, data, "audio/wav")}, data=form)
                dt = time.perf_counter() - t
                if r.status_code != 200:
                    raise RuntimeError(f"take {r.status_code}: {r.text[:120]}")
                with lock:
                    waits["take"].append(dt)
                take_id = r.json()["take_id"]
                for k in range(args.tries):
                    condition, opts = TRY_PLANS[(i + k) % len(TRY_PLANS)]
                    t = time.perf_counter()
                    r = c.post("/api/workshop/try", json={"take_id": take_id, "condition": condition, **opts})
                    dt = time.perf_counter() - t
                    if r.status_code != 200:
                        raise RuntimeError(f"try {r.status_code}: {r.text[:120]}")
                    with lock:
                        waits["try"].append(dt)
            except Exception as e:  # noqa: BLE001
                with lock:
                    failures.append(f"user {i}: {e}")

    print(f"{args.url}  참가자 {args.users}명 × 비교 {args.tries}번, 시작 흩뜨림 0~{args.jitter:g}초, 소리 {len(data) / 1e6:.1f}MB",
          flush=True)
    t0 = time.perf_counter()
    threads = [threading.Thread(target=user, args=(i,)) for i in range(args.users)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    total = time.perf_counter() - t0

    print(f"전체 {total:.1f}초")
    print(f"{'요청':<6}{'수':>5}{'p50':>9}{'p90':>9}{'max':>9}   (초)")
    for name in ("take", "try"):
        v = waits[name]
        if v:
            print(f"{name:<6}{len(v):>5}{percentile(v, .5):>9.2f}{percentile(v, .9):>9.2f}{max(v):>9.2f}")
        else:
            print(f"{name:<6}{0:>5}{'-':>9}{'-':>9}{'-':>9}")
    print(f"실패 {len(failures)}건")
    for f in failures[:20]:
        print("  " + f)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
