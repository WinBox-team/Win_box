@echo off
chcp 936 >nul 2>&1

:版本:01
@echo off &color 0A &title %~n0
pushd %~dp0
mode con: cols=72 lines=20
setLocal EnableDelayedExpansion



:: 获取管理员权限
set file=%temp%\s.sys.vbs
Reg.exe query "HKU\S-1-5-19\Environment" > nul 2>nul
If Not %ERRORLEVEL% EQU 0 (
  echo Set UAC = CreateObject("Shell.Application"^) > %file%
  echo UAC.ShellExecute "%~f0", "", "", "runas", 1 >> %file%
  start "" /WAIT %file%
  del %file%>nul 2>&1
  exit /b
)


:Begin
:: 界面显示
echo.
echo   搬家改身份
echo  ---------------------------------------------------------------------
echo.
echo      如果需要修改USB网卡MAC地址，请先插上网卡！
echo.
echo  ---------------------------------------------------------------------
echo.
echo  按任意键开始！ &pause >nul
cls
echo.
ping -n 3 127.0.0.1 >nul
:: 检测7z软件
if not exist "C:\Program Files\7-Zip\7z.exe" (echo. &echo 请先安装7z软件，按任意键继续！ &pause >nul &exit)


:: 清除所有用户名的全名
PowerShell.exe -Command "Get-LocalUser | ForEach-Object { Set-LocalUser -Name $_.Name -FullName '' }" >nul 2>nul

:: 获取当前用户名和用户sid

for /F "skip=2 tokens=1,2 delims= " %%a in ('PowerShell.exe -Command "Get-LocalUser | Where-Object { $_.Enabled -eq $true} | Select-Object Name,  SID"') do (
	echo %%~a:%%~b | findstr "[0-9]*-[0-9]*-[0-9]*-[0-9]" >nul && (
		set "name=%%~a"
		set "sid=%%~b"
		if /i "!name!"=="%username%" (
			set AdminUser=!name! & set AdminUserSID=!sid!
		) else (
			set StdUser=!name! & set StdUserSID=!sid!
		)
	)
)

set AdminUser=%AdminUser: =%
set "userpassword1="
if not defined StdUser (echo WINBOX_PASSWORD_UNCHANGED>C:\user.txt & goto :glymima)
set StdUser=%StdUser: =%
cls
::设置账户密码
:mima
set "userpassword1="
set "userpassword2="
echo ============================================================
echo   更改账户密码 — 标准帐户（%StdUser%）
echo ============================================================
echo.
echo 温馨提示：新密码要求包含英文大小写字母、数字和符号，
echo 其中符号请使用 . - _ @ # $ + =，其他符号不支持。
echo.
set /p userpassword1=请输入新的标准帐户密码（直接按回车键则跳过该步骤）：
if not defined userpassword1 (echo WINBOX_PASSWORD_UNCHANGED>C:\user.txt & goto :glymima)
call :checkpwd userpassword1
if errorlevel 1 (echo.密码含有不支持的字符，请重新输入一个密码。 & goto mima)
echo.
set /p userpassword2=请再次输入新的标准帐户密码：
if not "%userpassword1%"=="%userpassword2%" (echo 两次输入的密码不一致，请重新输入 & set userpassword1= & set userpassword2= & goto mima)
:std_confirm
echo.
echo 你输入的新密码是：%userpassword1%（屏幕上会明文显示，请注意周围无人）
echo.
set "confirminput=Y"
set /p confirminput=确认修改请输入 Y 或按回车键，想撤回重新输入请按 N：
call :checkconfirm confirminput
if errorlevel 1 (echo 只能输入 Y 或 N（或直接回车确认）。 & goto std_confirm)
if /i "%confirminput%"=="N" (echo 已撤回，请重新输入密码。 & set userpassword1= & set userpassword2= & goto mima)
echo %userpassword1% >C:\user.txt

::修改标准账户密码
net user %StdUser% %userpassword1% >nul
if not %errorlevel% == 0  (echo.Windows 拒绝了该密码，请换更复杂的（如至少 10位、含大小写字母和数字和符号） & goto mima)

