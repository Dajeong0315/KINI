@echo off
rem 시연 노트북용 실행: 액션캠(카메라 1번) + 시험 모드(실시간 상자·이름) + 재고 DB 반영 안 함
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
".venv\Scripts\python.exe" main.py --source 1 --no-sync %*
pause
