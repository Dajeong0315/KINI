@echo off
rem 시연 노트북용 실행 (재고 DB 반영): 액션캠(카메라 1번) + 시험 모드(실시간 상자·이름)
rem   + LG_KINI kini_private 재고 원장에 '개' 단위 반영 (루트 .env 의 DB_* · SUPABASE_ACCOUNT_ID · SUPABASE_FRIDGE_ID)
rem   확인 필요 없는 결과는 자동 반영, 불확실하면 y/n 으로 결정. DB 없이 시험하려면 run_demo.bat
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
".venv\Scripts\python.exe" main.py --source 1 %*
pause