cls
:glymima
set "adminpassword1="
set "adminpassword2="
echo ============================================================
echo   更改账户密码 — 管理员帐户（%AdminUser%）
echo ============================================================
echo.
echo 温馨提示：新密码要求包含英文大小写字母、数字和符号，
echo 其中符号请使用 . - _ @ # $ + =，其他符号不支持。
echo.
set /p adminpassword1=请输入新的管理员密码（直接按回车键则跳过该步骤）：
if not defined adminpassword1 (echo WINBOX_PASSWORD_UNCHANGED>C:\admin.txt & goto :password_done)
call :checkpwd adminpassword1
if errorlevel 1 (echo.密码含有不支持的字符，请重新输入一个密码。 & goto glymima)
echo.
set /p adminpassword2=请再次输入新的管理员密码：
if not "%adminpassword1%"=="%adminpassword2%" (echo 两次输入的密码不一致，请重新输入 & set adminpassword1= & set adminpassword2= & goto glymima)
:admin_confirm
echo.
echo 你输入的新密码是：%adminpassword1%（屏幕上会明文显示，请注意周围无人）
echo.
set "confirminput=Y"
set /p confirminput=确认修改请输入 Y 或按回车键，想撤回重新输入请按 N：
call :checkconfirm confirminput
if errorlevel 1 (echo 只能输入 Y 或 N（或直接回车确认）。 & goto admin_confirm)
if /i "%confirminput%"=="N" (echo 已撤回，请重新输入密码。 & set adminpassword1= & set adminpassword2= & goto glymima)
echo %adminpassword1% >C:\admin.txt


::修改管理员账户密码
net user %AdminUser% %adminpassword1% >nul
if not %errorlevel% == 0  (echo.Windows 拒绝了该密码，请换更复杂的（如至少 10位、含大小写字母和数字和符号） & goto glymima)

:password_done
cls
echo.
echo 密码步骤已完成，5秒后会自动继续
timeout /t 5

:: 设置用户帐户自动登陆
if not defined StdUser goto :manual_login
if not defined userpassword1 goto :manual_login
(
echo Windows Registry Editor Version 5.00
echo.
echo [HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon]
echo "AutoAdminLogon"="1"
echo "DefaultUserName"="%StdUser%"
echo "DefaultPassword"="%userpassword1%"
)>C:\AutoLoginAsAdmin.reg
regedit -s C:\AutoLoginAsAdmin.reg
del /f /q C:\AutoLoginAsAdmin.reg >nul 2>&1
goto :login_done
:manual_login
reg add "HKLM\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon" /v AutoAdminLogon /t REG_SZ /d 0 /f >nul 2>&1
if errorlevel 1 (echo Failed to disable automatic login. & pause & exit /b 1)
:login_done

:: 清理网卡历史记录
call :CleanAdapter

:: 修改网卡MAC
call :SetAdapterMAC

:: 修改计算机名
call :SetPCName


cls
echo.
echo 接下来系统修改sid并会自动重启，请耐心等待至修改结束！
timeout /t 5 /nobreak >nul

call "%~dp0sid\setSID.bat"


goto :eof


:: -------------------------- 函数定义部分 --------------------------

:: ######################清除网卡wifi记录 开始######################

:CleanAdapter
echo. &echo 正在清除网卡记录...
del %~dp0info.txt  >nul 2>nul
::彻底禁用一些不使用的网卡
netsh interface teredo set state disable >nul 2>nul
netsh interface 6to4 set state disable >nul 2>nul
netsh interface isatap set state disable >nul 2>nul

for /f "tokens=6-10 delims=-_" %%a in ('reg query HKU') do (
	if "%%e"=="" set SID=S-1-5-21-%%a-%%b-%%c-%%d
	reg delete HKEY_USERS\!SID!\Software\Microsoft\Windows\CurrentVersion\Network\DataUsage\Wlan /f >nul 2>nul
)
reg delete "HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Windows NT\CurrentVersion\NetworkList\Profiles" /f >nul 2>nul
reg delete "HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Windows NT\CurrentVersion\NetworkList\Signatures\Unmanaged" /f >nul 2>nul

