"""은행 시뮬레이션용 AI 음성을 ElevenLabs 로 만든다 (사람이 말하는 것처럼 들리는 목소리).

  1) .env 에 ELEVENLABS_API_KEY=... 를 넣는다 (키는 저장소에 올리지 않는다).
  2) python tools/make_bank_voices_eleven.py design
       시나리오마다 목소리 후보 3개를 만들어 ../음성/은행_후보/<id>_1.mp3 ~ _3.mp3 로 저장한다.
  3) 들어 보고 고른다.
       python tools/make_bank_voices_eleven.py make grandma 2
       고른 후보로 대본을 읽혀 ../음성/은행/grandma.mp3 로 저장한다 (전 파일은 .bak 로 남긴다).
  4) 서버를 켜고 python tools/check_bank.py 로 시연 결과가 그대로인지 확인한다.

ElevenLabs 에는 대본 글과 목소리 설명만 보낸다. 음성 파일은 저장소에 올리지 않는다.
"""
import base64
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT.parent / "음성" / "은행"
CAND = ROOT.parent / "음성" / "은행_후보"
API = "https://api.elevenlabs.io/v1"
TTS_MODELS = ["eleven_v4", "eleven_v3"]  # 앞에서부터 시도

# 목소리 설명과 후보를 들어 볼 때 읽힐 글(100자 이상이어야 한다)
VOICES = {
    "grandma": {
        "desc": ("A Korean woman in her late seventies from rural Jeolla province, speaking Korean on a phone call. "
                 "Thin, slightly hoarse and shaky elderly voice, slow pace, worried and flustered, short breaths "
                 "between phrases. Natural everyday speech, not a narrator. Strong Jeolla dialect intonation."),
        "sample": ("아이고, 여보세요. 거기 은행이지라? 내가 시방 큰일이 나부렀어. 모르는 사람이 전화 와서 돈 보내라 헌디, "
                   "벌써 보내부렀어. 어쩐다냐. 우리 아들이 알믄 난리가 날 것인디, 이것을 어째야 쓰까 모르겄네."),
    },
    "grandpa": {
        "desc": ("A Korean man in his late seventies from Gyeongsang province, speaking Korean on a phone call. "
                 "Low, gravelly, slightly breathy elderly voice, slow and blunt, pauses to think, mumbles a little. "
                 "Natural everyday speech, not a narrator. Strong Gyeongsang dialect intonation."),
        "sample": ("여보세요, 거 은행 맞는교. 내가 뭐 좀 물어볼라꼬 전화했심더. 아들한테 돈 쪼매 부치줄라카는데 "
                   "우째 하면 되는교. 폰으로는 몬 하겠다. 눈도 침침하고 글씨도 작아가 영 모르겠는기라. 좀 갈차 주이소."),
    },
    "dialect": {
        "desc": ("A Korean man in his fifties from Busan, speaking Korean on a phone call. "
                 "Rough, fast, slightly anxious voice of an ordinary working man, casual and unpolished. "
                 "Natural everyday speech, not a narrator. Strong Gyeongsang (Busan) dialect intonation."),
        "sample": ("여보세요, 은행이지예. 아 큰일 났심더. 내가 방금 돈을 엉뚱한 사람한테 부치뿟다. "
                   "이거 도로 받을 수 있는교. 계좌번호를 하나 잘못 눌러가 딴 사람한테 가뿟는데 우짜면 좋습니꺼. 빨리 좀 알아봐 주이소."),
    },
}


def key() -> str:
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        if line.startswith("ELEVENLABS_API_KEY="):
            v = line.split("=", 1)[1].strip().strip('"')
            if v:
                return v
    sys.exit(".env 에 ELEVENLABS_API_KEY 가 없습니다.")


def call(path: str, body: dict) -> bytes:
    req = urllib.request.Request(API + path, data=json.dumps(body).encode(),
                                 headers={"xi-api-key": key(), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"{e.code} {e.read().decode('utf-8', 'replace')[:400]}") from None


def scenarios() -> dict:
    return {s["id"]: s for s in json.loads((ROOT / "data" / "bank.json").read_text(encoding="utf-8"))["scenarios"]}


def design(only: list[str]) -> None:
    CAND.mkdir(parents=True, exist_ok=True)
    ids_path = CAND / "ids.json"
    ids = json.loads(ids_path.read_text(encoding="utf-8")) if ids_path.exists() else {}
    for sid, v in VOICES.items():
        if only and sid not in only:
            continue
        res = json.loads(call("/text-to-voice/design",
                              {"voice_description": v["desc"], "text": v["sample"], "model_id": "eleven_ttv_v3"}))
        ids[sid] = []
        for i, p in enumerate(res["previews"], 1):
            path = CAND / f"{sid}_{i}.mp3"
            path.write_bytes(base64.b64decode(p["audio_base_64"]))
            ids[sid].append(p["generated_voice_id"])
            print(f"{sid} 후보 {i}: {path}")
        ids_path.write_text(json.dumps(ids, ensure_ascii=False, indent=1), encoding="utf-8")


def make(sid: str, n: int) -> None:
    ids = json.loads((CAND / "ids.json").read_text(encoding="utf-8"))
    s = scenarios()[sid]
    voice = json.loads(call("/text-to-voice", {"voice_name": f"bank-{sid}", "voice_description": VOICES[sid]["desc"],
                                               "generated_voice_id": ids[sid][n - 1]}))
    audio, err = None, ""
    for model in TTS_MODELS:
        try:
            audio = call(f"/text-to-speech/{voice['voice_id']}?output_format=mp3_44100_128",
                         {"text": s["line"], "model_id": model, "language_code": "ko"})
            print(f"읽기 모델: {model}")
            break
        except RuntimeError as e:
            err = str(e)
    if audio is None:
        sys.exit(f"읽기 실패: {err}")
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / Path(s["audio"]).name
    if path.exists():
        bak = path.with_suffix(".edge.bak")
        if not bak.exists():
            path.replace(bak)
    path.write_bytes(audio)
    print(f"{sid}: {path}")


if __name__ == "__main__":
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    a = sys.argv[1:]
    if a[:1] == ["design"]:
        design(a[1:])
    elif a[:1] == ["make"] and len(a) == 3:
        make(a[1], int(a[2]))
    else:
        print(__doc__)
