"""상담원 화면: 사람 상담원이 어르신 말을 듣는 동안 옆에 띄워 주는 자막·풀이와, 사례(유튜브 등) 목록·채점.

사람 상담원은 귀로 듣고 이해해야 한다. 사투리나 어눌한 발음을 못 알아들으면 엉뚱하게 응대한다.
상담원 화면은 받아 적은 문장(사투리 그대로)과 표준어 문장, 사투리 낱말 풀이, 한 줄 요점을 함께 보여 준다.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path

log = logging.getLogger(__name__)

# 사례 대사·정답에 쓰는 '여러 표기 중 하나' 구분자 (배추|배차)
ALT_SEP = "|"


def glossary(text: str, entries: dict[str, str]) -> list[dict]:
    """문장에 나온 사전 방언 낱말과 뜻을 나온 순서대로. 긴 낱말이 짧은 낱말보다 먼저 자리를 차지한다."""
    text = text or ""
    taken: list[tuple[int, int]] = []
    found: list[tuple[int, dict]] = []
    for word in sorted(entries, key=len, reverse=True):
        if len(word) == 1:
            # 한 음절 낱말(와 → 왜)은 낱말 전체일 때만 (사과와 ↛ 사과왜)
            pattern = rf"(?<![가-힣]){re.escape(word)}(?![가-힣])"
        else:
            pattern = re.escape(word)
        for m in re.finditer(pattern, text):
            s, e = m.span()
            if any(s < te and ts < e for ts, te in taken):
                continue
            taken.append((s, e))
            found.append((s, {"word": word, "meaning": entries[word]}))
            break  # 같은 낱말은 한 번만 풀이
    seen: set[str] = set()
    out = []
    for _, g in sorted(found, key=lambda x: x[0]):
        if g["word"] not in seen:
            seen.add(g["word"])
            out.append(g)
    return out


def _squash(text: str) -> str:
    return re.sub(r"[\s.,!?~·'\"]", "", text or "")


def keyword_score(text: str, keywords: list[str]) -> dict | None:
    """정답 핵심 낱말이 문장에 몇 개 들어 있나. 띄어쓰기는 보지 않는다. 'A|B' 는 둘 중 하나만 있어도 맞음."""
    keywords = [k.strip() for k in keywords or [] if k and k.strip()]
    if not keywords:
        return None
    flat = _squash(text)
    hit, missing = [], []
    for k in keywords:
        alts = [_squash(a) for a in k.split(ALT_SEP) if a.strip()]
        (hit if any(a and a in flat for a in alts) else missing).append(k)
    return {"hit": len(hit), "total": len(keywords), "missing": missing}


# ------------------------------------------------------------ 사례 목록

CASE_FIELDS = ("id", "title", "url", "channel", "kind", "who_fails", "region", "situation",
               "caller_line", "misheard", "meaning", "keywords", "audio", "source", "note")


def _clean_case(raw: dict, origin: str) -> dict | None:
    if not isinstance(raw, dict) or not str(raw.get("id") or "").strip():
        return None
    case = {k: raw.get(k, "") for k in CASE_FIELDS}
    case["id"] = str(case["id"]).strip()
    kw = raw.get("keywords")
    case["keywords"] = [str(k) for k in kw if str(k).strip()] if isinstance(kw, list) else []
    for k in CASE_FIELDS:
        if k != "keywords" and not isinstance(case[k], str):
            case[k] = "" if case[k] is None else str(case[k])
    case["origin"] = origin
    return case


def load_cases(data_dir: Path, audio_dir: Path | None) -> list[dict]:
    """data/cases.json(저장소에 올리는 목록) + 녹음 폴더의 cases_local.json(올리지 않는 목록).

    같은 id 가 둘 다 있으면 로컬 쪽 칸이 비어 있지 않은 것만 덮어쓴다 (영상 대사·녹음 파일을 로컬에만 둘 때).
    """
    cases: dict[str, dict] = {}
    sources = [(data_dir / "cases.json", "repo")]
    if audio_dir:
        sources.append((audio_dir / "cases_local.json", "local"))
    for path, origin in sources:
        if not path.is_file():
            continue
        try:
            with open(path, encoding="utf-8") as f:
                items = json.load(f)
            if not isinstance(items, list):
                raise ValueError("최상위는 사례 목록(배열)이어야 합니다")
        except (OSError, ValueError) as e:
            # 손으로 고치는 파일이라 틀릴 수 있다: 서버는 띄우고 이 파일만 건너뛴다
            log.warning("사례 파일을 읽지 못해 건너뜀 (%s): %s", path, e)
            continue
        for raw in items:
            case = _clean_case(raw, origin)
            if not case:
                continue
            if case["id"] in cases:
                base = cases[case["id"]]
                for k, v in case.items():
                    if v and k != "origin":
                        base[k] = v
                base["origin"] = "repo+local"
            else:
                cases[case["id"]] = case
    for case in cases.values():
        # 지역 기본값은 합친 뒤에 채운다 (로컬 파일에 지역을 안 적어도 저장소 쪽 지역이 유지되도록)
        case["region"] = case["region"] or "none"
    return list(cases.values())


def case_audio_path(case: dict, audio_dir: Path | None) -> Path | None:
    """사례 녹음 파일 (녹음 폴더 기준 상대 경로). 없으면 None."""
    name = (case.get("audio") or "").strip()
    if not name or not audio_dir:
        return None
    root = audio_dir.resolve()
    path = (root / name).resolve()
    # 녹음 폴더(또는 그 바로 옆 폴더, 예: ../시연후보) 밖은 내보내지 않는다
    allowed = (root, root.parent)
    if not any(a == path.parent or a in path.parents for a in allowed):
        return None
    return path if path.is_file() else None


def public_case(case: dict, audio_dir: Path | None) -> dict:
    """화면에 보내는 사례 정보 (PC 안의 파일 경로는 보내지 않는다)."""
    out = {k: v for k, v in case.items() if k != "audio"}
    out["has_audio"] = case_audio_path(case, audio_dir) is not None
    out["has_line"] = bool(case.get("caller_line", "").strip())
    return out
