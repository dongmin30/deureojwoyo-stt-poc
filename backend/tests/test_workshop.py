"""워크숍 실습 API: 녹음 올리기 · 손질 비교 · 설문 · 오래된 녹음 지우기."""
import io
import os
import time

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.stt import MockSTT
from tests.conftest import SR, silence, voice_like

ALL_ON = {"vad": True, "loudnorm": True, "tempo": True, "clarity": True, "denoise": True}
ALL_ANSWERS = {f"q{i}": 4 for i in range(1, 9)}


class CountingSTT(MockSTT):
    """받아 적은 파일 이름을 기록하는 가짜 STT (손질 전 받아쓰기가 한 번만 계산되는지 확인). MockSTT 라 예열은 건너뜀."""

    def __init__(self):
        self.calls: list[str] = []
        self.prompts: list[str | None] = []

    def transcribe(self, wav_path, prompt=None):
        self.calls.append(os.path.basename(str(wav_path)))
        self.prompts.append(prompt)
        return MockSTT.HEARD_PLAIN


@pytest.fixture
def counting(settings):
    stt = CountingSTT()
    with TestClient(create_app(settings, stt=stt)) as c:
        yield c, stt


def wav_bytes(seconds_voice: float = 1.0, pause: float = 1.2) -> bytes:
    mono = np.concatenate([voice_like(seconds_voice), silence(pause), voice_like(seconds_voice)])
    buf = io.BytesIO()
    sf.write(buf, mono, SR, format="WAV", subtype="PCM_16")
    return buf.getvalue()


def take(client, data: bytes | None = None, **form):
    r = client.post("/api/workshop/take", files={"audio": ("rec.wav", data or wav_bytes(), "audio/wav")}, data=form)
    return r


def workshop_dir(settings):
    return settings.storage_dir / "workshop"


def test_config_lists_sentences_and_survey(client):
    cfg = client.get("/api/workshop/config").json()
    assert [s["id"] for s in cfg["sentences"]] == ["s1", "s2", "s3"]
    assert all(25 <= len(s["text"]) <= 45 for s in cfg["sentences"])
    assert [g["name"] for g in cfg["survey"]["groups"]] == ["발표", "실습", "전체"]
    assert [q["id"] for g in cfg["survey"]["groups"] for q in g["questions"]] == list(ALL_ANSWERS)
    assert [s["value"] for s in cfg["survey"]["scale"]] == [1, 2, 3, 4, 5]


def test_take_and_try_happy_path(counting, settings):
    client, stt = counting
    r = take(client, sentence_id="s1")
    assert r.status_code == 200, r.text
    t = r.json()
    assert set(t) == {"take_id", "duration_s"} and 3.0 < t["duration_s"] < 3.4
    assert (workshop_dir(settings) / f"{t['take_id']}_raw.wav").is_file()

    r = client.post("/api/workshop/try", json={"take_id": t["take_id"], "condition": "noise", "vad": True})
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) == {"condition", "options", "before", "after", "same_input", "ms"}
    assert body["condition"] == "noise" and body["same_input"] is False
    assert body["options"] == {"vad": True, "loudnorm": False, "tempo": False, "clarity": False, "denoise": False}
    assert set(body["before"]) == {"text", "audio_url", "errors_per_100"}
    assert set(body["after"]) == {"text", "audio_url", "duration_s", "errors_per_100"}
    assert body["before"]["text"] == MockSTT.HEARD_PLAIN
    # 녹음할 때 고른 문장이 정답이 되어 100글자 중 틀린 글자 수가 나온다
    assert isinstance(body["before"]["errors_per_100"], float) and body["before"]["errors_per_100"] > 0
    for side in ("before", "after"):
        a = client.get(body[side]["audio_url"])
        assert a.status_code == 200 and a.headers["content-type"] == "audio/wav"
    assert body["before"]["audio_url"] != body["after"]["audio_url"]
    assert stt.prompts == [None, None]  # 힌트 없이 받아쓰기

    # 같은 소리 상태로 다른 손질을 하면 손질 전 받아쓰기는 다시 하지 않는다 (고정)
    r = client.post("/api/workshop/try", data={"take_id": t["take_id"], "condition": "noise", "loudnorm": "true"})
    assert r.status_code == 200, r.text
    assert r.json()["options"]["loudnorm"] is True and r.json()["options"]["vad"] is False
    before_calls = [c for c in stt.calls if c == f"{t['take_id']}_noise.wav"]
    assert len(before_calls) == 1 and len(stt.calls) == 3

    # 원래 소리에서 긴 멈춤 줄이기를 켜면 손질 후 소리가 짧아진다
    body = client.post("/api/workshop/try", json={"take_id": t["take_id"], "condition": "clean", "vad": 1}).json()
    assert body["after"]["duration_s"] < t["duration_s"] - 0.5


