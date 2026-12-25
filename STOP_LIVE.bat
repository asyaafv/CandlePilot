@echo off
setlocal
cd /d "%~dp0"
if not exist "data" mkdir "data"
type nul > "data\LIVE_STOP"
echo Stop requested. Keep the live runner open to reconcile and exit its own positions.
echo If it is not running, inspect and manage its orders/positions in Webull.
echo No Bitcoin orders are ever created by the stop process.
pause