netsh wlan delete profile name="*" >nul 2>nul
netsh wlan show profile >nul 2>nul

echo.
echo 清除网卡记录结束！

ping -n 2 127.0.0.1 >nul

:: 检测USB网卡是否存在
if exist C:\Adapter.txt del /f /q C:\Adapter.txt >nul
for /f "skip=1 tokens=1-3 delims=," %%a in ('getmac /fo csv /v') do (
	(echo %%~a,%%~b,%%~c | findstr /C:"已禁用" >nul) || (echo %%~a,%%~b,%%~c | findstr /C:"暂缺" >nul)
	if errorlevel 1 echo %%~a,%%~b,%%~c >>C:\Adapter.txt &echo 修改前MAC：%%~a %%~c >>C:\MACInfo.txt
)
if not exist "C:\MACInfo.txt" (echo.& echo 未检测到网卡，请将USB网卡弹入虚拟机后再试！ & pause &goto CleanAdapter)
if exist C:\MACInfo.txt del /f /q C:\MACInfo.txt
goto :eof

:: ######################清除网卡wifi记录 结束######################


:: ######################修改网卡MAC地址 开始######################
:SetAdapterMAC
echo.
echo 正在修改网卡MAC地址……
ping -n 2 127.0.0.1 >nul

:EnableNIC
cls
echo.
echo 正在启用所有网卡……
setlocal enabledelayedexpansion
for /f  "skip=2 tokens=7 delims=\" %%a in ('reg query "HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Control\Network\{4D36E972-E325-11CE-BFC1-08002BE10318}"') do (
  for /f "skip=2 tokens=2 delims=REG_SZ" %%i in ('reg query "HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Control\Network\{4D36E972-E325-11CE-BFC1-08002BE10318}\%%a\Connection" /v "Name"') do (
  set "name=%%i"
  set "name=!name:~4!"
  netsh interface set interface name="!name!" admin=enable >nul 2>nul
  )
)
endlocal

:QueryMac1
cls
echo.
echo 正在查询所有网卡MAC……
(
  echo 修改前MAC：
  call :Adapter
)>>C:\MACInfo.txt

:DisableNIC
cls
echo.
echo 正在禁用所有网卡……
setlocal enabledelayedexpansion
for /f  "skip=2 tokens=7 delims=\" %%a in ('reg query "HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Control\Network\{4D36E972-E325-11CE-BFC1-08002BE10318}"') do (
  for /f "skip=2 tokens=2 delims=REG_SZ" %%i in ('reg query "HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Control\Network\{4D36E972-E325-11CE-BFC1-08002BE10318}\%%a\Connection" /v "Name"') do (
    set "name=%%i"
    set "name=!name:~4!"
    netsh interface set interface name="!name!" admin=disable >nul 2>nul
  )
)
endlocal

::假设网卡总数为30，不够的话自己修改下面三处“10030”的后两位数。
:CleanMac
cls
echo.
echo 正在清理网卡出厂MAC……
setlocal enabledelayedexpansion
for /l %%a in (10000,1,10030) do (
  set b=%%a
  echo Y | reg delete "HKEY_LOCAL_MACHINE\SYSTEM\ControlSet001\Control\Class\{4D36E972-E325-11CE-BFC1-08002BE10318}\!b:~-4!" /v "OriginalNetworkAddress" /f >nul 2>nul
)
endlocal

