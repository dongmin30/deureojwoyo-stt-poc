"""상담원 화면(sim=assist): 사투리 풀이, 핵심 낱말 채점, 사례 목록, 문장 입력."""
import json

from app.assist import glossary, keyword_score, load_cases


ENTRIES = {"뭇나": "먹었니", "밥 뭇나": "밥 먹었니", "와": "왜", "메누리": "며느리"}


def test_glossary_prefers_longer_word_and_keeps_order():
    g = glossary("메누리야 밥 뭇나", ENTRIES)
    assert g == [{"word": "메누리", "meaning": "며느리"}, {"word": "밥 뭇나", "meaning": "밥 먹었니"}]


def test_glossary_single_syllable_only_as_whole_word():
    assert glossary("사과와 배", ENTRIES) == []
    assert glossary("와 그라노", ENTRIES) == [{"word": "와", "meaning": "왜"}]


def test_keyword_score_ignores_spaces_and_accepts_alternatives():
    s = keyword_score("배 추 한 포기 키우는 것도", ["배추", "어머니|엄마"])
    assert s == {"hit": 1, "total": 2, "missing": ["어머니|엄마"]}
    assert keyword_score("엄마가 배추를", ["배추", "어머니|엄마"])["hit"] == 2
    assert keyword_score("아무 말", []) is None


def test_load_cases_merges_local_file(tmp_path):
    data, local = tmp_path / "data", tmp_path / "audio"
    data.mkdir()
    local.mkdir()
    (data / "cases.json").write_text(json.dumps([{"id": "c1", "title": "영상", "caller_line": ""}]), encoding="utf-8")
    (local / "cases_local.json").write_text(
        json.dumps([{"id": "c1", "caller_line": "정구지 뭇나", "title": ""}, {"id": "mine", "title": "우리 녹음"}]),
        encoding="utf-8")
    cases = {c["id"]: c for c in load_cases(data, local)}
    assert cases["c1"]["title"] == "영상"  # 빈 칸은 덮어쓰지 않음
    assert cases["c1"]["caller_line"] == "정구지 뭇나"
    assert cases["c1"]["origin"] == "repo+local"
    assert cases["mine"]["origin"] == "local" and cases["mine"]["region"] == "none"


def test_cases_api_hides_file_paths(client):
    cases = {c["id"]: c for c in client.get("/api/cases").json()}
    assert set(cases) == {"t_line", "t_audio", "t_empty"}
    assert "audio" not in cases["t_audio"]
    assert cases["t_audio"]["has_audio"] and not cases["t_audio"]["has_line"]
    assert cases["t_line"]["has_line"] and not cases["t_line"]["has_audio"]
    assert client.get("/api/cases/t_audio/audio").status_code == 200
    assert client.get("/api/cases/t_line/audio").status_code == 404


def test_assist_case_line_runs_text_mode_and_scores(client):
    r = client.post("/api/transcribe", data={"sim": "assist", "case_id": "t_line", "region": "gyeongsang"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["input_mode"] == "text" and body["audio"] is None
    assert body["a"]["text"] == "정구지 뭇나"           # A: 들은 그대로 (사투리)
    assert body["b"]["standard_text"] == "부추 먹었니"  # B: 사전으로 표준어
    assert {"word": "정구지", "meaning": "부추"} in body["assist"]["glossary"]
    assert body["score"]["a"]["hit"] == 0 and body["score"]["b"] == {"hit": 2, "total": 2, "missing": []}
    s = client.get("/api/summary").json()
    assert s["by_sim"]["assist"] == 1


def test_assist_case_audio_used_when_present(client):
    r = client.post("/api/transcribe", data={"sim": "assist", "case_id": "t_audio", "region": "none"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["input_mode"] == "audio" and body["audio"]["raw_url"].startswith("/api/audio/")
    assert body["score"]["a"]["total"] == 1


def test_free_text_and_errors(client):
    r = client.post("/api/transcribe", data={"sim": "assist", "text": "메누리 와", "region": "none"})
    assert r.status_code == 200 and r.json()["score"] is None
    assert client.post("/api/transcribe", data={"sim": "assist", "case_id": "t_empty"}).status_code == 400
    assert client.post("/api/transcribe", data={"sim": "assist", "case_id": "nope", "text": "x"}).status_code == 400
    assert client.post("/api/transcribe", data={"sim": "assist", "text": "가" * 501}).status_code == 400
    assert client.post("/api/transcribe", data={"sim": "nope", "text": "x"}).status_code == 400


def test_export_csv_has_assist_columns(client):
    client.post("/api/transcribe", data={"sim": "assist", "case_id": "t_line", "region": "gyeongsang"})
    header = client.get("/api/export.csv").content.decode("utf-8-sig").splitlines()[0]
    for col in ("input_mode", "case_id", "assist_gist", "score_a", "score_b"):
        assert col in header


def test_local_file_without_region_keeps_repo_region(tmp_path):
    data, local = tmp_path / "data", tmp_path / "audio"
    data.mkdir()
    local.mkdir()
    (data / "cases.json").write_text(json.dumps([{"id": "c1", "region": "gyeongsang"}]), encoding="utf-8")
    (local / "cases_local.json").write_text(json.dumps([{"id": "c1", "caller_line": "뭇나", "keywords": "부추"}]),
                                            encoding="utf-8")
    c = load_cases(data, local)[0]
    assert c["region"] == "gyeongsang" and c["keywords"] == []  # 문자열 keywords 는 글자로 쪼개지 않고 무시


def test_broken_local_file_is_skipped(tmp_path):
    data, local = tmp_path / "data", tmp_path / "audio"
    data.mkdir()
    local.mkdir()
    (data / "cases.json").write_text(json.dumps([{"id": "c1"}]), encoding="utf-8")
    (local / "cases_local.json").write_text("[{ 고장", encoding="utf-8")
    assert [c["id"] for c in load_cases(data, local)] == ["c1"]


def test_case_audio_outside_folder_is_refused(tmp_path):
    from app.assist import case_audio_path

    outside = tmp_path / "x" / "y"
    outside.mkdir(parents=True)
    (tmp_path / "secret.wav").write_bytes(b"x")
    assert case_audio_path({"audio": "../../secret.wav"}, outside) is None


def test_export_csv_neutralizes_formulas(client):
    client.post("/api/transcribe", data={"sim": "assist", "text": '=HYPERLINK("http://x","a")', "region": "none"})
    body = client.get("/api/export.csv").content.decode("utf-8-sig")
    assert "'=HYPERLINK" in body and ',=HYPERLINK' not in body
