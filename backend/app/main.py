"""FastAPI 앱: 실행 명령 `cd backend && uvicorn app.main:app --reload --port 8765`"""
from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import subprocess
import tempfile
import threading
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, BeforeValidator
from starlette.concurrency import run_in_threadpool

from . import audio, calls
from .bank import Bank
from .assist import case_audio_path, glossary, keyword_score, load_cases, public_case
from .config import ConfigError, Settings
from .db import COLUMN_NAMES, Database
from .dialect import DialectDict
from .intent import counsel_hint, parse_history
from .llm import LLMError, LLMProvider, make_llm
from .pipeline import PipelineInput, run_pipeline
from .search import SearchEngine, hit_at_k
from .stt import LocalWhisperSTT, STTError, STTProvider, make_stt
from .workshop import MAX_UPLOAD_BYTES, OPTION_KEYS, WorkshopError, WorkshopStore, is_local_request

log = logging.getLogger("poc")

SAMPLE_EXTS = {".wav", ".mp3", ".m4a", ".webm", ".ogg", ".flac"}
SEARCH_CONTEXT = "사용자가 검색엔진에 찾고 싶은 것을 말로 검색하는 상황 (고령자 복지, 병원·약국, 버스·요금·공과금, 농사·날씨 정보)"
EMPTY_UTTERANCE = "(음성이 인식되지 않았습니다)"
SIMS = ("counsel", "search", "assist")
MAX_CALL_SECONDS = 180  # 올리는 통화 녹음 길이 한도
MAX_CALL_BYTES = 40 * 1024 * 1024
MAX_LIVE_BYTES = 4 * 1024 * 1024   # 실제 통화의 한 마디 (30초쯤)
ASSIST_CONTEXT = "사람 상담원이 어르신의 전화를 받는 상황 (생활 민원·택배·병원·복지·안부 등 무엇이든)"
MAX_TEXT_CHARS = 500  # 문장 입력 길이 제한
# 발음 보정 모드에서 STT 힌트에 넣는 자주 묻는 상황 낱말 (말을 듣기 전이라 관련 낱말을 고를 수 없으므로 고정)
CLARITY_HINT_WORDS = ["보건소", "주민센터", "기초연금", "예방접종", "병원 예약", "혈압약", "경로당", "노인일자리",
                      "약국", "택배", "전기요금", "버스"]