::这里给控制面板网卡右键手动添加MAC地址的注册表参数。
:ManAddMac
cls
echo.
echo 正在添加手动修改MAC选项……
setlocal enabledelayedexpansion
for /l %%a in (10000,1,10030) do (
  set b=%%a
  reg query "HKLM\SYSTEM\CurrentControlSet\Control\Class\{4D36E972-E325-11CE-BFC1-08002bE10318}\!b:~-4!"  >nul 2>nul &&(
    reg add "HKLM\SYSTEM\CurrentControlSet\Control\Class\{4D36E972-E325-11CE-BFC1-08002bE10318}\!b:~-4!\Ndi\params\NetworkAddress" /v "ParamDesc" /d "网络MAC地址" /f  >nul 2>nul
    reg add "HKLM\SYSTEM\CurrentControlSet\Control\Class\{4D36E972-E325-11CE-BFC1-08002bE10318}\!b:~-4!\Ndi\params\NetworkAddress" /v "type" /d "edit" /f  >nul 2>nul
    reg add "HKLM\SYSTEM\CurrentControlSet\Control\Class\{4D36E972-E325-11CE-BFC1-08002bE10318}\!b:~-4!\Ndi\params\NetworkAddress" /v "default" /d "" /f  >nul 2>nul
    reg add "HKLM\SYSTEM\CurrentControlSet\Control\Class\{4D36E972-E325-11CE-BFC1-08002bE10318}\!b:~-4!\Ndi\params\NetworkAddress" /v "LimitText" /d "12" /f  >nul 2>nul
    reg add "HKLM\SYSTEM\CurrentControlSet\Control\Class\{4D36E972-E325-11CE-BFC1-08002bE10318}\!b:~-4!\Ndi\params\NetworkAddress" /v "UpperCase" /d "1" /f  >nul 2>nul
    reg add "HKLM\SYSTEM\CurrentControlSet\Control\Class\{4D36E972-E325-11CE-BFC1-08002bE10318}\!b:~-4!\Ndi\params\NetworkAddress" /v "Optional" /d "1" /f >nul 2>nul
  )
)
endlocal

:ChangeMAC
cls
echo.
echo 正在修改所有MAC……
timeout /t 2 >nul 2>nul
cls
echo.
echo ======================================================================================
echo.
setlocal enabledelayedexpansion
for /l %%a in (10000,1,10030) do (
  set b=%%a
  set NICID=!b:~-4!
  call :FindNIC
)
endlocal

:EnableNIC
setlocal enabledelayedexpansion
for /f  "skip=2 tokens=7 delims=\" %%a in ('reg query "HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Control\Network\{4D36E972-E325-11CE-BFC1-08002BE10318}"') do (
  for /f "skip=2 tokens=2 delims=REG_SZ" %%i in ('reg query "HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Control\Network\{4D36E972-E325-11CE-BFC1-08002BE10318}\%%a\Connection" /v "Name"') do (
    set "name=%%i"
    set "name=!name:~4!"
    netsh interface set interface name="!name!" admin=enable >nul 2>nul
  )
)
endlocal

:QueryMac2
::查询修改后的所有MAC,这里一定要等待几秒，否则会出现有的网卡查询不到的情况
timeout /t 5 >nul 2>nul
echo.
echo ======================================================================================
(
  echo 修改后MAC：
  call :Adapter
  echo 说明:
  echo 1、此处无法查询已拔出的无线网卡MAC,需要查询请提前插入网卡。
  echo 2、虚拟机网卡名称以“Ethernet*”开头的请改名，否则会失败。
)>>C:\MACInfo.txt


goto :eof

