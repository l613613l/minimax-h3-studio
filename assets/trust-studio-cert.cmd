@echo off
setlocal
set "CERT=%~dp0studio-signing.cer"
if not exist "%CERT%" (
  echo Certificate file not found: %CERT%
  exit /b 1
)
echo Adding the MiniMax-H3 Studio self-signed certificate to the CURRENT USER trust stores...
certutil -user -addstore Root "%CERT%"
certutil -user -addstore TrustedPublisher "%CERT%"
echo.
echo Done. Current-user Root and TrustedPublisher now trust this certificate.
echo Note: This only affects the current Windows user and this self-signed certificate.
echo Restart Explorer or sign out and back in if the publisher prompt does not update immediately.
pause