# 프론트가 run_id 를 숫자로 보내도 받는다
RunId = Annotated[str, BeforeValidator(lambda v: str(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else v)]


class CounselRequest(BaseModel):
    run_id: RunId
    path: Literal["a", "b"]
    scenario_id: str
    history: list[dict] = []


class BankRouteRequest(BaseModel):
    run_id: RunId


class SearchRequest(BaseModel):
    run_id: RunId
    path: Literal["a", "b"]
    target_doc_id: str | None = None


class LoginRequest(BaseModel):
    code: str


# 외부 공유 시 접속 코드를 통과한 브라우저에 주는 쿠키 (값은 코드 자체가 아니라 코드의 HMAC)
ACCESS_COOKIE = "poc_access"
# 코드 없이 열려 있어야 하는 API: 화면이 모드·잠금 여부를 알아야 하고, 로그인 자체도 해야 하므로
PUBLIC_API_PATHS = {"/api/status", "/api/login"}


def access_token(code: str) -> str:
    return hmac.new(code.encode("utf-8"), b"poc-access-v1", hashlib.sha256).hexdigest()


class FeedbackRequest(BaseModel):
    run_id: RunId
    target: Literal["a_text", "b_text", "a_result", "b_result"]
    ok: bool


class SurveyRequest(BaseModel):
    answers: dict[str, Any]  # 1~5 정수인지는 WorkshopStore.validate_survey 가 쉬운 말로 알려 주며 검사
    comment: str | None = None


class AppState:
    def __init__(self, settings: Settings, stt: STTProvider | None = None, llm: LLMProvider | None = None):
        settings.validate()
        self.settings = settings
        settings.audio_dir.mkdir(parents=True, exist_ok=True)
        (settings.storage_dir / "tmp").mkdir(parents=True, exist_ok=True)
        self.db = Database(settings.db_path)
        self.dialect = DialectDict.load(settings.data_dir / "dialect_dict.json")
        self.scenarios = _load_json(settings.data_dir / "scenarios.json")
        self.docs = _load_json(settings.data_dir / "search_docs.json")
        self.search = SearchEngine(self.docs)
        # 상담원 화면용 사례 목록 (data/cases.json + 녹음 폴더의 cases_local.json)
        self.cases = load_cases(settings.data_dir, settings.cases_audio_dir)
        # 상담사 답지 체험 (/quiz): 문제는 data/quiz.json, 녹음은 사례 녹음 폴더에서 찾는다 (없으면 글로 진행)
        quiz_path = settings.data_dir / "quiz.json"
        self.quiz = _load_json(quiz_path) if quiz_path.is_file() else {"motto": "", "problems": []}
        # 은행 상담원 시뮬레이션 (/bank): 시나리오는 data/bank.json, AI 음성은 사례 녹음 폴더 옆(../음성/은행)
        self.bank = Bank(settings.data_dir)
        self.stt = stt or make_stt(settings)
        # 통화 녹음 올리기는 두 사람 말이 섞여 더 어려우므로 큰 받아쓰기 모델을 따로 쓴다 (PC 안 받아쓰기일 때만, 처음 쓸 때 불러온다)
        call_model = os.getenv("CALL_WHISPER_MODEL", "large-v3").strip()
        self.call_stt = self.stt
        if stt is None and settings.stt_provider == "local" and call_model and call_model != settings.local_whisper_model:
            self.call_stt = LocalWhisperSTT(call_model, os.getenv("LOCAL_WHISPER_DEVICE", "cpu").strip() or "cpu")
        self.llm = llm or make_llm(settings)
        # 워크숍 실습 (소리 손질만 비교). 참가자 녹음은 storage/workshop 에 30분만 둔다
        self.workshop = WorkshopStore(settings.storage_dir / "workshop", self.stt,
                                      _load_json(settings.data_dir / "workshop.json"))

    def scenario(self, scenario_id: str | None) -> dict | None:
        return next((s for s in self.scenarios if s["id"] == scenario_id), None)

    def case(self, case_id: str | None) -> dict | None:
        return next((c for c in self.cases if c["id"] == case_id), None)

    def list_samples(self) -> list[str]:
        d = self.settings.samples_dir
        if not d.is_dir():
            return []
        return sorted(p.name for p in d.iterdir() if p.is_file() and p.suffix.lower() in SAMPLE_EXTS)


def _load_json(path: Path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _as_bool(value: str | None, default: bool) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in ("true", "1", "yes", "on", "y")


def _as_flag(value) -> bool:
    """JSON 의 true/1 과 폼의 'true'/'1'/'on' 을 모두 받는다. 없으면 꺼짐."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return _as_bool(value if isinstance(value, str) else None, False)


def _safe_code(code: str | None) -> str:
    cleaned = re.sub(r"[^0-9A-Za-z가-힣_-]", "", code or "")[:20]
    return cleaned or "anon"


def _rate(values: list) -> float | None:
    vals = [v for v in values if v is not None]
    return round(sum(vals) / len(vals), 4) if vals else None


def csv_safe(v) -> str:
    """엑셀이 수식으로 읽지 않도록 (=, +, -, @, 탭, CR 로 시작하는 칸). 문장 입력·AI 요점은 사용자가 조작할 수 있다."""
    v = "" if v is None else str(v)
    return "'" + v if v[:1] in ("=", "+", "-", "@", chr(9), chr(13)) else v


def _ratio(score: dict | None) -> float | None:
    return None if not score else round(score["hit"] / score["total"], 4)


def _n(values: list) -> int:
    return sum(1 for v in values if v is not None)


def summarize(rows: list[dict]) -> dict:
    def side(p: str) -> dict:
        text_fb = [r[f"fb_{p}_text"] for r in rows]
        result_fb = [r[f"fb_{p}_result"] for r in rows]
        cers = [r[f"{p}_cer"] for r in rows]
        hits = [r[f"hit_{p}"] for r in rows]
        out = {
            "text_ok_rate": _rate(text_fb), "text_fb_n": _n(text_fb),
            "result_ok_rate": _rate(result_fb), "result_fb_n": _n(result_fb),
            "avg_cer": _rate(cers), "cer_n": _n(cers),
            "hit3_rate": _rate(hits), "hit3_n": _n(hits),
        }
        if p == "b":
            std = [r["b_cer_standard"] for r in rows]
            out["avg_cer_standard"] = _rate(std)
        return out

    by_sim = {sim: 0 for sim in SIMS}
    for r in rows:
        if r["sim"] in by_sim:
            by_sim[r["sim"]] += 1
    return {"total_runs": len(rows), "by_sim": by_sim, "a": side("a"), "b": side("b")}


def warm_up(state: "AppState") -> None:
    """Whisper 모델과 LLM 을 한 번씩 불러 GPU/메모리에 올려 둔다. 실패해도 서비스에는 영향 없음."""
    import numpy as np

    from .llm import MockLLM
    from .stt import MockSTT

    t = time.perf_counter()
    try:
        if not isinstance(state.stt, MockSTT):
            with tempfile.TemporaryDirectory() as tmp:
                wav = Path(tmp) / "silence.wav"
                audio.write_wav(wav, np.zeros(audio.SAMPLE_RATE, dtype=np.float32))
                state.stt.transcribe(wav)
        if not isinstance(state.llm, MockLLM):
            state.llm.complete("짧게 답하라.", [{"role": "user", "content": "안녕"}], max_tokens=1, temperature=0)
        log.info("모델 예열 완료 (%.1fs)", time.perf_counter() - t)
    except Exception as e:  # noqa: BLE001
        log.warning("모델 예열 실패 (첫 요청이 느릴 수 있음): %s", e)


def create_app(settings: Settings | None = None, stt: STTProvider | None = None, llm: LLMProvider | None = None) -> FastAPI:
    settings = settings or Settings.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        try:
            app.state.poc = AppState(settings, stt, llm)
        except ConfigError as e:
            log.error("\n%s\n%s\n%s", "=" * 60, e, "=" * 60)
            raise
        log.info("STT=%s LLM=%s(%s) ffmpeg=%s", settings.stt_provider, settings.llm_provider,
                 settings.llm_model, audio.ffmpeg_exe())
        log.info("접속 코드: %s", settings.access_code or "없음 (잠금 꺼짐)")
        # 첫 사용자가 모델 로딩(Whisper 수 초, Ollama 10초 이상)을 기다리지 않도록 미리 데워 둔다 (서버 시작은 막지 않음)
        threading.Thread(target=warm_up, args=(app.state.poc,), daemon=True).start()
        yield

    app = FastAPI(title="고령자·사투리 STT 개선 POC", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def st(request: Request) -> AppState:
        return request.app.state.poc

    def is_authed(request: Request) -> bool:
        if not settings.access_code:
            return True
        cookie = request.cookies.get(ACCESS_COOKIE, "")
        return secrets.compare_digest(cookie, access_token(settings.access_code))

    @app.middleware("http")
    async def require_access_code(request: Request, call_next):
        path = request.url.path
        if path.startswith("/api/") and path not in PUBLIC_API_PATHS and not is_authed(request):
            return JSONResponse({"detail": "접속 코드가 필요합니다. 화면을 새로고침한 뒤 코드를 입력해 주세요."}, status_code=401)
        return await call_next(request)

    def get_run_or_404(state: AppState, run_id: str) -> dict:
        run = state.db.get_run(run_id)
        if not run:
            raise HTTPException(404, f"실행 기록을 찾을 수 없습니다: {run_id}")
        return run

    # ------------------------------------------------------------ 조회

    @app.get("/api/status")
    def status(request: Request):
        s = st(request).settings
        stt_model = {"openai": s.openai_stt_model, "local": s.local_whisper_model}.get(s.stt_provider, "mock")
        return {
            "stt_provider": s.stt_provider,
            "llm_provider": s.llm_provider,
            # 배너는 '음성을 실제로 듣지 않는' 경우에만 띄운다. LLM 만 mock 이면 사전 기반 보정으로 동작.
            "mock": s.stt_provider == "mock",
            "stt_model": stt_model,
            "llm_model": s.llm_model,
            "auth_required": bool(s.access_code),
            "authed": is_authed(request),
        }

    @app.post("/api/login")
    def login(req: LoginRequest, request: Request):
        if not settings.access_code:
            return {"ok": True}
        if not secrets.compare_digest(req.code.strip(), settings.access_code):
            time.sleep(0.5)  # 무차별 대입을 느리게
            raise HTTPException(401, "접속 코드가 맞지 않습니다.")
        resp = JSONResponse({"ok": True})
        https = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
        resp.set_cookie(ACCESS_COOKIE, access_token(settings.access_code), max_age=60 * 60 * 24 * 30,
                        httponly=True, samesite="lax", secure=https)
        return resp

    @app.get("/api/regions")
    def regions(request: Request):
        return st(request).dialect.regions()

    @app.get("/api/scenarios")
    def scenarios(request: Request):
        return st(request).scenarios

    @app.get("/api/search_docs")
    def search_docs(request: Request):
        return [{"id": d["id"], "category": d.get("category", ""), "title": d["title"]} for d in st(request).docs]

    @app.get("/api/samples")
    def samples(request: Request):
        return st(request).list_samples()

    @app.get("/api/cases")
    def cases(request: Request):
        state = st(request)
        return [public_case(c, state.settings.cases_audio_dir) for c in state.cases]

    @app.get("/api/cases/{case_id}/audio")
    def case_audio(case_id: str, request: Request):
        state = st(request)
        case = state.case(case_id)
        path = case_audio_path(case, state.settings.cases_audio_dir) if case else None
        if not path:
            raise HTTPException(404, "이 사례에는 녹음 파일이 없습니다")
        return FileResponse(path)

    @app.get("/api/quiz")
    def quiz(request: Request):
        state = st(request)
        audio_dir = state.settings.cases_audio_dir
        return {
            "motto": state.quiz.get("motto", ""),
            "problems": [{**{k: v for k, v in p.items() if k != "audio"}, "has_audio": bool(case_audio_path(p, audio_dir))}
                         for p in state.quiz.get("problems", [])],
        }

    @app.get("/api/quiz/{problem_id}/audio")
    def quiz_audio(problem_id: str, request: Request):
        state = st(request)
        problem = next((p for p in state.quiz.get("problems", []) if p["id"] == problem_id), None)
        path = case_audio_path(problem, state.settings.cases_audio_dir) if problem else None
        if not path:
            raise HTTPException(404, "이 문제에는 녹음 파일이 없습니다")
        return FileResponse(path)

    @app.get("/api/bank")
    def bank(request: Request):
        state = st(request)
        audio_dir = state.settings.cases_audio_dir
        return {
            "tasks": [{"id": t["id"], "title": t["title"], "snippet": t["snippet"], "steps": t.get("steps", [])}
                      for t in state.bank.tasks],
            "scenarios": [{**{k: v for k, v in s.items() if k not in ("audio", "voice", "reply")},
                           "has_audio": bool(case_audio_path(s, audio_dir)),
                           # 확인 질문에 고객이 답하는 둘째 말 (음성 파일이 있을 때만 화면에서 쓴다)
                           "reply_line": (s.get("reply") or {}).get("line", ""),
                           "has_reply_audio": bool(case_audio_path(s.get("reply") or {}, audio_dir))}
                          for s in state.bank.scenarios],
        }

    @app.get("/api/bank/{scenario_id}/audio")
    def bank_audio(scenario_id: str, request: Request, turn: int = 1):
        state = st(request)
        scenario = state.bank.scenario(scenario_id)
        if scenario and turn == 2:
            scenario = scenario.get("reply") or {}
        path = case_audio_path(scenario, state.settings.cases_audio_dir) if scenario else None
        if not path:
            raise HTTPException(404, "이 시나리오에는 음성 파일이 없습니다")
        return FileResponse(path)

    @app.post("/api/bank/route")
    def bank_route(req: BankRouteRequest, request: Request):
        """같은 업무 안내 검색에 두 화면에 뜬 글을 각각 넣는다.

        보정 없이: 그대로 받아 적은 글. 들어줘요: 표준어 문장 + 요점 (상담원 화면에 뜨는 글 그대로).
        """
        state = st(request)
        run = get_run_or_404(state, req.run_id)
        b_view = f"{run['b_standard_text'] or ''} {run.get('assist_gist') or ''}".strip()
        return {"a": state.bank.route(run["a_text"] or ""), "b": state.bank.route(b_view)}

    def recordings_dir(state: AppState) -> Path | None:
        # 시연용 통화 녹음 폴더 (저장소 밖 ../음성/통화사례). 여기 둔 파일은 상담사 화면의 전화 목록에 뜬다
        base = state.settings.cases_audio_dir
        return base.parent / "통화사례" if base else None

    @app.get("/api/desk/recordings")
    def desk_recordings(request: Request):
        folder = recordings_dir(st(request))
        if not folder or not folder.is_dir():
            return []
        return sorted(f.name for f in folder.iterdir() if f.is_file() and f.suffix.lower() in SAMPLE_EXTS)

    @app.get("/api/desk/recordings/{name}")
    def desk_recording(name: str, request: Request):
        folder = recordings_dir(st(request))
        path = (folder / name).resolve() if folder else None
        if not path or path.parent != folder.resolve() or not path.is_file() or path.suffix.lower() not in SAMPLE_EXTS:
            raise HTTPException(404, "녹음 파일을 찾을 수 없습니다")
        return FileResponse(path)

    @app.post("/api/desk/call")
    def desk_call(
        request: Request,
        audio_file: UploadFile = File(..., alias="audio"),
        region: str = Form("gyeongsang"),
        words: str = Form(""),
        agent: str = Form(""),
        fresh: str = Form(""),
    ):
        """통화 녹음 한 개를 화자별 말풍선으로 나눈다 (상담사 화면의 녹음 올리기).

        words 는 상담 분야 낱말(쉼표로 구분). 사투리 사전과 함께 받아쓰기에 미리 알려 준다.
        agent 는 상담사 쪽 화자 번호(0|1). 비우면 응대하는 말투로 고른다 (화면에서 화자를 맞바꿀 때 쓴다).
        같은 녹음·같은 설정은 처음 분석한 결과를 저장해 두고 다시 쓴다 (받아쓰기가 돌릴 때마다 조금씩 달라져서). fresh=1 이면 새로 분석한다.
        """
        state = st(request)
        if not state.dialect.has_region(region):
            raise HTTPException(400, f"알 수 없는 지역입니다: {region}")
        suffix = Path(audio_file.filename or "").suffix.lower()
        if not re.fullmatch(r"\.[0-9a-z]{1,5}", suffix):
            suffix = ".bin"
        # 낱말 칸을 비웠으면 녹음 폴더에 같이 둔 '파일이름.words.txt' 를 쓴다 (시연 녹음마다 분야 낱말을 적어 둘 수 있게)
        folder = recordings_dir(state)
        note = folder / f"{Path(audio_file.filename or '').stem}.words.txt" if folder else None
        if not words.strip() and note and note.parent == folder and note.is_file():
            words = note.read_text(encoding="utf-8-sig").strip()
        field = [w.strip()[:20] for w in words.split(",") if w.strip()][:12]
        tmp_dir = state.settings.storage_dir / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        src = tmp_dir / f"call_{uuid.uuid4().hex[:12]}{suffix}"
        wav = src.with_suffix(".16k.wav")
        cache_dir = state.settings.storage_dir / "calls_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        try:
            size = 0
            digest = hashlib.sha1()
            with src.open("wb") as f:
                while chunk := audio_file.file.read(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_CALL_BYTES:
                        raise HTTPException(413, "녹음 파일이 너무 큽니다")
                    digest.update(chunk)
                    f.write(chunk)
            digest.update(json.dumps([region, field, agent, calls.VERSION], ensure_ascii=False).encode())
            cached = cache_dir / f"{digest.hexdigest()}.json"
            if cached.is_file() and not _as_bool(fresh, False):
                return json.loads(cached.read_text(encoding="utf-8"))
            audio.convert_to_wav(src, wav)
            duration = audio.duration_s(wav)
            if duration > MAX_CALL_SECONDS:
                raise HTTPException(400, f"녹음은 {MAX_CALL_SECONDS // 60}분까지 올릴 수 있습니다")
            context = "사람 상담원이 고객의 전화를 받는 상황" + (f" (상담 분야 낱말: {', '.join(field)})" if field else "")
            result = calls.analyze(
                wav, state.call_stt, state.llm,
                hint=state.dialect.stt_hint(region, extra=field or None),
                dictionary=state.dialect.dict_text(region), entries=state.dialect.entries(region),
                region_name=state.dialect.region_name(region), context=context,
                model_dir=state.settings.storage_dir / "models", agent=int(agent) if agent in ("0", "1") else None, field=field)
        except audio.AudioError as e:
            raise HTTPException(400, f"오디오를 처리하지 못했습니다: {e}") from e
        except calls.CallError as e:
            raise HTTPException(502, str(e)) from e
        except STTError as e:
            raise HTTPException(502, f"음성인식 실패: {e}") from e
        except LLMError as e:
            raise HTTPException(502, f"문맥 보정 실패: {e}") from e
        finally:
            src.unlink(missing_ok=True)
            wav.unlink(missing_ok=True)
        out = {"duration_s": duration, "words": ", ".join(field), "region": region, "region_name": state.dialect.region_name(region), **result}
        cached.write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
        return out

    @app.post("/api/desk/live")
    def desk_live(
        request: Request,
        audio_file: UploadFile = File(..., alias="audio"),
        call: str = Form(...),
        region: str = Form("gyeongsang"),
        words: str = Form(""),
        agent: str = Form(""),
    ):
        """실제 통화: 마이크로 들어온 소리 조각을 받아 적고 화자별 말풍선으로 나눠 돌려준다 (상담사 화면의 통화 시작).

        agent 는 상담사 쪽 화자 번호(0|1). 비우면 응대하는 말투로 고른다 (화면에서 화자를 맞바꾼 뒤에 보낸다).

        call 은 화면이 통화마다 새로 만든 번호. 같은 번호로 온 말끼리 두 사람의 목소리를 견준다.
        말소리는 저장하지 않는다 (받아 적은 뒤 지운다).
        """
        state = st(request)
        if not state.dialect.has_region(region):
            raise HTTPException(400, f"알 수 없는 지역입니다: {region}")
        if not re.fullmatch(r"[0-9a-zA-Z_-]{6,40}", call):
            raise HTTPException(400, "통화 번호가 올바르지 않습니다")
        field = [w.strip()[:20] for w in words.split(",") if w.strip()][:12]
        tmp_dir = state.settings.storage_dir / "tmp"
        tmp_dir.mkdir(parents=True, exist_ok=True)
        src = tmp_dir / f"live_{uuid.uuid4().hex[:12]}.wav"
        wav = src.with_suffix(".16k.wav")
        try:
            data = audio_file.file.read(MAX_LIVE_BYTES + 1)
            if len(data) > MAX_LIVE_BYTES:
                raise HTTPException(413, "한 마디가 너무 깁니다")
            src.write_bytes(data)
            audio.convert_to_wav(src, wav)
            context = "사람 상담원이 고객의 전화를 받는 상황" + (f" (상담 분야 낱말: {', '.join(field)})" if field else "")
            return calls.analyze(
                wav, state.call_stt, state.llm, memory=calls.live_memory(call), agent=int(agent) if agent in ("0", "1") else None,
                hint=state.dialect.stt_hint(region, extra=field or None),
                dictionary=state.dialect.dict_text(region), entries=state.dialect.entries(region),
                region_name=state.dialect.region_name(region), context=context,
                model_dir=state.settings.storage_dir / "models", field=field)
        except audio.AudioError as e:
            raise HTTPException(400, f"오디오를 처리하지 못했습니다: {e}") from e
        except calls.CallError as e:
            raise HTTPException(502, str(e)) from e
        except STTError as e:
            raise HTTPException(502, f"음성인식 실패: {e}") from e
        except LLMError as e:
            raise HTTPException(502, f"문맥 보정 실패: {e}") from e
        finally:
            src.unlink(missing_ok=True)
            wav.unlink(missing_ok=True)

    @app.get("/api/audio/{filename}")
    def get_audio(filename: str, request: Request):
        audio_dir = st(request).settings.audio_dir
        path = (audio_dir / filename).resolve()
        if path.parent != audio_dir.resolve() or not path.is_file():
            raise HTTPException(404, "오디오 파일을 찾을 수 없습니다")
        return FileResponse(path, media_type="audio/wav")

    # ------------------------------------------------------------ 인식

    @app.post("/api/transcribe")
    def transcribe(
        request: Request,
        audio_file: UploadFile | None = File(None, alias="audio"),
        sample: str | None = Form(None),
        region: str = Form("none"),
        is_elderly: str = Form("true"),
        sim: str = Form("counsel"),
        scenario_id: str | None = Form(None),
        reference: str | None = Form(None),
        participant_code: str | None = Form(None),
        age_group: str | None = Form(None),
        participant_region: str | None = Form(None),
        pre_loudnorm: str | None = Form(None),
        pre_vad: str | None = Form(None),
        pre_tempo: str | None = Form(None),
        pre_denoise: str | None = Form(None),
        pre_clarity: str | None = Form(None),
        unclear_speech: str | None = Form(None),
        split_speakers: str | None = Form(None),
        history: str | None = Form(None),
        text: str | None = Form(None),
        case_id: str | None = Form(None),
    ):
        state = st(request)
        if sim not in SIMS:
            raise HTTPException(400, f"sim 은 {' / '.join(SIMS)} 중 하나여야 합니다")
        case = state.case(case_id) if case_id else None
        if case_id and not case:
            raise HTTPException(400, f"알 수 없는 사례입니다: {case_id}")
        if not state.dialect.has_region(region):
            raise HTTPException(400, f"알 수 없는 지역입니다: {region}")
        scenario = state.scenario(scenario_id)
        if sim == "counsel" and scenario_id and not scenario:
            raise HTTPException(400, f"알 수 없는 시나리오입니다: {scenario_id}")

        has_upload = audio_file is not None and bool(audio_file.filename)
        # 입력 순서: 올린 소리 > 샘플 > 직접 넣은 문장 > 사례 녹음 > 사례 대사(문장)
        case_wav = case_audio_path(case, state.settings.cases_audio_dir) if case else None
        text = (text or "").strip() or None
        if has_upload or sample:
            text = None
        elif not text and not case_wav and case and case["caller_line"].strip():
            text = case["caller_line"].strip()
        if text is not None and len(text) > MAX_TEXT_CHARS:
            raise HTTPException(400, f"문장은 {MAX_TEXT_CHARS}자까지 넣을 수 있습니다")
        if not has_upload and not sample and not text and not case_wav:
            raise HTTPException(400, "audio 파일, sample 이름, 문장(text), 사례(case_id) 중 하나가 필요합니다")
        text_mode = text is not None

        run_id = uuid.uuid4().hex[:12]
        prefix = f"{datetime.now():%Y%m%d}_{_safe_code(participant_code)}_{run_id}"
        raw_wav = None if text_mode else state.settings.audio_dir / f"{prefix}_raw.wav"
        pre_wav = None if text_mode else state.settings.audio_dir / f"{prefix}_pre.wav"

        tmp_path: Path | None = None
        try:
            if has_upload:
                suffix = Path(audio_file.filename).suffix.lower()
                if not re.fullmatch(r"\.[0-9a-z]{1,5}", suffix):
                    suffix = ".bin"
                with tempfile.NamedTemporaryFile(delete=False, suffix=suffix, dir=state.settings.storage_dir / "tmp") as f:
                    while chunk := audio_file.file.read(1024 * 1024):
                        f.write(chunk)
                    tmp_path = Path(f.name)
                source = tmp_path
            elif sample:
                if sample not in state.list_samples():
                    raise HTTPException(400, f"samples 폴더에 없는 파일입니다: {sample}")
                source = state.settings.samples_dir / sample
            else:
                source = case_wav  # 문장 입력이면 None

            if sim == "assist":
                context = ASSIST_CONTEXT + (f". 사례 상황: {case['situation']}" if case and case["situation"] else "")
            elif sim == "counsel":
                context = f"상담 시나리오: {scenario['name']}. 사용자가 상담사에게 전화로 말하는 상황" if scenario else "상담사와 대화하는 상황"
            else:
                context = SEARCH_CONTEXT
            options = audio.PreprocessOptions(
                # 기본값은 실측 근거로 무음 단축만 켬: 음량 정규화·속도 보정은 Whisper 인식을 오히려 망침 (README 참고)
                loudnorm=_as_bool(pre_loudnorm, False),
                vad=_as_bool(pre_vad, True),
                denoise=_as_bool(pre_denoise, False),
                tempo=_as_bool(pre_tempo, False),
                clarity=_as_bool(pre_clarity, False),
            )
            elderly = _as_bool(is_elderly, True)
            unclear = _as_bool(unclear_speech, False)
            search_engine = state.search
            reference = (reference or "").strip() or None
            inp = PipelineInput(
                source=source,
                raw_wav=raw_wav,
                pre_wav=pre_wav,
                is_elderly=elderly,
                region_name=state.dialect.region_name(region),
                stt_hint=state.dialect.stt_hint(region, extra=CLARITY_HINT_WORDS if unclear else None),
                dictionary=state.dialect.dict_text(region),
                context=context,
                reference=reference,
                options=options,
                unclear_speech=unclear,
                vocabulary=search_engine.vocabulary,
                # 말뜻 추정: 상담은 앞선 대화를 근거로 쓰고, 주제 후보는 검색 문서 제목에서 찾는다
                history=parse_history(history) if sim in ("counsel", "assist") else [],
                topics=lambda t: [d["title"] for d in search_engine.related_docs(t)],
                text=text,
                split_speakers=_as_bool(split_speakers, False),
            )
            try:
                result = run_pipeline(inp, state.stt, state.llm)
            except audio.AudioError as e:
                raise HTTPException(400, f"오디오를 처리하지 못했습니다: {e}") from e
            except STTError as e:
                raise HTTPException(502, f"음성인식 실패: {e}") from e
            except LLMError as e:
                raise HTTPException(502, f"문맥 보정 실패: {e}") from e
        finally:
            if tmp_path:
                tmp_path.unlink(missing_ok=True)

        a, b = result["a"], result["b"]
        intent = b["intent"] or {}

        # 상담원 화면: 사투리 낱말 풀이(사전, 결정적) + 한 줄 요점·확인 질문(AI)
        assist = None
        score = None
        if sim == "assist":
            t = time.perf_counter()
            helper = state.llm.assist(b["dialect_text"], b["standard_text"], context=inp.context, history=inp.history)
            assist = {
                "glossary": glossary(b["dialect_text"], state.dialect.entries(region)),
                "gist": helper["gist"],
                "check": helper["check"],
                "ms": int(round((time.perf_counter() - t) * 1000)),
            }
        if case and case["keywords"]:
            # 정답 핵심 낱말이 상담원 눈앞 문장에 있나: A 는 그대로 받아 적은 문장, B 는 표준어 문장 + 요점
            b_view = f"{b['standard_text']} {(assist or {}).get('gist', '')}"
            score = {"a": keyword_score(a["text"], case["keywords"]), "b": keyword_score(b_view, case["keywords"])}
        state.db.insert_run({
            "run_id": run_id,
            "participant_code": (participant_code or "").strip() or None,
            "age_group": age_group or None,
            "participant_region": participant_region or None,
            "sim": sim,
            "scenario_id": scenario_id if sim == "counsel" else None,
            "region": region,
            "is_elderly": int(elderly),
            "unclear_speech": int(unclear),
            "reference": reference,
            "raw_audio_path": str(raw_wav) if raw_wav else None,
            "pre_audio_path": str(pre_wav) if pre_wav else None,
            "duration_s": result["duration_s"],
            "convert_ms": result["convert_ms"],
            "pre_loudnorm": int(options.loudnorm),
            "pre_vad": int(options.vad),
            "pre_denoise": int(options.denoise),
            "pre_tempo": int(options.tempo),
            "pre_clarity": int(options.clarity),
            "stt_provider": state.settings.stt_provider,
            "llm_provider": f"{state.settings.llm_provider}:{state.settings.llm_model}",
            "a_text": a["text"],
            "a_ms": a["ms"],
            "a_cer": a["cer"],
            "b_raw_text": b["raw_text"],
            "b_dialect_text": b["dialect_text"],
            "b_standard_text": b["standard_text"],
            "b_ms": b["ms"],
            "b_preprocess_ms": b["steps_ms"]["preprocess"],
            "b_stt_ms": b["steps_ms"]["stt"],
            "b_correct_ms": b["steps_ms"]["correct"],
            "b_cer": b["cer"],
            "b_cer_standard": b["cer_standard"],
            "b_snapped": json.dumps(b["snapped"], ensure_ascii=False) if b["snapped"] else None,
            "b_vague": json.dumps(intent["vague"], ensure_ascii=False) if intent else None,
            "b_intent_guess": intent.get("guess"),
            "b_intent_reason": intent.get("reason"),
            "b_intent_confidence": intent.get("confidence"),
            "b_intent_question": intent.get("question"),
            "b_intent_ms": b["steps_ms"].get("intent"),
            "input_mode": result["input_mode"],
            "case_id": case["id"] if case else None,
            "assist_gist": assist["gist"] if assist else None,
            "assist_check": assist["check"] if assist else None,
            "assist_glossary": json.dumps(assist["glossary"], ensure_ascii=False) if assist else None,
            "assist_ms": assist["ms"] if assist else None,
            "score_a": _ratio(score["a"]) if score else None,
            "score_b": _ratio(score["b"]) if score else None,
        })
        return {
            "run_id": run_id,
            "duration_s": result["duration_s"],
            "convert_ms": result["convert_ms"],
            "input_mode": result["input_mode"],
            "speaker_note": result["speaker_note"],
            "a": a,
            "b": b,
            "assist": assist,
            "score": score,
            "audio": None if text_mode else {"raw_url": f"/api/audio/{raw_wav.name}", "pre_url": f"/api/audio/{pre_wav.name}"},
        }

    # ------------------------------------------------------------ 상담 / 검색

    @app.post("/api/counsel")
    def counsel(req: CounselRequest, request: Request):
        state = st(request)
        run = get_run_or_404(state, req.run_id)
        scenario = state.scenario(req.scenario_id)
        if not scenario:
            raise HTTPException(400, f"알 수 없는 시나리오입니다: {req.scenario_id}")
        user_text = (run["a_text"] if req.path == "a" else run["b_standard_text"]) or ""
        history = [*req.history, {"role": "user", "content": user_text.strip() or EMPTY_UTTERANCE}]
        system_prompt = scenario["system_prompt"]
        if req.path == "b" and run.get("b_vague"):
            # B 상담사는 두루뭉술한 말의 추정 뜻을 받아, 단정하지 않고 먼저 확인하게 한다
            system_prompt += counsel_hint({
                "vague": json.loads(run["b_vague"]), "guess": run["b_intent_guess"] or "",
                "confidence": run["b_intent_confidence"], "question": run["b_intent_question"],
            })
        try:
            reply = state.llm.counsel(system_prompt, history)
        except LLMError as e:
            raise HTTPException(502, f"상담 답변 생성 실패: {e}") from e
        state.db.update_run(req.run_id, {f"counsel_{req.path}_reply": reply})
        return {"reply": reply, "user_text": user_text}

    @app.post("/api/search")
    def search(req: SearchRequest, request: Request):
        state = st(request)
        run = get_run_or_404(state, req.run_id)
        query = (run["a_text"] if req.path == "a" else run["b_standard_text"]) or ""
        results = state.search.search(query, k=3)
        hit = hit_at_k(results, req.target_doc_id)
        state.db.update_run(req.run_id, {
            f"search_{req.path}_query": query,
            f"search_{req.path}_results": json.dumps(results, ensure_ascii=False),
            f"hit_{req.path}": None if hit is None else int(hit),
            "target_doc_id": req.target_doc_id,
        })
        return {"query": query, "results": results, "hit": hit}

    # ------------------------------------------------------------ 피드백 / 요약

    @app.post("/api/feedback")
    def feedback(req: FeedbackRequest, request: Request):
        state = st(request)
        if not state.db.set_feedback(req.run_id, req.target, req.ok):
            raise HTTPException(404, f"실행 기록을 찾을 수 없습니다: {req.run_id}")
        return {"ok": True}

    @app.get("/api/summary")
    def summary(request: Request):
        return summarize(st(request).db.all_runs())

    @app.get("/api/export.csv")
    def export_csv(request: Request):
        rows = st(request).db.all_runs()
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=COLUMN_NAMES, lineterminator="\r\n")
        writer.writeheader()
        writer.writerows({k: csv_safe(v) if isinstance(v, str) else v for k, v in r.items()} for r in rows)
        data = "﻿" + buf.getvalue()
        filename = f"poc_runs_{datetime.now():%Y%m%d_%H%M}.csv"
        return Response(
            content=data.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    # ------------------------------------------------------------ 워크숍 실습 (소리 손질만 비교, 문맥 보정 없음)

    @app.get("/api/workshop/config")
    def workshop_config(request: Request):
        return st(request).workshop.public_config()

    @app.post("/api/workshop/take")
    def workshop_take(
        request: Request,
        audio_file: UploadFile = File(..., alias="audio"),
        sentence_id: str | None = Form(None),
    ):
        state = st(request)
        suffix = Path(audio_file.filename or "").suffix.lower()
        if not re.fullmatch(r"\.[0-9a-z]{1,5}", suffix):
            suffix = ".bin"
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix, dir=state.settings.storage_dir / "tmp") as f:
                tmp_path = Path(f.name)
                size = 0
                while chunk := audio_file.file.read(1024 * 1024):
                    size += len(chunk)
                    if size > MAX_UPLOAD_BYTES:
                        raise HTTPException(400, "녹음 파일이 너무 커요 (8MB까지). 조금 짧게 다시 녹음해 주세요.")
                    f.write(chunk)
            return state.workshop.add_take(tmp_path, (sentence_id or "").strip() or None)
        except WorkshopError as e:
            raise HTTPException(e.status, e.message) from e
        finally:
            if tmp_path:
                tmp_path.unlink(missing_ok=True)

    @app.post("/api/workshop/try")
    async def workshop_try(request: Request):
        state = st(request)
        if request.headers.get("content-type", "").startswith("application/json"):
            try:
                body = await request.json()
            except ValueError as e:
                raise HTTPException(400, "요청 내용을 읽지 못했어요. 화면을 새로고침해 주세요.") from e
            if not isinstance(body, dict):
                raise HTTPException(400, "요청 내용을 읽지 못했어요. 화면을 새로고침해 주세요.")
        else:
            body = dict(await request.form())
        options = {k: _as_flag(body.get(k)) for k in OPTION_KEYS}
        sentence_id = body.get("sentence_id")
        try:
            # 받아쓰기는 오래 걸리는 동기 작업이라 스레드에서 돌린다 (다른 참가자 요청을 막지 않도록)
            return await run_in_threadpool(
                state.workshop.try_options, str(body.get("take_id") or ""), str(body.get("condition") or "clean"),
                options, str(sentence_id) if sentence_id else None,
            )
        except WorkshopError as e:
            raise HTTPException(e.status, e.message) from e
        except (audio.AudioError, subprocess.CalledProcessError) as e:
            raise HTTPException(400, "소리를 손질하지 못했어요. 다시 녹음해 주세요.") from e
        except STTError as e:
            raise HTTPException(502, "받아쓰기에 실패했어요. 잠시 뒤 다시 눌러 주세요.") from e

    @app.get("/api/workshop/audio/{name}")
    def workshop_audio(name: str, request: Request):
        root = st(request).workshop.root.resolve()
        path = (root / name).resolve()
        if path.parent != root or not path.is_file():
            raise HTTPException(404, "소리 파일을 찾을 수 없어요 (30분이 지나 지워졌을 수 있어요)")
        return FileResponse(path, media_type="audio/wav")

    @app.post("/api/workshop/survey")
    def workshop_survey(req: SurveyRequest, request: Request):
        state = st(request)
        try:
            answers, comment = state.workshop.validate_survey(req.answers, req.comment)
        except WorkshopError as e:
            raise HTTPException(e.status, e.message) from e
        state.db.insert_survey(answers, comment)
        return {"ok": True}

    @app.get("/api/workshop/survey/results")
    def workshop_survey_results(request: Request):
        if not is_local_request(request.client.host if request.client else None, request.headers):
            raise HTTPException(403, "설문 결과는 진행자 PC에서만 볼 수 있어요.")
        state = st(request)
        return state.workshop.survey_results(state.db.all_surveys())

    # ------------------------------------------------------------ 화면 (빌드된 프론트엔드)
    # frontend/dist 가 있으면 API 와 같은 주소에서 화면을 내보낸다. 외부 공유(터널) 때 주소 하나로 끝난다.
    dist = settings.frontend_dist
    if dist and (dist / "index.html").is_file():
        dist_root = dist.resolve()

        @app.get("/{full_path:path}", include_in_schema=False)
        def frontend(full_path: str):
            if full_path.startswith("api/"):
                raise HTTPException(404, "없는 API 입니다")
            target = (dist_root / full_path).resolve()
            if full_path and target.is_file() and dist_root in target.parents:
                return FileResponse(target)
            return FileResponse(dist_root / "index.html")  # /summary 같은 화면 경로는 SPA 가 처리

    return app


logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
app = create_app()