::=======================下面是被调用的修改MAC的子程序=======================
:FindNIC
for /f "skip=2 tokens=3" %%i in ('reg query "HKLM\SYSTEM\CurrentControlSet\Control\Class\{4D36E972-E325-11CE-BFC1-08002BE10318}\%NICID%" /v "DeviceInstanceID" 2^>nul') do (
  echo "%%i" | findstr /i "USB" >nul &&call :UsbNIC
)
for /f "skip=2 tokens=3,*" %%i in ('reg query "HKLM\SYSTEM\CurrentControlSet\Control\Class\{4D36E972-E325-11CE-BFC1-08002BE10318}\%NICID%" /v "DriverDesc" 2^>nul') do (
  echo "%%i%%j" | findstr /i "Controller" >nul &&call :zjyxNIC
)
::查找六个主要网卡芯片厂商的厂商ID：Atheros(创锐讯)、Broadcom(博通)、Intel(英特尔)、MediaTek(联发科)、Ralink(雷凌)、Realtek(瑞昱)
for /f "skip=2 tokens=3" %%i in ('reg query "HKLM\SYSTEM\CurrentControlSet\Control\Class\{4D36E972-E325-11CE-BFC1-08002BE10318}\%NICID%" /v "DeviceInstanceID" 2^>nul') do (
  echo "%%i" | findstr /i /c:"VEN_168C" /c:"VEN_14E4" /c:"VEN_8086"  /c:"VEN_14C3"  /c:"VEN_148F" /c:"VEN_10EC" >nul &&(systeminfo | findstr /i VMware >nul 2>nul && call :LanNIC || call :zjwxNIC_check)
)
for /f "skip=2 tokens=3" %%i in ('reg query "HKLM\SYSTEM\CurrentControlSet\Control\Class\{4D36E972-E325-11CE-BFC1-08002BE10318}\%NICID%" /v "DeviceInstanceID" 2^>nul') do (
  echo "%%i" | findstr /i "ROOT\VMWARE\0" >nul &&call :VM_NIC
)
for /f "skip=2 tokens=3,*" %%i in ('reg query "HKLM\SYSTEM\CurrentControlSet\Control\Class\{4D36E972-E325-11CE-BFC1-08002BE10318}\%NICID%" /v "DriverDesc" 2^>nul') do (
  echo "%%i" | findstr /i "VBOX" >nul &&call :VB_NIC
)
goto :eof

:zjwxNIC_check
for /f "skip=2 tokens=3,*" %%i in ('reg query "HKLM\SYSTEM\CurrentControlSet\Control\Class\{4D36E972-E325-11CE-BFC1-08002BE10318}\%NICID%" /v "DriverDesc" 2^>nul') do (
  echo "%%i%%j" | findstr /i /c:"wireless" /c:"wi-fi" >nul &&call :zjwxNIC
)
goto :eof

::===================1.修改USB无线网卡===================
:UsbNIC
rem Pool中6个字符为一组，共20组，每组都是从Tmac中获取的真实MAC，第2位已改为2、6、A、E。
rem Pool中的MAC可以自行更换，但必须是6位为一组，程序会从Pool随机截一组做MAC前6位，下同。
set /a second=%time:~7,1%*6
set Pool=46066A1EF03E06234DA6F7D0DA0FB2AE9CE46E8D1716A5321A4146FA80968620AFAE853DD64710BEDD155AECE19E4A09CA56455A0B325AD6D726050F
set mac1=!Pool:~%second%,6!
rem 获取后6位随机mac
setlocal enabledelayedexpansion
set "svar=E33D42D32928A2E91E6CC751C29BD01D564CA4F3E382FDBBD46C01457014F
set "rvar="
set num=6
:loop1
set /a num-=1
set /a rand=%random%%%21
set "rvar=%rvar%!svar:~%rand%,1!"
if not %num%==0 goto loop1
set mac2=%rvar%
set Newmac1=%mac1%%mac2%
echo 在注册表【%NICID%】找到【USB无线网卡】，MAC随机修改为:%Newmac1%，出厂MAC已清理。
reg add "HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Control\Class\{4D36E972-E325-11CE-BFC1-08002bE10318}\%NICID%" /v "NetworkAddress" /t reg_sz /d %Newmac1% /f >nul 2>nul
goto :eof

::===================2.修改主机有线网卡===================
:zjyxNIC
rem 生成前6位真实MAC。
set /a second=%time:~7,1%*6
set Pool=46066A1EF03E06234DA6F7D0DA0FB2AE9CE46E8D1716A5321A4146FA80968620AFAE853DD64710BEDD155AECE19E4A09CA56455A0B325AD6D726050F
set mac1=!Pool:~%second%,6!
rem 生成后6位随机mac。
setlocal enabledelayedexpansion
set "svar=E33D42D32928A2E91E6CC751C29BD01D564CA4F3E382FDBBD46C01457014F
set "rvar="
set num=6
:loop2
set /a num-=1
set /a rand=%random%%%21
set "rvar=%rvar%!svar:~%rand%,1!"
if not %num%==0 goto loop2
set mac2=%rvar%
set Newmac=%mac1%%mac2%
echo 在注册表【%NICID%】找到【主机有线网卡】，MAC随机修改为:%Newmac%，出厂MAC已清理。
reg add "HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Control\Class\{4D36E972-E325-11CE-BFC1-08002bE10318}\%NICID%" /v "NetworkAddress" /t reg_sz /d %Newmac% /f >nul 2>nul
goto :eof

