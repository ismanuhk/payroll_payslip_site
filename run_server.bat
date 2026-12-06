@echo off
cd /d "%~dp0"
call .venv\Scripts\activate
echo Open http://localhost:8000 in your browser. Press Ctrl+C here to stop.
python manage.py runserver
pause
