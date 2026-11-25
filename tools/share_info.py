"""외부 공유 주소를 알아내고, 접속 코드가 들어간 QR 코드를 만들고, 공개 주소가 실제로 열리는지 확인한다.

share.bat 이 호출한다:
  python tools/share_info.py --code 123456 --cf-log storage/tmp/cloudflared.log   (Cloudflare 임시 터널, 기본)
  python tools/share_info.py --code 123456                                        (Tailscale Funnel)
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TAILSCALE = Path(r"C:\Program Files\Tailscale\tailscale.exe")
QR_PATH = ROOT / "share_qr.png"
WORKSHOP_QR_PATH = ROOT / "share_qr_workshop.png"  # 워크숍 실습 화면(/workshop)으로 바로 들어가는 QR


def public_base_url() -> str:
    out = subprocess.run([str(TAILSCALE), "status", "--json"], capture_output=True, text=True, encoding="utf-8", check=True)
    dns = json.loads(out.stdout)["Self"]["DNSName"].rstrip(".")
    return f"https://{dns}"


def cloudflare_base_url(log_path: Path, timeout_s: int = 60) -> str | None:
    """cloudflared 로그에서 이번 실행의 임시 주소(https://<무작위>.trycloudflare.com)를 찾는다."""
    # api.trycloudflare.com 은 cloudflared 의 오류 줄에 나오는 주소라 제외한다
    pattern = re.compile(r"https://(?!api\.)[a-z0-9-]+\.trycloudflare\.com")
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            m = pattern.search(log_path.read_text(encoding="utf-8", errors="replace"))
            if m:
                return m.group(0)
        except OSError:
            pass
        time.sleep(1)
    return None


def wait_until_reachable(url: str, timeout_s: int = 90) -> bool:
    """Funnel 은 처음 켤 때 HTTPS 인증서를 받느라 수십 초 걸릴 수 있다."""
    deadline = time.time() + timeout_s
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=10) as r:
                if r.status == 200:
                    return True
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            pass
        time.sleep(3)
    return False


def write_qr(url: str, path: Path) -> None:
    import qrcode

    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=12, border=3)
    qr.add_data(url)
    qr.make(fit=True)
    qr.make_image(fill_color="black", back_color="white").save(path)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--code", required=True)
    ap.add_argument("--no-open", action="store_true")
    ap.add_argument("--cf-log", type=Path, help="cloudflared 로그 파일. 주면 Cloudflare 임시 주소를 쓴다")
    args = ap.parse_args()

    if args.cf_log:
        base = cloudflare_base_url(args.cf_log)
        if not base:
            print("Cloudflare 가 주소를 내주지 않았습니다. 터널 창의 메시지를 확인하고 다시 실행하거나,")
            print("share.bat ts 로 Tailscale 방식을 쓰세요.")
            return 3
    else:
        base = public_base_url()
    with_code = f"{base}/?code={args.code}"
    workshop = f"{base}/workshop?code={args.code}"
    write_qr(with_code, QR_PATH)
    write_qr(workshop, WORKSHOP_QR_PATH)

    print()
    print("=" * 64)
    print(f"  공개 주소   : {base}")
    print(f"  접속 코드   : {args.code}")
    print(f"  [워크숍] 참가자에게 줄 실습 링크: {workshop}")
    print(f"  [워크숍] 실습 QR : {WORKSHOP_QR_PATH}")
    print(f"  [워크숍] 사용법  : {base}/guide/index.html")
    print(f"  전체 서비스 링크 : {with_code}")
    print(f"  전체 서비스 QR   : {QR_PATH}")
    print("=" * 64)
    if args.cf_log:
        print("  이 주소는 실행할 때마다 바뀝니다. QR 은 지금 만든 것만 유효합니다.")
    print("공개 주소가 열리는지 확인하는 중... (최대 1분쯤 걸릴 수 있음)")
    ok = wait_until_reachable(f"{base}/api/status")
    print("  -> 외부에서 접속 가능합니다." if ok else "  -> 아직 응답이 없습니다. 잠시 뒤 휴대폰(LTE)으로 직접 열어 보세요.")
    if not args.no_open:
        # 워크숍에서 바로 쓰도록 실습 QR 과 실습 화면을 연다 (전체 서비스는 위 링크로)
        webbrowser.open(str(WORKSHOP_QR_PATH))
        webbrowser.open(workshop)
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
