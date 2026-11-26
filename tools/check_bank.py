"""은행 시연 스토리가 정한 대로 나오는지 미리 돌려 본다 (서버가 켜져 있어야 한다).

  python tools/check_bank.py                 # http://127.0.0.1:8765
  python tools/check_bank.py http://127.0.0.1:8766

data/bank.json 의 시나리오마다 음성을 실제로 받아 적고, 두 화면에 어떤 업무 안내가 뜨는지 보여 준다.
대본이나 음성을 바꾼 뒤에는 발표 전에 꼭 한 번 돌려 볼 것.
"""
import json
import sys
import urllib.request
import uuid

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8765").rstrip("/")


def get(path: str) -> bytes:
    with urllib.request.urlopen(BASE + path, timeout=30) as r:
        return r.read()


def post_form(path: str, fields: dict[str, str], file: tuple[str, bytes] | None) -> dict:
    boundary = uuid.uuid4().hex
    body = b""
    for k, v in fields.items():
        body += f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    if file:
        body += (f'--{boundary}\r\nContent-Disposition: form-data; name="audio"; filename="{file[0]}"\r\n'
                 "Content-Type: application/octet-stream\r\n\r\n").encode() + file[1] + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(BASE + path, data=body, headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=300) as r:
        return json.load(r)


def post_json(path: str, payload: dict) -> dict:
    req = urllib.request.Request(BASE + path, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def main() -> None:
    bank = json.loads(get("/api/bank"))
    name = {t["id"]: t["title"] for t in bank["tasks"]}
    for s in bank["scenarios"]:
        fields = {"region": s["region"], "is_elderly": "true", "sim": "assist"}
        if s["has_audio"]:
            tr = post_form("/api/transcribe", fields, (f"{s['id']}.mp3", get(f"/api/bank/{s['id']}/audio")))
        else:
            tr = post_form("/api/transcribe", {**fields, "text": s["line"]}, None)
        route = post_json("/api/bank/route", {"run_id": tr["run_id"]})
        ok_a, ok_b = route["a"]["task"] == s["expected"], route["b"]["task"] == s["expected"]
        story = "문제 발생 → 해결" if ok_b and not ok_a else "양쪽 모두 맞음" if ok_a and ok_b else "양쪽 모두 못 찾음" if not ok_b and not ok_a else "보정이 오히려 틀림"
        print(f"■ {s['who']} · {s['title']}  [{story}]" + ("" if s["has_audio"] else "  (음성 없음: 대본 글로 돌림)"))
        print(f"  대본      : {s['line']}")
        print(f"  원한 업무 : {name[s['expected']]}")
        print(f"  보정 없이 : {tr['a']['text']}")
        print(f"            → {name.get(route['a']['task'], '찾지 못함')} ({route['a']['score']})")
        print(f"  들어줘요  : {tr['b']['standard_text']}")
        print(f"            → {name.get(route['b']['task'], '찾지 못함')} ({route['b']['score']})")


if __name__ == "__main__":
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    main()
