@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || goto :missing
if not exist "scripts\publish_app_update.py" goto :missing
if not exist "scripts\publisher_setup_dialog.py" goto :missing
set "runner=python"
if exist ".venv\Scripts\python.exe" set "runner=.venv\Scripts\python.exe"
"%runner%" "scripts\publish_app_update.py" save-credentials
set "result=%errorlevel%"
popd
if "%result%"=="0" exit /b 0
echo 未完成导入。如果是手动取消，请直接关闭此窗口。
echo 如果窗口未打开，请检查 Python 和项目依赖是否已安装。
pause
exit /b %result%

:missing
echo 找不到发布脚本，请将此文件放在完整的 WinBox_python 目录中。
pause
exit /b 1
