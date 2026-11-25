"""사례(유튜브 등) 일괄 테스트: 사례마다 A(그대로 받아 적기)와 B(들어줘요 상담원 화면)를 돌려 표로 남긴다.

    python tools/run_cases.py                # 녹음이 있으면 녹음, 없으면 대사(문장)로
    python tools/run_cases.py --text-only    # 녹음이 있어도 대사로만 (듣기 단계를 빼고 풀이만 비교)
    python tools/run_cases.py --case yt01 yt02
    python tools/run_cases.py --list         # 사례 목록과 채워진 칸만 보기 (모델을 부르지 않음)

설정은 .env 를 그대로 쓴다 (STT_PROVIDER / LLM_PROVIDER). 결과는 DB(storage/poc.db)에도 남고,
storage/cases/report_YYYYMMDD_HHMM.md / .csv 로 저장된다. storage/ 는 GitHub 에 올리지 않는다.
"""
from __future__ import annotations

import argparse
import csv
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.assist import case_audio_path, load_cases  # noqa: E402
from app.config import Settings  # noqa: E402


def fmt_score(s: dict | None) -> str:
    return "" if not s else f"{s['hit']}/{s['total']}"


def verdict(score: dict | None) -> str:
    """핵심 낱말이 모두 상담원 눈앞에 있으면 '이해 가능'. 채점할 낱말이 없으면 빈칸 (사람이 판정)."""
    if not score:
        return ""
    return "이해 가능" if score["hit"] == score["total"] else f"빠짐: {', '.join(score['missing'])}"


