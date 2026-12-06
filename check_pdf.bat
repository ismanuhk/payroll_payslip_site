@echo off
cd /d "%~dp0"
call .venv\Scripts\activate
if "%~1"=="" (
  echo Drag your payslip PDF onto this file, or run:  check_pdf.bat "C:\path\payslips.pdf"
  pause & exit /b 1
)
python manage.py inspect_pdf "%~1" --pages 5 --debug
pause
