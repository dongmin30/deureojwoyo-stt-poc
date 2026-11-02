"""어르신의 두루뭉술한 말('거시기', '그거', '저번에 그거')을 찾아 문맥으로 뜻을 추정하는 기능.

추정은 STT 문장을 고치지 않는다. 받아 적은 문장은 그대로 두고, '이런 뜻 같다'는 가설과
상담사가 확인할 질문만 따로 내놓는다 (확인 없이 단정하면 엉뚱한 안내로 이어지므로).
"""
from __future__ import annotations

import json
import re

# 가리키는 대상이 말 속에 없는 표현. 이 중 하나라도 있으면 뜻 추정을 한다 (없으면 LLM 호출을 아낀다)
VAGUE_RE = re.compile(
    r"거시기|머시기|뭐시기|뭐시냐|머시냐|뭣이냐|뭐더라|뭐였더라|"
    r"(?<![가-힣])(?:그거|그것|저거|저것|이거|요거|고거)(?!참|든)|"
    r"(?<![가-힣])[그거]\s?뭐(?:냐|지)?(?![가-힣])|"
    r"있잖아|있잖여|있잖애|있제|안\s있나|"
    r"(?<![가-힣])그런\s?거|(?<![가-힣])그\s사람|"
    # '저번에 받은 혈압약' 처럼 대상을 말했으면 분명한 말이다. 뒤에 '그거·그'가 올 때만
    r"(?:저번에|지난번에)(?=(?:\s?[가-힣]+){0,2}\s?(?:그거|그것|그\s))"
)

CONFIDENCE_LEVELS = ("높음", "중간", "낮음")
MAX_HISTORY_TURNS = 6
MAX_TURN_CHARS = 300
MAX_HISTORY_CHARS = 20000  # 이보다 긴 history 필드는 버린다 (깊게 중첩된 JSON 으로 서버를 멈추지 못하게)
DEFAULT_QUESTION = "어떤 것을 말씀하시는지 조금만 더 자세히 말씀해 주시겠어요?"


def find_vague(text: str) -> list[str]:
    """두루뭉술한 표현을 나온 순서대로 (중복 없이)."""
    seen: list[str] = []
    for m in VAGUE_RE.finditer(text or ""):
        word = re.sub(r"\s+", " ", m.group(0))
        if word not in seen:
            seen.append(word)
    return seen


def strip_vague(text: str) -> str:
    """주제를 찾을 때 두루뭉술한 표현은 단서가 아니므로 뺀다."""
    return re.sub(r"\s+", " ", VAGUE_RE.sub(" ", text or "")).strip()


def parse_history(raw: str | None) -> list[dict]:
    """화면이 보낸 앞선 대화(JSON 목록)를 최근 몇 턴만, 길이를 잘라 받는다. 형식이 틀리면 빈 목록."""
    if not raw or len(raw) > MAX_HISTORY_CHARS:
        return []
    try:
        items = json.loads(raw)
    except (json.JSONDecodeError, ValueError, RecursionError):
        return []
    if not isinstance(items, list):
        return []
    turns = [
        {"role": t["role"], "content": str(t.get("content") or "").strip()[:MAX_TURN_CHARS]}
        for t in items
        if isinstance(t, dict) and t.get("role") in ("user", "assistant") and str(t.get("content") or "").strip()
    ]
    return turns[-MAX_HISTORY_TURNS:]


def history_text(history: list[dict]) -> str:
    names = {"user": "사용자", "assistant": "상담사"}
    return "\n".join(f"{names[t['role']]}: {t['content']}" for t in history)


def normalize_intent(obj: dict, vague: list[str]) -> dict:
    """LLM 출력을 {vague, guess, reason, confidence, question} 으로 다듬는다. 추정이 비면 확신은 '낮음'."""
    def text(key: str) -> str:
        v = obj.get(key)
        return v.strip() if isinstance(v, str) else ""

    guess, confidence = text("guess"), text("confidence")
    if confidence not in CONFIDENCE_LEVELS or not guess:
        confidence = "낮음"
    question = text("question") or DEFAULT_QUESTION
    return {"vague": vague, "guess": guess, "reason": text("reason"), "confidence": confidence, "question": question}


def counsel_hint(intent: dict) -> str:
    """B 경로 상담사에게 덧붙이는 지시: 추정을 단정하지 말고 먼저 확인하게 한다."""
    vague = ", ".join(f"'{v}'" for v in intent.get("vague") or [])
    question = intent.get("question") or DEFAULT_QUESTION
    if intent.get("guess"):
        return (
            "\n\n[말뜻 추정 — 확인 필요]\n"
            f"사용자가 {vague}처럼 두루뭉술하게 말했다. 앞뒤 상황으로 보면 '{intent['guess']}'라는 뜻으로 추정된다"
            f"(확신: {intent.get('confidence') or '낮음'}).\n"
            f"추정을 사실로 단정하지 말고, 먼저 \"{question}\"처럼 짧게 확인한 뒤 그 내용에 맞춰 안내하라."
        )
    return (
        "\n\n[말뜻 추정 — 확인 필요]\n"
        f"사용자가 {vague}처럼 말해 무엇을 가리키는지 분명하지 않다. 짐작으로 답하지 말고 \"{question}\"처럼 정중히 되물어라."
    )