def list_cases(settings: Settings) -> int:
    cases = load_cases(settings.data_dir, settings.cases_audio_dir)
    print(f"사례 {len(cases)}개 (녹음 폴더: {settings.cases_audio_dir})\n")
    ready = 0
    for c in cases:
        has_audio = case_audio_path(c, settings.cases_audio_dir) is not None
        has_line = bool(c["caller_line"].strip())
        ready += has_audio or has_line
        marks = "".join([
            "녹음 ✓ " if has_audio else "녹음 - ",
            "대사 ✓ " if has_line else "대사 - ",
            "정답 ✓ " if c["keywords"] else "정답 - ",
        ])
        print(f"  {c['id']:<8} {marks} {c['title'][:50]}")
    print(f"\n돌릴 수 있는 사례: {ready}개 (녹음이나 대사가 있는 것). 빈 칸은 data/cases.json 에서 채워 주세요.")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--case", nargs="*", help="이 사례만 (id)")
    ap.add_argument("--text-only", action="store_true", help="녹음이 있어도 대사(문장)로만")
    ap.add_argument("--list", action="store_true", help="목록만 보기")
    ap.add_argument("--out", type=Path, default=None, help="결과 폴더 (기본 storage/cases)")
    args = ap.parse_args()
    # 콘솔이 cp949 여도 제목의 이모지·✓ 때문에 죽지 않도록
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")

    settings = Settings.from_env()
    if args.list:
        return list_cases(settings)

    from fastapi.testclient import TestClient

    from app.main import access_token, create_app, csv_safe

    cases = load_cases(settings.data_dir, settings.cases_audio_dir)
    if args.case:
        wanted = set(args.case)
        cases = [c for c in cases if c["id"] in wanted]
        missing = wanted - {c["id"] for c in cases}
        if missing:
            print(f"없는 사례 id: {', '.join(sorted(missing))}")
            return 2

    out_dir = args.out or settings.storage_dir / "cases"
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = f"{datetime.now():%Y%m%d_%H%M%S}"
    rows: list[dict] = []
    print(f"STT={settings.stt_provider}  LLM={settings.llm_provider}:{settings.llm_model}  사례 {len(cases)}개\n")

    with TestClient(create_app(settings)) as client:
        if settings.access_code:
            client.cookies.set("poc_access", access_token(settings.access_code))
        for c in cases:
            has_audio = case_audio_path(c, settings.cases_audio_dir) is not None
            line = c["caller_line"].strip()
            data = {"sim": "assist", "case_id": c["id"], "region": c["region"], "participant_code": "CASE"}
            if args.text_only or not has_audio:
                if not line:
                    print(f"  {c['id']:<8} 건너뜀 (녹음도 대사도 비어 있음)")
                    rows.append({"id": c["id"], "title": c["title"], "url": c["url"], "mode": "건너뜀"})
                    continue
                data["text"] = line
            r = client.post("/api/transcribe", data=data)
            if r.status_code != 200:
                print(f"  {c['id']:<8} 실패: {r.status_code} {r.text[:120]}")
                rows.append({"id": c["id"], "title": c["title"], "url": c["url"], "mode": f"실패 {r.status_code}"})
                continue
            body = r.json()
            a, b, assist, score = body["a"], body["b"], body["assist"] or {}, body["score"] or {}
            row = {
                "id": c["id"], "title": c["title"], "url": c["url"], "region": c["region"],
                "mode": "녹음" if body["input_mode"] == "audio" else "대사",
                "caller_line": line, "meaning": c["meaning"], "misheard": c["misheard"],
                "a_text": a["text"], "b_dialect": b["dialect_text"], "b_standard": b["standard_text"],
                "gist": assist.get("gist", ""), "check": assist.get("check", ""),
                "glossary": ", ".join(f"{g['word']}={g['meaning']}" for g in assist.get("glossary", [])),
                "score_a": fmt_score(score.get("a")), "score_b": fmt_score(score.get("b")),
                "verdict_a": verdict(score.get("a")), "verdict_b": verdict(score.get("b")),
                "ms": b["ms"] + (assist.get("ms") or 0), "run_id": body["run_id"],
                "human_a": "", "human_b": "",  # 조원이 아닌 사람이 보고 판정 (⑥ 확인)
            }
            rows.append(row)
            print(f"  {c['id']:<8} [{row['mode']}] A {row['score_a'] or '-':>4}  B {row['score_b'] or '-':>4}  {b['standard_text'][:40]}")

    fields = ["id", "title", "url", "region", "mode", "caller_line", "meaning", "misheard", "a_text", "b_dialect",
              "b_standard", "gist", "check", "glossary", "score_a", "score_b", "verdict_a", "verdict_b", "ms", "run_id",
              "human_a", "human_b"]
    csv_path = out_dir / f"report_{stamp}.csv"
    with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for row in rows:
            w.writerow({k: csv_safe(row.get(k, "")) for k in fields})

    md_path = out_dir / f"report_{stamp}.md"
    done = [r for r in rows if r.get("mode") in ("녹음", "대사")]
    scored = [r for r in done if r.get("score_a")]
    a_ok = sum(1 for r in scored if r["verdict_a"] == "이해 가능")
    b_ok = sum(1 for r in scored if r["verdict_b"] == "이해 가능")
    md = [
        f"# 사례 일괄 테스트 ({stamp})",
        "",
        f"- 설정: STT={settings.stt_provider}, LLM={settings.llm_provider}:{settings.llm_model}",
        f"- 사례 {len(rows)}개 중 돌린 것 {len(done)}개, 정답 낱말로 채점한 것 {len(scored)}개",
        f"- 핵심 낱말이 모두 보인 사례: A(그대로 받아 적기) {a_ok}/{len(scored)} · B(들어줘요) {b_ok}/{len(scored)}",
        "- '대사' 모드는 듣기 단계를 뺀 결과입니다 (문장을 받아 적었다고 치고 풀이만 비교). 실제 효과는 녹음으로 확인하세요.",
        "- 사람 판정(human_a/b) 칸은 조원이 아닌 사람에게 A 문장만 / B 화면을 보여 주고 뜻을 맞혔는지 적습니다.",
        "",
        "| id | 방식 | A 그대로 | B 표준어 | 요점(AI) | A | B |",
        "|---|---|---|---|---|---|---|",
    ]
    cell = lambda v: str(v or "").replace("|", "/").replace("\n", " ")  # noqa: E731
    for r in rows:
        md.append(f"| {r['id']} | {r.get('mode', '')} | {cell(r.get('a_text'))} | {cell(r.get('b_standard'))} | "
                  f"{cell(r.get('gist'))} | {r.get('score_a', '')} | {r.get('score_b', '')} |")
    md_path.write_text("\n".join(md) + "\n", encoding="utf-8")
    print(f"\n저장: {md_path}\n      {csv_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
