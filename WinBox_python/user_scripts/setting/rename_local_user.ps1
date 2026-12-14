param([string]$AdminSid = '', [string]$StandardSid = '', [string]$AdminNewName = '', [string]$StandardNewName = '')

$ErrorActionPreference = 'Stop'
$script:Delegated = $false
$Host.UI.RawUI.WindowTitle = '更改用户名'

function Test-LocalUserName {
    param([string]$Name, [string[]]$ExistingNames = @())
    if ([string]::IsNullOrWhiteSpace($Name) -or $Name.Length -gt 20) { return $false }
    if ($Name -ne $Name.Trim() -or $Name.EndsWith('.') -or $Name -match '^\.+$') { return $false }
    if ($Name -match '["/\\\[\]:;|=,+*?<>@\p{C}]') { return $false }
    return $ExistingNames -notcontains $Name
}

function Get-NameSuggestion {
    param([string[]]$ExistingNames)
    $listPath = Join-Path $PSScriptRoot 'bin\计算机名称.ini'
    $names = @()
    if (Test-Path -LiteralPath $listPath -PathType Leaf) {
        $names = @([IO.File]::ReadAllLines($listPath, [Text.Encoding]::GetEncoding(936)) |
            ForEach-Object { $_.Trim() } |
            Where-Object { -not $_.StartsWith(';') -and (Test-LocalUserName $_ $ExistingNames) } |
            Select-Object -Unique)
    }
    if ($names.Count -gt 0) { return Get-Random -InputObject $names }
    for ($attempt = 0; $attempt -lt 10; $attempt++) {
        $candidate = 'User' + (Get-Random -Minimum 10000 -Maximum 99999)
        if (Test-LocalUserName $candidate $ExistingNames) { return $candidate }
    }
    throw '没有可用的新用户名，请检查预置名称列表。'
}

function Get-RenamableAccounts {
    # 按管理员/标准分组返回启用中的本地账户；微软账户、域账户和已禁用账户不在修改范围。
    $adminGroup = Get-LocalGroup | Where-Object { $_.SID.Value -eq 'S-1-5-32-544' }
    if (-not $adminGroup) {
        throw '无法识别本机管理员组，请确认这是正常的 Windows 10/11 系统。'
    }
    try {
        $adminSids = @(Get-LocalGroupMember -SID $adminGroup.SID -ErrorAction Stop | ForEach-Object { $_.SID.Value })
    } catch {
        throw ('无法读取本机管理员账户列表，请以管理员身份重新打开。原因：' + $_.Exception.Message)
    }
    $admin = @()
    $standard = @()
    foreach ($user in @(Get-LocalUser | Where-Object { $_.Enabled -and $_.PrincipalSource -eq 'Local' })) {
        if ($adminSids -contains $user.SID.Value) { $admin += $user } else { $standard += $user }
    }
    return @{ Admin = $admin; Standard = $standard }
}

function Select-OneAccount {
    # 同类账户只有一个时直接返回；多个时让用户按编号选择，避免改错账户。
    param([object[]]$Accounts, [string]$Kind)
    if ($Accounts.Count -eq 1) { return $Accounts[0] }
    Write-Host ('检测到多个' + $Kind + '账户：')
    for ($index = 0; $index -lt $Accounts.Count; $index++) {
        Write-Host ('  [' + ($index + 1) + '] ' + $Accounts[$index].Name)
    }
    while ($true) {
        $choice = Read-Host ('请输入要修改的' + $Kind + '账户编号（输入 Q 退出）')
        if ($choice -eq 'Q') { return $null }
        $number = 0
        if ([int]::TryParse($choice, [ref]$number) -and $number -ge 1 -and $number -le $Accounts.Count) {
            return $Accounts[$number - 1]
        }
        Write-Host '编号无效，请重新输入。' -ForegroundColor Yellow
    }
}

function Read-NewAccountName {
    # 读取一个合法的新名称；回车使用推荐名称，Q 退出，非法名称重问而不中断。
    param([string]$Kind, [string[]]$ExistingNames)
    while ($true) {
        $suggestion = Get-NameSuggestion $ExistingNames
        Write-Host ('推荐的' + $Kind + '新名称：' + $suggestion) -ForegroundColor Green
        $name = Read-Host ('请输入新的' + $Kind + '帐户名（直接回车使用推荐名称，输入 Q 退出）')
        if ($name -eq 'Q') { return $null }
        if ([string]::IsNullOrWhiteSpace($name)) { $name = $suggestion }
        if (Test-LocalUserName $name $ExistingNames) { return $name }
        Write-Host '新用户名不可用：请使用 1 至 20 个字符，避开特殊符号、首尾空格、末尾句点和已存在的账户名。' -ForegroundColor Yellow
    }
}