::===================3.修改主机无线网卡===================
:zjwxNIC
rem 生成前6位真实MAC。
set /a second=%time:~7,1%*6
set Pool=8620AFAE853DD64710BEDD155AECE19E4A09CA56455A0B325AD6D726050F46066A1EF03E06234DA6F7D0DA0FB2AE9CE46E8D1716A5321A4146FA8096
set mac1=!Pool:~%second%,6!
rem 生成后6位随机MAC。
setlocal enabledelayedexpansion
set "svar=E33D42D32928A2E91E6CC751C29BD01D564CA4F3E382FDBBD46C01457014F
set "rvar="
set num=6
:loop3
set /a num-=1
set /a rand=%random%%%21
set "rvar=%rvar%!svar:~%rand%,1!"
if not %num%==0 goto loop3
set mac2=%rvar%
set Newmac=%mac1%%mac2%
echo 在注册表【%NICID%】找到【主机无线网卡】，MAC随机修改为:%Newmac%，出厂MAC已清理。
reg add "HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Control\Class\{4D36E972-E325-11CE-BFC1-08002bE10318}\%NICID%" /v "NetworkAddress" /t reg_sz /d %Newmac% /f >nul 2>nul
goto :eof

::===================4.修改虚拟机虚拟网卡===================
:LanNIC
rem 生成后6位随机mac
setlocal enabledelayedexpansion
set "svar=E33D42D32928A2E91E6CC751C29BD01D564CA4F3E382FDBBD46C01457014F
set "rvar="
set num=6
:loop4
set /a num-=1
set /a rand=%random%%%21
set "rvar=%rvar%!svar:~%rand%,1!"
if not %num%==0 goto loop4
set mac2=%rvar%
echo 在注册表【%NICID%】找到【VM虚拟机网卡】，MAC随机修改为:000C29%mac2%，出厂MAC已清理。
reg add "HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Control\Class\{4D36E972-E325-11CE-BFC1-08002bE10318}\%NICID%" /v "NetworkAddress" /t reg_sz /d 000C29%mac2% /f >nul 2>nul
goto :eof

::===================5.修改主机VM虚拟网卡===================
:VM_NIC
rem 生成后6位随机mac
setlocal enabledelayedexpansion
set "svar=E33D42D32928A2E91E6CC751C29BD01D564CA4F3E382FDBBD46C01457014F
set "rvar="
set num=6
:loop5
set /a num-=1
set /a rand=%random%%%21
set "rvar=%rvar%!svar:~%rand%,1!"
if not %num%==0 goto loop5
set mac2=%rvar%
echo 在注册表【%NICID%】找到【主机VM虚拟网卡】，MAC随机修改为:005056%mac2%，出厂MAC已清理。
reg add "HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Control\Class\{4D36E972-E325-11CE-BFC1-08002bE10318}\%NICID%" /v "NetworkAddress" /t reg_sz /d 005056%mac2% /f >nul 2>nul
goto :eof

::===================6.修改主机VBox虚拟网卡===================
:VB_NIC
rem 生成后6位随机mac
setlocal enabledelayedexpansion
set "svar=E33D42D32928A2E91E6CC751C29BD01D564CA4F3E382FDBBD46C01457014F
set "rvar="
set num=6
:loop6
set /a num-=1
set /a rand=%random%%%21
set "rvar=%rvar%!svar:~%rand%,1!"
if not %num%==0 goto loop6
set mac2=%rvar%
echo 在注册表【%NICID%】找到【VB虚拟机网卡】，MAC随机修改为:0A0027%mac2%，出厂MAC已清理。
reg add "HKEY_LOCAL_MACHINE\SYSTEM\CurrentControlSet\Control\Class\{4D36E972-E325-11CE-BFC1-08002bE10318}\%NICID%" /v "NetworkAddress" /t reg_sz /d 0A0027%mac2% /f >nul 2>nul
goto :eof