def test_try_without_sentence_has_no_error_count(client):
    t = take(client).json()
    body = client.post("/api/workshop/try", json={"take_id": t["take_id"], "condition": "phone", "tempo": True}).json()
    assert body["before"]["errors_per_100"] is None and body["after"]["errors_per_100"] is None
    # 녹음 때 문장이 없어도 비교할 때 문장을 주면 센다
    body = client.post("/api/workshop/try", json={"take_id": t["take_id"], "condition": "quiet", "clarity": True,
                                                  "sentence_id": "s2"}).json()
    assert body["before"]["errors_per_100"] is not None


def test_try_with_no_option_returns_same_input(counting):
    client, stt = counting
    t = take(client, sentence_id="s3").json()
    body = client.post("/api/workshop/try", json={"take_id": t["take_id"], "condition": "clean"}).json()
    assert body["same_input"] is True
    assert body["after"]["text"] == body["before"]["text"]
    assert body["after"]["audio_url"] == body["before"]["audio_url"] == f"/api/workshop/audio/{t['take_id']}_raw.wav"
    assert body["after"]["errors_per_100"] == body["before"]["errors_per_100"]
    assert len(stt.calls) == 1


def test_all_options_run(client):
    t = take(client).json()
    r = client.post("/api/workshop/try", json={"take_id": t["take_id"], "condition": "noise", **ALL_ON})
    assert r.status_code == 200, r.text
    assert all(r.json()["options"].values())


def test_too_long_audio_rejected(client, settings):
    long = np.concatenate([voice_like(1.0), silence(20.0)])
    buf = io.BytesIO()
    sf.write(buf, long, SR, format="WAV", subtype="PCM_16")
    r = take(client, buf.getvalue())
    assert r.status_code == 400 and "너무 길어요" in r.json()["detail"]
    assert list(workshop_dir(settings).iterdir()) == []


def test_too_big_upload_rejected(client, settings):
    r = take(client, b"\0" * (8 * 1024 * 1024 + 1))
    assert r.status_code == 400 and "8MB" in r.json()["detail"]
    assert list(workshop_dir(settings).iterdir()) == []
    assert list((settings.storage_dir / "tmp").iterdir()) == []


def test_unreadable_upload_rejected(client):
    r = take(client, b"not audio at all")
    assert r.status_code == 400


def test_try_rejects_bad_input(client):
    assert client.post("/api/workshop/try", json={"take_id": "0123456789abcdef", "condition": "clean"}).status_code == 404
    assert client.post("/api/workshop/try", json={"take_id": "../../poc", "condition": "clean"}).status_code == 404
    t = take(client).json()
    assert client.post("/api/workshop/try", json={"take_id": t["take_id"], "condition": "loud"}).status_code == 400
    assert client.post("/api/workshop/try", content=b"[1]", headers={"content-type": "application/json"}).status_code == 400


def test_workshop_audio_only_from_workshop_dir(client, settings):
    (settings.storage_dir / "audio" / "x.wav").write_bytes(wav_bytes())
    assert client.get("/api/workshop/audio/..%2Faudio%2Fx.wav").status_code == 404
    assert client.get("/api/workshop/audio/nope.wav").status_code == 404