function Invoke-OneRename {
    # 重命名一个本地账户并返回可回滚状态；失败时先自行回滚本次修改，再抛出原因。
    param([string]$Sid, [string]$NewName)
    $sidObject = New-Object Security.Principal.SecurityIdentifier($Sid)
    $user = Get-LocalUser -SID $sidObject -ErrorAction Stop
    if ([string]$user.PrincipalSource -ne 'Local') {
        throw ('账户 [' + $user.Name + '] 不是本地账户。Microsoft 账户或域账户请通过相应账户管理页面修改。')
    }
    $oldName = $user.Name
    $existing = @(Get-LocalUser | Select-Object -ExpandProperty Name)
    if (-not (Test-LocalUserName $NewName $existing)) {
        throw ('新用户名不可用：' + $NewName + '。请使用 1 至 20 个字符，避开特殊符号、首尾空格、末尾句点和已存在的账户名。')
    }
    $winlogonKey = 'HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon'
    $autoEnabled = [Microsoft.Win32.Registry]::GetValue($winlogonKey, 'AutoAdminLogon', '')
    $autoName = [Microsoft.Win32.Registry]::GetValue($winlogonKey, 'DefaultUserName', '')
    $syncAutoLogon = ($autoEnabled -eq '1' -and $autoName -eq $oldName)
    $renamed = $false
    try {
        Rename-LocalUser -SID $sidObject -NewName $NewName
        $renamed = $true
        if ((Get-LocalUser -SID $sidObject).Name -cne $NewName) { throw '重命名后的名称核实失败。' }
        if ($syncAutoLogon) {
            # 只同步已有自动登录的用户名，不读取或更改密码、自动登录开关。
            [Microsoft.Win32.Registry]::SetValue($winlogonKey, 'DefaultUserName', $NewName)
        }
    } catch {
        $reason = $_.Exception.Message
        if ($renamed) {
            try {
                Rename-LocalUser -SID $sidObject -NewName $oldName
                if ($syncAutoLogon) { [Microsoft.Win32.Registry]::SetValue($winlogonKey, 'DefaultUserName', $autoName) }
            } catch {
                throw ('修改失败且未能完整恢复，请检查本地账户名称和自动登录设置。原因：' + $reason)
            }
            throw ('修改未完成，已恢复原用户名。原因：' + $reason)
        }
        throw ('Windows 拒绝修改用户名。原因：' + $reason)
    }
    Write-Host ('用户名已从 ' + $oldName + ' 改为 ' + $NewName + '。') -ForegroundColor Green
    return @{ Sid = $Sid; OldName = $oldName; SyncAutoLogon = $syncAutoLogon; AutoName = $autoName }
}

function Undo-OneRename {
    # 按 Invoke-OneRename 返回的状态恢复旧名称和自动登录用户名。
    param($State)
    $sidObject = New-Object Security.Principal.SecurityIdentifier($State.Sid)
    Rename-LocalUser -SID $sidObject -NewName $State.OldName
    if ($State.SyncAutoLogon) {
        $winlogonKey = 'HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon'
        [Microsoft.Win32.Registry]::SetValue($winlogonKey, 'DefaultUserName', $State.AutoName)
    }
}

function Invoke-RenamePair {
    # 依次修改管理员和标准账户；第二个失败时回滚第一个，避免只改一半。
    param([string]$AdminSid, [string]$AdminNew, [string]$StandardSid, [string]$StandardNew)
    $done = @()
    try {
        $done += (Invoke-OneRename $AdminSid $AdminNew)
        $done += (Invoke-OneRename $StandardSid $StandardNew)
    } catch {
        $reason = $_.Exception.Message
        $restoreFailed = $false
        for ($index = $done.Count - 1; $index -ge 0; $index--) {
            try { Undo-OneRename $done[$index] } catch { $restoreFailed = $true }
        }
        if ($restoreFailed) {
            throw ('修改失败且未能完整恢复，请检查本地账户名称和自动登录设置。原因：' + $reason)
        }
        throw ('修改未完成，已恢复原用户名。原因：' + $reason)
    }
    Write-Host ''
    Write-Host '两个账户的用户名都已修改完成。' -ForegroundColor Green
    Write-Host '账户身份和用户文件夹路径未变。请保存工作后注销并重新登录。'
}

