@echo off
rem EasyTrade local reports: http://127.0.0.1:8000
cd /d "%~dp0"
start "" http://127.0.0.1:8000
"C:\Users\Administrator\AppData\Local\Python\bin\python3.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8000
