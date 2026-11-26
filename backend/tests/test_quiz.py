"""상담사 답지 체험: 문제 목록과 녹음."""


def test_quiz_lists_problems_without_file_paths(client):
    body = client.get("/api/quiz").json()
    assert body["motto"] == "시험용 답지"
    first, second = body["problems"]
    assert first["id"] == "t1" and first["has_audio"] is True and "audio" not in first
    assert second["has_audio"] is False and second["choices"][second["answer"]] == "되묻기"


def test_quiz_audio_is_served_only_when_present(client):
    assert client.get("/api/quiz/t1/audio").status_code == 200
    assert client.get("/api/quiz/t2/audio").status_code == 404
    assert client.get("/api/quiz/none/audio").status_code == 404


def test_quiz_line_goes_through_the_counselor_screen(client):
    r = client.post("/api/transcribe", data={"region": "gyeongsang", "sim": "assist", "text": "정구지 모종 인자 심어도 됩니꺼"})
    assert r.status_code == 200, r.text
    words = [g["word"] for g in r.json()["assist"]["glossary"]]
    assert "정구지" in words
