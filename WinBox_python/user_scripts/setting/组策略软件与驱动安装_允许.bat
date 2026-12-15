@echo off
chcp 936 >nul 2>&1
title 解除软件安装限制

echo.
echo ==========================================
echo   解除软件安装限制
echo ==========================================
echo.

powershell.exe -NoProfile -NonInteractive -Command "try { $p = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent()); if ($p.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { exit 0 } else { exit 1 } } catch { Write-Error $_; exit 2 }"
if errorlevel 2 (
    echo ERROR: Unable to check administrator privileges. See the error above.
    pause
    exit /b 2
)
if errorlevel 1 (
    echo ERROR: This window is not elevated. Run Command Prompt as administrator first.
    pause
    exit /b 1
)

echo [步骤1/8] 删除本地组策略文件...
del "C:\Windows\System32\GroupPolicy\Machine\Registry.pol" /f >nul 2>&1
echo     已处理

echo [步骤2/8] 删除 DisableUserInstalls...
reg delete "HKLM\Software\Policies\Microsoft\Windows\Installer" /v DisableUserInstalls /f >nul 2>&1

echo [步骤3/8] 删除 DisableMsi...
reg delete "HKLM\Software\Policies\Microsoft\Windows\Installer" /v DisableMsi /f >nul 2>&1

echo [步骤4/8] 删除 DisablePatch...
reg delete "HKLM\Software\Policies\Microsoft\Windows\Installer" /v DisablePatch /f >nul 2>&1

echo [步骤5/8] 禁用软件限制策略 SRP...
reg add "HKLM\Software\Policies\Microsoft\Windows\Safer" /v Enabled /t REG_DWORD /d 0 /f

echo [步骤6/8] 启动 Windows Installer 服务...
sc config msiserver start= demand >nul 2>&1
net start msiserver >nul 2>&1
sc query msiserver | findstr /i "RUNNING" >nul 2>&1
if %errorlevel% equ 0 (echo     已启动) else (echo     启动失败，可能需要重启)

echo [步骤7/8] 禁用 WDAC 代码完整性强制...
reg add "HKLM\System\CurrentControlSet\Control\CI" /v VerifiedAndReputablePolicyState /t REG_DWORD /d 0 /f >nul 2>&1
reg add "HKLM\System\CurrentControlSet\Control\CI" /v UMCIEnabled /t REG_DWORD /d 0 /f >nul 2>&1
echo     已设置

echo [步骤8/8] 刷新组策略...
gpupdate /force >nul 2>&1

echo.
echo ==========================================
echo   已解除，建议重启电脑
echo ==========================================
echo.
pause