function Invoke-UserRename {
    # 提权后的子进程带齐两个账户的 SID 和新名称，只执行修改，不再重复询问。
    if ($AdminSid -and $StandardSid -and $AdminNewName -and $StandardNewName) {
        if ($AdminSid -notmatch '^S-1-5-21-(\d+-){3}\d+$' -or $StandardSid -notmatch '^S-1-5-21-(\d+-){3}\d+$') {
            throw '传入的账户身份无效，请重新打开。'
        }
        try {
            $adminNew = [Text.Encoding]::Unicode.GetString([Convert]::FromBase64String($AdminNewName))
            $standardNew = [Text.Encoding]::Unicode.GetString([Convert]::FromBase64String($StandardNewName))
        } catch {
            throw '传入的新用户名无效，请重新打开。'
        }
        Invoke-RenamePair $AdminSid $adminNew $StandardSid $standardNew
        return
    }

    if (-not (Get-Command Rename-LocalUser -ErrorAction SilentlyContinue)) {
        throw '当前系统缺少本地账户管理组件，需要 Windows 10/11 的 64 位 Windows PowerShell。'
    }
    $accounts = Get-RenamableAccounts
    if ($accounts.Admin.Count -eq 0) { throw '这台电脑上没有启用中的本地管理员账户，无法修改。' }
    if ($accounts.Standard.Count -eq 0) { throw '这台电脑上没有启用中的本地标准账户，无法修改。' }
    Write-Host ''
    Write-Host ('当前管理员帐户是：' + (($accounts.Admin | ForEach-Object { $_.Name }) -join '、'))
    Write-Host ('标准帐户是：' + (($accounts.Standard | ForEach-Object { $_.Name }) -join '、'))
    $adminAccount = Select-OneAccount $accounts.Admin '管理员'
    if (-not $adminAccount) { return }
    $standardAccount = Select-OneAccount $accounts.Standard '标准'
    if (-not $standardAccount) { return }
    if ($adminAccount.SID.Value -eq $standardAccount.SID.Value) {
        throw '管理员账户和标准账户不能是同一个，请重新打开。'
    }
    $allNames = @(Get-LocalUser | Select-Object -ExpandProperty Name)
    $adminNew = Read-NewAccountName '管理员' $allNames
    if (-not $adminNew) { return }
    $standardNew = Read-NewAccountName '标准' ($allNames + $adminNew)
    if (-not $standardNew) { return }
    $answer = Read-Host ('确认把管理员 [' + $adminAccount.Name + '] 改为 [' + $adminNew + ']，标准帐户 [' + $standardAccount.Name + '] 改为 [' + $standardNew + ']？输入 Y 或 y 确认')
    if ($answer -notin @('Y', 'y')) {
        Write-Host '已取消，用户名没有修改。'
        return
    }

    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    $isAdmin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    $needsNative = [Environment]::Is64BitOperatingSystem -and -not [Environment]::Is64BitProcess
    if ($isAdmin -and -not $needsNative) {
        Invoke-RenamePair $adminAccount.SID.Value $adminNew $standardAccount.SID.Value $standardNew
        return
    }
    $nativePowerShell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    if ($needsNative) {
        $nativePowerShell = Join-Path $env:SystemRoot 'Sysnative\WindowsPowerShell\v1.0\powershell.exe'
    }
    $adminNewB64 = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($adminNew))
    $standardNewB64 = [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($standardNew))
    $arguments = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
        ('"{0}"' -f $PSCommandPath), '-AdminSid', $adminAccount.SID.Value,
        '-StandardSid', $standardAccount.SID.Value,
        '-AdminNewName', $adminNewB64, '-StandardNewName', $standardNewB64)
    try {
        $launch = @{ FilePath = $nativePowerShell; ArgumentList = $arguments }
        if (-not $isAdmin) { $launch.Verb = 'RunAs' }
        Start-Process @launch
        $script:Delegated = $true
    } catch {
        throw '未获得管理员授权，用户名没有修改。'
    }
}

try {
    Invoke-UserRename
} catch {
    Write-Host ('修改未完成：' + $_.Exception.Message) -ForegroundColor Red
}
if (-not $script:Delegated -and $Host.Name -eq 'ConsoleHost') {
    [void](Read-Host '按回车关闭')
}
