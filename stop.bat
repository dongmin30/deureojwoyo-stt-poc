@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo ============================================
echo   STT POC 시뮬레이터 종료
echo ============================================

rem ---- 1. 포트를 점유한 우리 서버(python/node)만 종료 (백엔드 8765, 프론트엔드 5173)
rem      Docker 등 다른 프로그램이 같은 포트를 쓰고 있으면 건드리지 않는다
for %%P in (8765 5173) do (
    for /f "tokens=5" %%I in ('netstat -ano ^| findstr ":%%P " ^| findstr LISTENING') do (
        tasklist /FI "PID eq %%I" /NH | findstr /I "python.exe node.exe" >nul && (
            echo [종료] 포트 %%P  PID %%I
            taskkill /PID %%I /T /F >nul 2>&1
        ) || echo [건너뜀] 포트 %%P 은 다른 프로그램^(PID %%I^)이 쓰고 있어 끄지 않았습니다.
    )
)

rem ---- 2. start.bat / share.bat 이 연 서버 창 닫기
taskkill /FI "WINDOWTITLE eq STT-POC Backend*" /T /F >nul 2>&1
taskkill /FI "WINDOWTITLE eq STT-POC Frontend*" /T /F >nul 2>&1

rem ---- 2-1. share.bat 의 외부 공개 끄기: 우리가 연 Cloudflare 터널 창, 그리고 Tailscale Funnel
taskkill /FI "WINDOWTITLE eq STT-POC Tunnel*" /T /F >nul 2>&1
set "TS=%ProgramFiles%\Tailscale\tailscale.exe"
if exist "%TS%" (
    "%TS%" funnel reset >nul 2>&1 && echo [종료] 외부 공개 주소를 닫았습니다.
)

rem ---- 3. 확인
set LEFT=
netstat -ano | findstr ":8765 " | findstr LISTENING >nul && set LEFT=1
netstat -ano | findstr ":5173 " | findstr LISTENING >nul && set LEFT=1
if defined LEFT (
    echo [경고] 아직 포트를 사용 중인 프로세스가 있습니다. 위에 [건너뜀] 이 있으면 다른 프로그램^(예: Docker^)이니 직접 끄세요.
) else (
    echo 모두 종료되었습니다.
)
timeout /t 3 >nul
