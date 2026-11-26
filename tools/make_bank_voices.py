"""은행 시뮬레이션용 AI 음성을 만든다 (data/bank.json 의 대본 → ../음성/은행/<id>.mp3).

  pip install edge-tts
  python tools/make_bank_voices.py

Microsoft Edge 의 읽어 주기 음성을 쓴다 (대본 글만 보낸다). 표준 억양으로 읽으므로 사투리 억양은 나지 않는다.
조에서 따로 만든 AI 음성이 있으면 같은 파일 이름으로 바꿔 넣으면 된다. 음성 파일은 저장소에 올리지 않는다.
"""
import asyncio
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT.parent / "음성" / "은행"


async def main() -> None:
    import edge_tts

    OUT.mkdir(parents=True, exist_ok=True)
    for s in json.loads((ROOT / "data" / "bank.json").read_text(encoding="utf-8"))["scenarios"]:
        path = OUT / Path(s["audio"]).name
        # 어르신 말투에 가깝게 조금 느리고 낮게
        await edge_tts.Communicate(s["line"], s["voice"], rate="-15%", pitch="-8Hz").save(str(path))
        print(f"{s['id']}: {path}")


if __name__ == "__main__":
    if sys.platform == "win32":
        sys.stdout.reconfigure(encoding="utf-8")
    asyncio.run(main())
