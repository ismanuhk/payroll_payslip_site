@echo off
cd /d "%~dp0"
echo === Payslip Automation: one-time setup ===
if not exist manage.py (
  echo ERROR: manage.py not found. Open this file from inside the project folder.
  pause & exit /b 1
)
if not exist .venv (
  echo Creating virtual environment...
  python -m venv .venv || (echo Python not found. Install Python 3.11+ and tick "Add to PATH". & pause & exit /b 1)
)
call .venv\Scripts\activate
python -m pip install --upgrade pip
pip install -r requirements.txt || (echo Install failed. Send a photo of the error. & pause & exit /b 1)
if not exist .env copy .env.local.example .env
python manage.py makemigrations payroll
python manage.py migrate
echo.
echo === Create your admin login (you choose the username and password; the password is invisible while typing) ===
python manage.py createsuperuser
echo.
echo Setup finished. Next: double-click run_tests.bat, then run_server.bat
pause
