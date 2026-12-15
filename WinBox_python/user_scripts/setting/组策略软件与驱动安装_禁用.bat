@echo off
chcp 936 >nul 2>&1
title 开启软件安装限制

echo.
echo ==========================================
echo   开启软件安装限制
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

echo [步骤1/6] 禁止用户安装软件...
reg add "HKLM\Software\Policies\Microsoft\Windows\Installer" /v DisableUserInstalls /t REG_DWORD /d 1 /f

echo [步骤2/6] 关闭 Windows Installer...
reg add "HKLM\Software\Policies\Microsoft\Windows\Installer" /v DisableMsi /t REG_DWORD /d 2 /f

echo [步骤3/6] 阻止安装更新和升级...
reg add "HKLM\Software\Policies\Microsoft\Windows\Installer" /v DisablePatch /t REG_DWORD /d 1 /f

echo [步骤4/6] 启用软件限制策略 SRP...
reg add "HKLM\Software\Policies\Microsoft\Windows\Safer" /v Enabled /t REG_DWORD /d 1 /f

echo [步骤5/6] 还原 Smart App Control 默认状态...
reg delete "HKLM\System\CurrentControlSet\Control\CI" /v VerifiedAndReputablePolicyState /f >nul 2>&1
echo     已还原

echo [步骤6/6] 刷新组策略...
gpupdate /force >nul 2>&1

echo.
echo ==========================================
echo   已开启，建议重启电脑
echo ==========================================
echo.
pause
