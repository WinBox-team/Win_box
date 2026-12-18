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
    # 重命名一个本地账户并返回可回滚状态；恢复不完整时标记异常，供外层统一提示。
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
    $state = @{ Sid = $Sid; OldName = $oldName; SyncAutoLogon = $syncAutoLogon; AutoName = $autoName }
    try {
        Rename-LocalUser -SID $sidObject -NewName $NewName
        if ((Get-LocalUser -SID $sidObject).Name -cne $NewName) { throw '重命名后的名称核实失败。' }
        if ($syncAutoLogon) {
            # 只同步已有自动登录的用户名，不读取或更改密码、自动登录开关。
            [Microsoft.Win32.Registry]::SetValue($winlogonKey, 'DefaultUserName', $NewName)
        }
    } catch {
        $reason = $_.Exception.Message
        try {
            Undo-OneRename $state
        } catch {
            $failure = New-Object System.InvalidOperationException(
                '修改失败且未能完整恢复，请手动检查本地账户名称和自动登录设置。原因：' + $reason + '；恢复原因：' + $_.Exception.Message)
            $failure.Data['RestoreFailed'] = $true
            throw $failure
        }
        throw ('修改未完成，已核实原用户名和相关自动登录用户名已恢复。原因：' + $reason)
    }
    Write-Host ('用户名已从 ' + $oldName + ' 改为 ' + $NewName + '。') -ForegroundColor Green
    return $state
}

function Undo-OneRename {
    # 分别恢复并读回核实名称与自动登录用户名；一项失败不阻止另一项恢复。
    param($State)
    $sidObject = New-Object Security.Principal.SecurityIdentifier($State.Sid)
    $restoreErrors = @()
    try {
        if ((Get-LocalUser -SID $sidObject -ErrorAction Stop).Name -cne $State.OldName) {
            Rename-LocalUser -SID $sidObject -NewName $State.OldName -ErrorAction Stop
        }
        if ((Get-LocalUser -SID $sidObject -ErrorAction Stop).Name -cne $State.OldName) {
            throw '恢复后的本地账户名称核实失败。'
        }
    } catch { $restoreErrors += $_.Exception.Message }
    if ($State.SyncAutoLogon) {
        $winlogonKey = 'HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Winlogon'
        try {
            [Microsoft.Win32.Registry]::SetValue($winlogonKey, 'DefaultUserName', $State.AutoName)
            if ([Microsoft.Win32.Registry]::GetValue($winlogonKey, 'DefaultUserName', '') -cne $State.AutoName) {
                throw '恢复后的自动登录用户名核实失败。'
            }
        } catch { $restoreErrors += $_.Exception.Message }
    }
    if ($restoreErrors.Count -gt 0) { throw ($restoreErrors -join '；') }
}

function Invoke-RenamePair {
    # 只执行已选择的账户；后续账户失败时回滚已完成项，汇总真实恢复结果。
    param([string]$AdminSid, [string]$AdminNew, [string]$StandardSid, [string]$StandardNew)
    $done = @()
    if (-not ($AdminSid -or $StandardSid)) { throw '没有选择要修改的账户。' }
    if (($AdminSid -and -not $AdminNew) -or ($StandardSid -and -not $StandardNew)) {
        throw '传入的新用户名无效，请重新打开。'
    }
    if ($AdminSid -and $StandardSid -and $AdminSid -eq $StandardSid) {
        throw '管理员账户和标准账户不能是同一个，请重新打开。'
    }
    try {
        if ($AdminSid) { $done += (Invoke-OneRename $AdminSid $AdminNew) }
        if ($StandardSid) { $done += (Invoke-OneRename $StandardSid $StandardNew) }
    } catch {
        $reason = $_.Exception.Message
        $restoreFailed = [bool]$_.Exception.Data['RestoreFailed']
        $restoreErrors = @()
        for ($index = $done.Count - 1; $index -ge 0; $index--) {
            try { Undo-OneRename $done[$index] } catch {
                $restoreFailed = $true
                $restoreErrors += $_.Exception.Message
            }
        }
        if ($restoreFailed) {
            throw ('修改失败且未能完整恢复，请手动检查本地账户名称和自动登录设置。原因：' + $reason + '；恢复详情：' + ($restoreErrors -join '；'))
        }
        if ($done.Count -eq 0) { throw $reason }
        throw ('修改未完成，已核实先前修改的账户名和相关自动登录用户名已恢复。原因：' + $reason)
    }
    Write-Host ''
    Write-Host ('已完成 ' + $done.Count + ' 个账户的用户名修改。') -ForegroundColor Green
    Write-Host '账户身份和用户文件夹路径未变。请保存工作后注销并重新登录。'
}