def test_old_takes_are_deleted_on_next_take(client, settings):
    old = take(client, sentence_id="s1").json()["take_id"]
    assert client.post("/api/workshop/try", json={"take_id": old, "condition": "noise", "vad": True}).status_code == 200
    d = workshop_dir(settings)
    old_files = [p for p in d.iterdir() if p.name.startswith(old)]
    assert len(old_files) == 3  # 원본 · 잡음 섞은 소리 · 손질 후
    past = time.time() - 31 * 60
    for p in old_files:
        os.utime(p, (past, past))
    app_state = client.app.state.poc
    assert any(k.startswith(old) for k in app_state.workshop._texts)

    new = take(client).json()["take_id"]
    names = sorted(p.name for p in d.iterdir())
    assert names == [f"{new}_raw.wav"]
    assert not any(k.startswith(old) for k in app_state.workshop._texts)
    assert old not in app_state.workshop._take_sentence
    assert client.post("/api/workshop/try", json={"take_id": old, "condition": "clean"}).status_code == 404


def test_survey_validation_and_storage(client, settings):
    post = lambda body: client.post("/api/workshop/survey", json=body)  # noqa: E731
    missing = dict(ALL_ANSWERS)
    del missing["q8"]
    r = post({"answers": missing})
    assert r.status_code == 400 and "1개" in r.json()["detail"]
    assert post({"answers": {**ALL_ANSWERS, "q3": 6}}).status_code == 400
    assert post({"answers": {**ALL_ANSWERS, "q3": 0}}).status_code == 400
    assert post({"answers": {**ALL_ANSWERS, "q3": True}}).status_code == 400
    assert post({"answers": {**ALL_ANSWERS, "q3": "4"}}).status_code == 400
    assert post({"answers": {**ALL_ANSWERS, "q9": 3}}).status_code == 400
    assert post({"answers": ALL_ANSWERS, "comment": "가" * 1001}).status_code == 400

    assert post({"answers": ALL_ANSWERS, "comment": "  재밌었어요  "}).json() == {"ok": True}
    assert post({"answers": {**ALL_ANSWERS, "q1": 2}}).json() == {"ok": True}
    rows = client.app.state.poc.db.all_surveys()
    assert len(rows) == 2 and rows[0]["comment"] == "재밌었어요" and rows[1]["comment"] is None
    assert set(rows[0]) == {"id", "created_at", "answers", "comment"}  # 이름·코드·IP 는 저장하지 않음


def test_survey_results_local_only(settings):
    with TestClient(create_app(settings), client=("127.0.0.1", 50000)) as local:
        local.post("/api/workshop/survey", json={"answers": ALL_ANSWERS, "comment": "좋아요"})
        local.post("/api/workshop/survey", json={"answers": {**ALL_ANSWERS, "q1": 2}})
        r = local.get("/api/workshop/survey/results")
        assert r.status_code == 200, r.text
        res = r.json()
        assert res["count"] == 2 and res["comments"] == ["좋아요"]
        q1 = res["questions"][0]
        assert q1 == {"id": "q1", "group": "발표", "text": "왜 소리를 AI에 넣기 전에 손보는지 이해가 됐나요?",
                      "average": 3.0, "distribution": [0, 1, 0, 1, 0]}
        # 터널을 거친 요청(127.0.0.1 로 들어와도 전달 헤더가 붙음)은 막는다
        assert local.get("/api/workshop/survey/results", headers={"x-forwarded-for": "1.2.3.4"}).status_code == 403
        assert local.get("/api/workshop/survey/results", headers={"cf-connecting-ip": "1.2.3.4"}).status_code == 403
    with TestClient(create_app(settings), client=("192.168.0.7", 50000)) as lan:
        assert lan.get("/api/workshop/survey/results").status_code == 403


def test_workshop_behind_access_code(settings):
    locked = Settings(**{**settings.__dict__, "access_code": "424242"})
    with TestClient(create_app(locked)) as c:
        assert c.get("/api/workshop/config").status_code == 401
        assert take(c).status_code == 401
        assert c.post("/api/login", json={"code": "424242"}).status_code == 200
        assert c.get("/api/workshop/config").status_code == 200
