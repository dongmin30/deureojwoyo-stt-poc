"""은행 상담원 시뮬레이션 (/bank): 같은 통화를 '보정 없이'와 '들어줘요'로 받아 적고, 같은 업무 안내 검색에 넣는다.

검색은 양쪽에 똑같이 쓴다 (음절 bigram + BM25, AI 를 쓰지 않아 결과가 흔들리지 않는다).
달라지는 것은 검색에 넣는 글뿐이다: 보정 없이 받아 적은 글 / 들어줘요 화면에 뜬 글(표준어 문장 + 요점).
"""
from __future__ import annotations

import json
from pathlib import Path

from .search import RELATED_MIN_SCORE, SearchEngine


class Bank:
    def __init__(self, data_dir: Path):
        path = data_dir / "bank.json"
        data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        self.tasks: list[dict] = data.get("tasks", [])
        self.scenarios: list[dict] = data.get("scenarios", [])
        self._engine = SearchEngine(self.tasks) if self.tasks else None

    def scenario(self, scenario_id: str) -> dict | None:
        return next((s for s in self.scenarios if s["id"] == scenario_id), None)

    def route(self, text: str) -> dict:
        """글로 업무 안내를 찾는다. 관련 있다고 볼 점수에 못 미치면 task 는 None (= 상담원이 다시 여쭤봐야 함)."""
        found = self._engine.search(text, 1) if self._engine else []
        top = found[0] if found else None
        ok = bool(top) and top["score"] >= RELATED_MIN_SCORE
        return {"task": top["id"] if ok else None, "score": top["score"] if top else 0.0}