function Invoke-UserRename {
    # 提权子进程按实际选择接收一组或两组账户参数，不再重复询问。
    if ($AdminSid -or $StandardSid -or $AdminNewName -or $StandardNewName) {
        $adminNew = ''
        $standardNew = ''
        foreach ($item in @(@{ Sid = $AdminSid; Name = $AdminNewName }, @{ Sid = $StandardSid; Name = $StandardNewName })) {
            if (-not ($item.Sid -or $item.Name)) { continue }
            if ($item.Sid -notmatch '^S-1-5-21-(\d+-){3}\d+$' -or -not $item.Name) {
                throw '传入的账户身份或新用户名无效，请重新打开。'
            }
            try {
                $decoded = [Text.Encoding]::Unicode.GetString([Convert]::FromBase64String($item.Name))
            } catch {
                throw '传入的新用户名无效，请重新打开。'
            }
            if ($item.Sid -eq $AdminSid) { $adminNew = $decoded } else { $standardNew = $decoded }
        }
        Invoke-RenamePair $AdminSid $adminNew $StandardSid $standardNew
        return
    }

    if (-not (Get-Command Rename-LocalUser -ErrorAction SilentlyContinue)) {
        throw '当前系统缺少本地账户管理组件，需要 Windows 10/11 的 64 位 Windows PowerShell。'
    }
    $accounts = Get-RenamableAccounts
    if ($accounts.Admin.Count -eq 0 -and $accounts.Standard.Count -eq 0) {
        throw '这台电脑上没有启用中的本地账户，无法修改。'
    }
    Write-Host ''
    Write-Host ('当前管理员帐户是：' + (($accounts.Admin | ForEach-Object { $_.Name }) -join '、'))
    Write-Host ('标准帐户是：' + (($accounts.Standard | ForEach-Object { $_.Name }) -join '、'))
    $renameAdmin = $accounts.Admin.Count -gt 0
    $renameStandard = $accounts.Standard.Count -gt 0
    if ($renameAdmin -and $renameStandard) {
        while ($true) {
            $scope = Read-Host '选择修改范围：[1] 仅管理员 [2] 仅标准账户 [3] 两类都改（回车默认 3，Q 退出）'
            if ($scope -eq 'Q') { return }
            if ($scope -in @('', '1', '2', '3')) { break }
            Write-Host '选项无效，请重新输入。' -ForegroundColor Yellow
        }
        $renameAdmin = $scope -ne '2'
        $renameStandard = $scope -ne '1'
    }
    $allNames = @(Get-LocalUser | Select-Object -ExpandProperty Name)
    $adminId = ''
    $standardId = ''
    $adminNew = ''
    $standardNew = ''
    $changes = @()
    if ($renameAdmin) {
        $account = Select-OneAccount $accounts.Admin '管理员'
        if (-not $account) { return }
        $adminId = $account.SID.Value
        $adminNew = Read-NewAccountName '管理员' $allNames
        if (-not $adminNew) { return }
        $changes += ('管理员 [' + $account.Name + '] 改为 [' + $adminNew + ']')
    }
    if ($renameStandard) {
        $account = Select-OneAccount $accounts.Standard '标准'
        if (-not $account) { return }
        $standardId = $account.SID.Value
        $standardNew = Read-NewAccountName '标准' ($allNames + $adminNew)
        if (-not $standardNew) { return }
        $changes += ('标准账户 [' + $account.Name + '] 改为 [' + $standardNew + ']')
    }
    while ($true) {
        $answer = Read-Host ('确认把' + ($changes -join '，') + '？输入 Y 或 y 确认，输入 N 或 n 撤回')
        if ($answer -in @('Y', 'y')) { break }
        if ($answer -in @('N', 'n')) {
            Write-Host '已撤回，用户名没有修改。'
            return
        }
        Write-Host '输入无效，请输入 Y/y 确认或 N/n 撤回。' -ForegroundColor Yellow
    }

    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = New-Object Security.Principal.WindowsPrincipal($identity)
    $isAdmin = $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    $needsNative = [Environment]::Is64BitOperatingSystem -and -not [Environment]::Is64BitProcess
    if ($isAdmin -and -not $needsNative) {
        Invoke-RenamePair $adminId $adminNew $standardId $standardNew
        return
    }
    $nativePowerShell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    if ($needsNative) {
        $nativePowerShell = Join-Path $env:SystemRoot 'Sysnative\WindowsPowerShell\v1.0\powershell.exe'
    }
    $arguments = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', ('"{0}"' -f $PSCommandPath))
    if ($adminId) {
        $arguments += @('-AdminSid', $adminId, '-AdminNewName', [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($adminNew)))
    }
    if ($standardId) {
        $arguments += @('-StandardSid', $standardId, '-StandardNewName', [Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($standardNew)))
    }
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
