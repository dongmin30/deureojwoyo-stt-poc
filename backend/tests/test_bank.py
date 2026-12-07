"""은행 상담원 시뮬레이션: 시나리오 목록, 음성, 업무 안내 찾기."""
from pathlib import Path

from app.bank import Bank

FIXTURES = Path(__file__).parent / "fixtures"


def test_route_finds_the_task_or_gives_up_below_the_related_score():
    bank = Bank(FIXTURES)
    assert bank.route("카드를 잃어버렸는데 얼른 막아 주세요")["task"] == "card_lost"
    assert bank.route("아들한테 돈 조금 보내려고 하는데")["task"] == "transfer"
    weak = bank.route("이거 웃지 않은겨")
    assert weak["task"] is None and weak["score"] < 4.0
    assert bank.route("")["task"] is None


def test_missing_bank_file_means_no_tasks(tmp_path):
    bank = Bank(tmp_path)
    assert bank.tasks == [] and bank.route("카드")["task"] is None


def test_bank_lists_scenarios_without_file_paths(client):
    body = client.get("/api/bank").json()
    assert {"card_lost", "transfer"} <= {t["id"] for t in body["tasks"]}
    assert set(body["tasks"][0]) == {"id", "title", "snippet", "steps"}
    first, second = body["scenarios"]
    assert first["has_audio"] is True and second["has_audio"] is False
    assert "audio" not in first and "voice" not in first
    assert client.get("/api/bank/s1/audio").status_code == 200
    assert client.get("/api/bank/s2/audio").status_code == 404


def test_bank_run_then_route_both_sides(client):
    r = client.post("/api/transcribe", data={"region": "none", "sim": "assist", "text": "카드를 잃어버렸는데 막아 주세요"})
    assert r.status_code == 200, r.text
    c = client.post("/api/bank/route", json={"run_id": r.json()["run_id"]})
    assert c.status_code == 200
    assert c.json()["a"]["task"] == "card_lost" and c.json()["b"]["task"] == "card_lost"
    assert client.post("/api/bank/route", json={"run_id": "nope"}).status_code == 404