:Adapter
echo  序号     MAC地址             网卡名称
echo  ------------------------------------------
setlocal enabledelayedexpansion &set m=0
for /f "tokens=2 delims=器" %%a in ('ipconfig /all 2^>nul ^|findstr /i "适配器"') do (
  set /a m+=1
  set adapter=%%a
  set adapter=!adapter:~0,-1!
  call :GetMac
)
endlocal
goto :eof

:GetMac
setlocal enabledelayedexpansion &set n=0
for /f "tokens=2 delims=:" %%b in ('ipconfig /all 2^>nul ^|findstr /i "物理地址"') do (
  set /a n+=1
  set mac=%%b
  if !m! == !n! echo  网卡!m!:  !mac!  !adapter!
)
endlocal
goto :eof

:: ######################修改网卡MAC地址 结束######################


:: -----修改计算机名 开始-----
:SetPCName
:: 获取当前计算机名
set pcName=%computername%
echo. &echo 正在修改计算机名……
ping -n 3 127.0.0.1 >nul

:: 随机获取一个新计算机名
set num_c=0
for /F "eol=; tokens=1" %%i in ('type %~dp0bin\计算机名称.ini') do (
	echo %%i | findstr /i ".*" >nul && (
		set "getPcname=%%i"
		set /a num_c+=1
		set "#c!num_c!=!getPcname!"
	)
)
set /a rand_c=%random%%%%num_c%+1
set "newPcName=!#c%rand_c%!"

:: 修改计算机名
reg add "HKEY_LOCAL_MACHINE\SYSTEM\ControlSet001\services\Tcpip\Parameters" /v "NV Hostname" /t REG_SZ /d "%newPcName%" /f >nul 2>nul
reg add "HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Windows\CurrentVersion\Group Policy\DataStore\Machine\0" /v "szName" /t REG_SZ /d "%newPcName%" /f >nul 2>nul
reg add "HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Windows\CurrentVersion\Group Policy\DataStore\Machine\0" /v "szTargetName" /t REG_SZ /d "%newPcName%" /f >nul 2>nul
reg add "HKEY_LOCAL_MACHINE\SYSTEM\ControlSet001\Control\ComputerName\ActiveComputerName" /v "ComputerName" /t REG_SZ /d "%newPcName%" /f >nul 2>nul
reg add "HKEY_LOCAL_MACHINE\SYSTEM\ControlSet001\Control\ComputerName\ComputerName" /v "ComputerName" /t REG_SZ /d "%newPcName%" /f >nul 2>nul
echo.
echo 计算机名已由 %pcName% 修改为 %newPcName%
ping -n 3 127.0.0.1 >nul
echo.
echo 修改计算机名结束！
goto :eof

:: -----修改计算机名 结束-----




:eof


:checkpwd
rem 校验密码变量（参数为变量名）：只允许大小写字母、数字和 . - _ @ # $ + =。
rem 返回 errorlevel 0 表示可用，1 表示含不支持的字符。
set %~1 > "%temp%\winbox_pwd_check.txt"
findstr /r /c:"^%~1=[A-Za-z0-9._@#$\+=-]*$" "%temp%\winbox_pwd_check.txt" >nul
if errorlevel 1 (
    del /f /q "%temp%\winbox_pwd_check.txt" >nul 2>&1
    exit /b 1
)
del /f /q "%temp%\winbox_pwd_check.txt" >nul 2>&1
exit /b 0

:checkconfirm
rem 校验确认输入（参数为变量名）：只允许空、Y、y、N、n。
rem 返回 errorlevel 0 表示可用，1 表示含其他字符。
set %~1 > "%temp%\winbox_confirm_check.txt"
findstr /r /c:"^%~1=[YyNn]*$" "%temp%\winbox_confirm_check.txt" >nul
if errorlevel 1 (
    del /f /q "%temp%\winbox_confirm_check.txt" >nul 2>&1
    exit /b 1
)
del /f /q "%temp%\winbox_confirm_check.txt" >nul 2>&1
exit /b 0
