# setup-gateway.ps1
#
# SEC-03 INC-2: Pure 7-bit ASCII PowerShell 5.1 One-Click Setup Entry Point.
# Standard launch:
#   powershell.exe -NoProfile -ExecutionPolicy Bypass -File <repo>\setup-gateway.ps1 [args]
#
# Invariants:
# - Pure 7-bit ASCII source (no BOM, no non-ASCII bytes, no hex char-code concatenation).
# - Traditional Chinese UI strings loaded from UTF-8 no-BOM runtime/channel-gateway/setup.zh-TW.json.
# - TD-208/NB2: Zero secret CLI parameters; BOTH remaining and bound string args are scanned with
#   unanchored secret-shape regexes BEFORE loading i18n or launching Node.
# - TD-209/B1/NB4: Invoke-SetupCli uses bounded WriteAsync/FlushAsync/WaitForExit(TimeoutMs) with
#   single-owner taskkill /T /F; rotate actions require TimeoutMs >= 150000 ms and credential-write
#   timeouts report state=UNKNOWN with RUN_STATUS_BEFORE_RETRY.
# - Secret bytes travel via StandardInput.BaseStream only (no UTF-8 BOM; Console InputEncoding guarded).
# - SecureString converted to UTF-8 bytes directly via BSTR Int16 reads (zero managed secret strings).
# - Console OutputEncoding and InputEncoding restored in finally; interactive mode preserves code page.
# - Clipboard clearing is opt-in only; optional WinRT history clear uses separate consent and always
#   reports historyCleared=false with CLIPBOARD_HISTORY_MANUAL_CHECK_REQUIRED.

[CmdletBinding(PositionalBinding = $false)]
param(
    [Parameter(Position = 0)]
    [ValidateSet('menu', 'status', 'init', 'set-token', 'rotate-token', 'remove-token', 'ensure-hmac', 'rotate-hmac', 'write-launcher', 'clear-clipboard')]
    [string]$Action = 'menu',

    [string]$ConfigPath = '',
    [string]$AccountId = '',
    [string]$AccountLabel = '',

    [ValidateSet('', 'desktop', 'local', 'custom')]
    [string]$ArchiveRootChoice = '',

    [string]$CustomArchiveRoot = '',
    [string]$LauncherPath = '',
    [string]$I18nPath = '',

    [switch]$NoCreateDirs,
    [switch]$EnsureHmac,
    [switch]$ReadSecretFromStdin,
    [switch]$ClearClipboard,
    [switch]$ClearClipboardHistory,
    [switch]$JsonOutput,

    [int]$TimeoutMs = 240000,

    [Parameter(ValueFromRemainingArguments = $true)]
    [object[]]$RemainingArgs
)

$ErrorActionPreference = 'Stop'

$script:MaxStdinSecretBytes = 5122
$script:MinTimeoutMs = 1000
$script:MaxTimeoutMs = 600000
$script:MinRotateTimeoutMs = 150000
$script:SecretFlagRe = [System.Text.RegularExpressions.Regex]::new(
    '^(?:token|secret|value|hmac|bot-token|bottoken|password|api-key|apikey)$',
    [System.Text.RegularExpressions.RegexOptions]::IgnoreCase
)
$script:SecretShapePatterns = @(
    [System.Text.RegularExpressions.Regex]::new('ntn_[A-Za-z0-9_-]{10,}'),
    [System.Text.RegularExpressions.Regex]::new('secret_[A-Za-z0-9_-]{10,}'),
    [System.Text.RegularExpressions.Regex]::new('gh[pousr]_[A-Za-z0-9_]{10,}'),
    [System.Text.RegularExpressions.Regex]::new('github_pat_[A-Za-z0-9_]{10,}'),
    [System.Text.RegularExpressions.Regex]::new('\d{5,}:[A-Za-z0-9_-]{20,}')
)
$script:ClipboardReminderCode = 'CLIPBOARD_HISTORY_MANUAL_CHECK_REQUIRED'
$script:ExitCode = 1

$script:OrigOutEnc = $null
$script:OrigInEnc = $null
$script:ChangedOutEnc = $false
$script:ChangedInEnc = $false
$script:IsOutputRedirected = $false

try { $script:IsOutputRedirected = [Console]::IsOutputRedirected } catch { $script:IsOutputRedirected = $false }
try { $script:OrigOutEnc = [Console]::OutputEncoding } catch { $script:OrigOutEnc = $null }
try { $script:OrigInEnc = [Console]::InputEncoding } catch { $script:OrigInEnc = $null }

function Write-JsonLine([hashtable]$Payload, [bool]$IsError) {
    $js = [System.Web.Script.Serialization.JavaScriptSerializer]::new()
    $line = $js.Serialize($Payload)
    if ($IsError) {
        [Console]::Error.WriteLine($line)
    } else {
        [Console]::Out.WriteLine($line)
    }
}

function Write-FallbackJsonError([string]$Code, [string]$Guidance, [string]$Stage) {
    $extra = ''
    if (-not [string]::IsNullOrEmpty($Guidance)) {
        $extra = $extra + ',"guidance":"' + $Guidance + '"'
    }
    if (-not [string]::IsNullOrEmpty($Stage)) {
        $extra = $extra + ',"stage":"' + $Stage + '"'
    }
    [Console]::Error.WriteLine('{"ok":false,"code":"' + $Code + '"' + $extra + '}')
}

function Test-ValueHasSecretShape([string]$Val) {
    if ([string]::IsNullOrEmpty($Val)) {
        return $false
    }
    foreach ($rx in $script:SecretShapePatterns) {
        if ($rx.IsMatch($Val)) {
            return $true
        }
    }
    return $false
}

function Test-RemainingArgsForbidden([object[]]$ArgsList) {
    if ($null -eq $ArgsList -or $ArgsList.Count -le 0) {
        return $null
    }
    foreach ($item in $ArgsList) {
        $raw = ''
        if ($null -ne $item) {
            $raw = [string]$item
        }
        if (Test-ValueHasSecretShape $raw) {
            return 'SECRET_IN_ARGV_FORBIDDEN'
        }
        $trimmed = $raw.TrimStart('-')
        if ($trimmed.Length -gt 0 -and $raw.StartsWith('-')) {
            $nameOnly = $trimmed
            $eqIdx = $nameOnly.IndexOf('=')
            if ($eqIdx -ge 0) {
                $nameOnly = $nameOnly.Substring(0, $eqIdx)
            }
            $colonIdx = $nameOnly.IndexOf(':')
            if ($colonIdx -ge 0) {
                $nameOnly = $nameOnly.Substring(0, $colonIdx)
            }
            if ($script:SecretFlagRe.IsMatch($nameOnly)) {
                return 'SECRET_IN_ARGV_FORBIDDEN'
            }
        }
    }
    return 'UNKNOWN_ARGUMENT'
}

function Test-BoundArgsForbidden([string[]]$BoundValues) {
    if ($null -eq $BoundValues -or $BoundValues.Count -le 0) {
        return $null
    }
    foreach ($val in $BoundValues) {
        if (Test-ValueHasSecretShape $val) {
            return 'SECRET_IN_ARGV_FORBIDDEN'
        }
    }
    return $null
}

function Load-I18nCatalog([string]$PathToFile) {
    if ([string]::IsNullOrWhiteSpace($PathToFile) -or -not [System.IO.File]::Exists($PathToFile)) {
        throw 'I18N_FILE_MISSING'
    }
    $rawBytes = [System.IO.File]::ReadAllBytes($PathToFile)
    if ($rawBytes.Length -ge 3 -and $rawBytes[0] -eq 0xEF -and $rawBytes[1] -eq 0xBB -and $rawBytes[2] -eq 0xBF) {
        throw 'I18N_BOM_FORBIDDEN'
    }
    $strictUtf8 = [System.Text.UTF8Encoding]::new($false, $true)
    $text = $strictUtf8.GetString($rawBytes)
    Add-Type -AssemblyName System.Web.Extensions
    $serializer = [System.Web.Script.Serialization.JavaScriptSerializer]::new()
    $dict = $serializer.DeserializeObject($text)
    if ($null -eq $dict -or -not ($dict -is [System.Collections.IDictionary])) {
        throw 'I18N_INVALID_ROOT'
    }
    return $dict
}

function Get-UiText([System.Collections.IDictionary]$Catalog, [string]$Key, [string]$Fallback) {
    if ($null -ne $Catalog -and $Catalog.Contains($Key) -and $null -ne $Catalog[$Key]) {
        return [string]$Catalog[$Key]
    }
    return $Fallback
}

function Quote-WinArg([string]$Arg) {
    if ($null -eq $Arg) { return '""' }
    if ($Arg.Length -eq 0) { return '""' }
    if ($Arg -notmatch '[\s"]') { return $Arg }
    $sb = [System.Text.StringBuilder]::new()
    [void]$sb.Append('"')
    $bs = 0
    for ($i = 0; $i -lt $Arg.Length; $i++) {
        $ch = $Arg[$i]
        if ($ch -eq '\') {
            $bs++
        } elseif ($ch -eq '"') {
            [void]$sb.Append('\', $bs * 2 + 1)
            [void]$sb.Append('"')
            $bs = 0
        } else {
            if ($bs -gt 0) {
                [void]$sb.Append('\', $bs)
                $bs = 0
            }
            [void]$sb.Append($ch)
        }
    }
    if ($bs -gt 0) {
        [void]$sb.Append('\', $bs * 2)
    }
    [void]$sb.Append('"')
    return $sb.ToString()
}

function Convert-SecureStringToUtf8Bytes([System.Security.SecureString]$Sec) {
    if ($null -eq $Sec -or $Sec.Length -le 0) {
        throw 'SECRET_ENCODING_INVALID'
    }
    $bstr = [IntPtr]::Zero
    $chars = New-Object char[] $Sec.Length
    try {
        $bstr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($Sec)
        for ($i = 0; $i -lt $Sec.Length; $i++) {
            $codeUnit = [System.Runtime.InteropServices.Marshal]::ReadInt16($bstr, $i * 2) -band 0xFFFF
            $chars[$i] = [char]$codeUnit
        }
        $utf8Strict = [System.Text.UTF8Encoding]::new($false, $true)
        $bytes = $utf8Strict.GetBytes($chars)
        return ,$bytes
    } finally {
        if ($bstr -ne [IntPtr]::Zero) {
            [System.Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
        }
        if ($null -ne $chars -and $chars.Length -gt 0) {
            [Array]::Clear($chars, 0, $chars.Length)
        }
    }
}

function Read-BoundedRawSecretFromStdin([int]$MaxBytes) {
    $stdIn = [Console]::OpenStandardInput()
    $buf = New-Object byte[] ($MaxBytes + 1)
    $total = 0
    try {
        while ($true) {
            $remaining = $buf.Length - $total
            if ($remaining -le 0) {
                return @{ ok = $false; code = 'SECRET_ENCODING_INVALID'; bytes = $null }
            }
            $n = $stdIn.Read($buf, $total, $remaining)
            if ($n -le 0) { break }
            $total += $n
            if ($total -gt $MaxBytes) {
                return @{ ok = $false; code = 'SECRET_ENCODING_INVALID'; bytes = $null }
            }
        }
        if ($total -le 0) {
            return @{ ok = $false; code = 'SECRET_ENCODING_INVALID'; bytes = $null }
        }
        if ($total -ge 3 -and $buf[0] -eq 0xEF -and $buf[1] -eq 0xBB -and $buf[2] -eq 0xBF) {
            return @{ ok = $false; code = 'SECRET_ENCODING_INVALID'; bytes = $null }
        }
        $out = New-Object byte[] $total
        [Array]::Copy($buf, 0, $out, 0, $total)
        return @{ ok = $true; code = ''; bytes = $out }
    } finally {
        if ($null -ne $buf -and $buf.Length -gt 0) {
            [Array]::Clear($buf, 0, $buf.Length)
        }
    }
}

function Invoke-Win32ClearClipboard {
    try {
        $typeName = 'HHAI.Setup.Win32ClipboardBridge'
        $existing = [System.AppDomain]::CurrentDomain.GetAssemblies() |
            ForEach-Object { $_.GetType($typeName, $false) } |
            Where-Object { $null -ne $_ } |
            Select-Object -First 1
        if ($null -eq $existing) {
            $asmName = [System.Reflection.AssemblyName]::new('HHAI.Setup.Win32ClipboardAsm')
            $asmBuilder = [System.Reflection.Emit.AssemblyBuilder]::DefineDynamicAssembly(
                $asmName, [System.Reflection.Emit.AssemblyBuilderAccess]::Run
            )
            $modBuilder = $asmBuilder.DefineDynamicModule('Win32ClipboardMod')
            $tb = $modBuilder.DefineType(
                $typeName,
                [System.Reflection.TypeAttributes]'Public, Abstract, Sealed, BeforeFieldInit'
            )
            $dllCtor = [System.Runtime.InteropServices.DllImportAttribute].GetConstructor(@([string]))
            $setErrField = [System.Runtime.InteropServices.DllImportAttribute].GetField('SetLastError')
            $ccField = [System.Runtime.InteropServices.DllImportAttribute].GetField('CallingConvention')
            $mAttr = [System.Reflection.MethodAttributes]'Public, Static, PinvokeImpl'

            foreach ($def in @(
                @{ name = 'OpenClipboard'; ret = [bool]; parms = @([IntPtr]) },
                @{ name = 'EmptyClipboard'; ret = [bool]; parms = @() },
                @{ name = 'CloseClipboard'; ret = [bool]; parms = @() }
            )) {
                $mb = $tb.DefineMethod($def.name, $mAttr, $def.ret, $def.parms)
                $cab = [System.Reflection.Emit.CustomAttributeBuilder]::new(
                    $dllCtor, @('user32.dll'), @($setErrField, $ccField),
                    @($true, [System.Runtime.InteropServices.CallingConvention]::Winapi)
                )
                $mb.SetCustomAttribute($cab)
            }
            $existing = $tb.CreateType()
        }
        $opened = $existing::OpenClipboard([IntPtr]::Zero)
        if (-not $opened) {
            return $false
        }
        try {
            return [bool]$existing::EmptyClipboard()
        } finally {
            [void]$existing::CloseClipboard()
        }
    } catch {
        return $false
    }
}

function Invoke-WinRtClearClipboardHistory {
    try {
        $clipType = [Windows.ApplicationModel.DataTransfer.Clipboard, Windows.ApplicationModel.DataTransfer, ContentType = WindowsRuntime]
        if ($null -eq $clipType) {
            return 'UNAVAILABLE'
        }
        $method = $clipType.GetMethod('ClearHistory')
        if ($null -eq $method) {
            return 'UNAVAILABLE'
        }
        $res = $method.Invoke($null, $null)
        if ($res -eq $true) {
            return 'true'
        }
        return 'false'
    } catch {
        return 'UNAVAILABLE'
    }
}

function Invoke-ClipboardConsentFlow([bool]$DoClearCurrent, [bool]$DoClearHistory) {
    $attemptedCurrent = $false
    $clearedCurrent = $false
    if ($DoClearCurrent) {
        $attemptedCurrent = $true
        $clearedCurrent = [bool](Invoke-Win32ClearClipboard)
    }
    $historyAttempted = $false
    $historyResult = 'NOT_ATTEMPTED'
    if ($DoClearHistory) {
        $historyAttempted = $true
        $historyResult = [string](Invoke-WinRtClearClipboardHistory)
    }
    return [ordered]@{
        clipboardClearAttempted = $attemptedCurrent
        cleared = $clearedCurrent
        historyClearAttempted = $historyAttempted
        historyClearResult = $historyResult
        historyCleared = $false
        reminderCode = $script:ClipboardReminderCode
    }
}

function Stop-ProcessTreeOnce([System.Diagnostics.Process]$Proc) {
    if ($null -eq $Proc) { return }
    $pidNum = 0
    try { $pidNum = $Proc.Id } catch { return }
    $tkProc = $null
    try {
        $tkPsi = [System.Diagnostics.ProcessStartInfo]::new()
        $tkPsi.FileName = 'taskkill.exe'
        $tkPsi.Arguments = '/PID ' + [string]$pidNum + ' /T /F'
        $tkPsi.UseShellExecute = $false
        $tkPsi.CreateNoWindow = $true
        $tkPsi.RedirectStandardOutput = $true
        $tkPsi.RedirectStandardError = $true
        $tkProc = [System.Diagnostics.Process]::Start($tkPsi)
        if ($null -ne $tkProc) {
            [void]$tkProc.WaitForExit(5000)
        }
    } catch {
        # Fallback handled below.
    } finally {
        if ($null -ne $tkProc) {
            $tkProc.Dispose()
        }
    }
    try {
        if (-not $Proc.WaitForExit(2000)) {
            $Proc.Kill()
            [void]$Proc.WaitForExit(2000)
        }
    } catch {
        # Process may already have exited.
    }
}

function Invoke-SetupCli([string]$CliPath, [string[]]$CliArgs, [byte[]]$SecretBytes, [int]$CliTimeoutMs = 240000, [bool]$IsCredentialWrite = $false) {
    $hasSecret = ($null -ne $SecretBytes -and $SecretBytes.Length -gt 0)
    $prevIn = $null
    $changedIn = $false
    $proc = $null
    $killedPid = 0
    $tmoStderr = '{"ok":false,"code":"SETUP_CLI_TIMEOUT"}'
    if ($IsCredentialWrite) {
        $tmoStderr = '{"ok":false,"code":"SETUP_CLI_TIMEOUT","state":"UNKNOWN","guidance":"RUN_STATUS_BEFORE_RETRY"}'
    }
    try {
        try {
            $prevIn = [Console]::InputEncoding
            [Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
            $changedIn = $true
        } catch {
            return @{
                exitCode = 2
                stdout = ''
                stderr = '{"ok":false,"code":"STDIN_ENCODING_UNSAFE"}'
                started = $false
                timedOut = $false
                killedPid = 0
            }
        }

        $nodeCmd = Get-Command 'node' -CommandType Application -ErrorAction Stop | Select-Object -First 1
        $nodePath = $nodeCmd.Source

        $quotedArgs = @()
        $quotedArgs += (Quote-WinArg $CliPath)
        foreach ($a in $CliArgs) {
            $quotedArgs += (Quote-WinArg $a)
        }
        $argString = [string]::Join(' ', $quotedArgs)

        $psi = [System.Diagnostics.ProcessStartInfo]::new()
        $psi.FileName = $nodePath
        $psi.Arguments = $argString
        $psi.UseShellExecute = $false
        $psi.CreateNoWindow = $true
        $psi.RedirectStandardInput = $hasSecret
        $psi.RedirectStandardOutput = $true
        $psi.RedirectStandardError = $true
        $psi.StandardOutputEncoding = [System.Text.UTF8Encoding]::new($false)
        $psi.StandardErrorEncoding = [System.Text.UTF8Encoding]::new($false)

        $sw = [System.Diagnostics.Stopwatch]::StartNew()
        $proc = [System.Diagnostics.Process]::Start($psi)
        $outTask = $proc.StandardOutput.ReadToEndAsync()
        $errTask = $proc.StandardError.ReadToEndAsync()
        if ($hasSecret) {
            try {
                $writeTask = $proc.StandardInput.BaseStream.WriteAsync($SecretBytes, 0, $SecretBytes.Length)
                $remWrite = [Math]::Max(1, $CliTimeoutMs - [int]$sw.ElapsedMilliseconds)
                if (-not $writeTask.Wait($remWrite)) {
                    try { $killedPid = $proc.Id } catch { $killedPid = 0 }
                    Stop-ProcessTreeOnce $proc
                    try { [void]$writeTask.Wait(1000) } catch { }
                    return @{
                        exitCode = 1
                        stdout = ''
                        stderr = $tmoStderr
                        started = $true
                        timedOut = $true
                        killedPid = $killedPid
                    }
                }
                $flushTask = $proc.StandardInput.BaseStream.FlushAsync()
                $remFlush = [Math]::Max(1, $CliTimeoutMs - [int]$sw.ElapsedMilliseconds)
                if (-not $flushTask.Wait($remFlush)) {
                    try { $killedPid = $proc.Id } catch { $killedPid = 0 }
                    Stop-ProcessTreeOnce $proc
                    try { [void]$flushTask.Wait(1000) } catch { }
                    return @{
                        exitCode = 1
                        stdout = ''
                        stderr = $tmoStderr
                        started = $true
                        timedOut = $true
                        killedPid = $killedPid
                    }
                }
            } catch {
                if (-not $proc.HasExited) {
                    throw
                }
            } finally {
                try { $proc.StandardInput.Close() } catch { }
            }
        }
        $remMs = [Math]::Max(1, $CliTimeoutMs - [int]$sw.ElapsedMilliseconds)
        $exited = $proc.WaitForExit($remMs)
        if (-not $exited) {
            try { $killedPid = $proc.Id } catch { $killedPid = 0 }
            Stop-ProcessTreeOnce $proc
            return @{
                exitCode = 1
                stdout = ''
                stderr = $tmoStderr
                started = $true
                timedOut = $true
                killedPid = $killedPid
            }
        }
        $stdout = ''
        $stderr = ''
        if ($outTask.Wait(2000)) { $stdout = $outTask.Result }
        if ($errTask.Wait(2000)) { $stderr = $errTask.Result }
        return @{
            exitCode = $proc.ExitCode
            stdout = $stdout
            stderr = $stderr
            started = $true
            timedOut = $false
            killedPid = 0
        }
    } finally {
        if ($null -ne $proc) {
            $proc.Dispose()
        }
        if ($changedIn -and $null -ne $prevIn) {
            try { [Console]::InputEncoding = $prevIn } catch { }
        }
        if ($null -ne $SecretBytes -and $SecretBytes.Length -gt 0) {
            [Array]::Clear($SecretBytes, 0, $SecretBytes.Length)
        }
    }
}

function Parse-CliJson([string]$Text) {
    if ([string]::IsNullOrWhiteSpace($Text)) { return $null }
    try {
        $js = [System.Web.Script.Serialization.JavaScriptSerializer]::new()
        return $js.DeserializeObject($Text.Trim())
    } catch {
        return $null
    }
}

function Emit-CliResponse([hashtable]$RunRes, [bool]$AsJson) {
    $outTrim = ([string]$RunRes.stdout).Trim()
    $errTrim = ([string]$RunRes.stderr).Trim()
    if ($AsJson) {
        if ($outTrim.Length -gt 0) {
            [Console]::Out.WriteLine($outTrim)
        }
        if ($errTrim.Length -gt 0) {
            [Console]::Error.WriteLine($errTrim)
        }
    } else {
        if ($outTrim.Length -gt 0) {
            [Console]::Out.WriteLine($outTrim)
        }
        if ($errTrim.Length -gt 0) {
            [Console]::Error.WriteLine($errTrim)
        }
    }
}

function Read-InteractiveSecretBytes([System.Collections.IDictionary]$Catalog, [string]$PromptKey) {
    $promptText = Get-UiText $Catalog $PromptKey 'Secret:'
    $sec = $null
    try {
        $sec = Read-Host -Prompt $promptText -AsSecureString
        if ($null -eq $sec -or $sec.Length -le 0) {
            return $null
        }
        return ,(Convert-SecureStringToUtf8Bytes $sec)
    } finally {
        if ($null -ne $sec) {
            $sec.Dispose()
        }
    }
}

# === ENTRYPOINT_MAIN ===
try {
    do {
        # N2 + TD-208 + NB2: Reject secret flags or secret-shaped values in remaining OR bound args BEFORE i18n or Node
        $remErr = Test-RemainingArgsForbidden $RemainingArgs
        if ($null -ne $remErr) {
            if ($remErr -eq 'SECRET_IN_ARGV_FORBIDDEN') {
                Write-FallbackJsonError 'SECRET_IN_ARGV_FORBIDDEN' 'ROTATE_TOKEN_AND_CLEAR_PSREADLINE_HISTORY' ''
            } else {
                Write-FallbackJsonError 'UNKNOWN_ARGUMENT' '' ''
            }
            $script:ExitCode = 2
            break
        }
        $boundErr = Test-BoundArgsForbidden @($ConfigPath, $AccountId, $AccountLabel, $CustomArchiveRoot, $LauncherPath, $I18nPath)
        if ($null -ne $boundErr) {
            Write-FallbackJsonError 'SECRET_IN_ARGV_FORBIDDEN' 'ROTATE_TOKEN_AND_CLEAR_PSREADLINE_HISTORY' ''
            $script:ExitCode = 2
            break
        }
        if ($TimeoutMs -lt $script:MinTimeoutMs -or $TimeoutMs -gt $script:MaxTimeoutMs) {
            Write-FallbackJsonError 'INVALID_ARGUMENT' '' 'PS1_TIMEOUT_GUARD'
            $script:ExitCode = 2
            break
        }
        if (($Action -eq 'rotate-token' -or $Action -eq 'rotate-hmac') -and $TimeoutMs -lt $script:MinRotateTimeoutMs) {
            Write-FallbackJsonError 'TIMEOUT_TOO_LOW_FOR_ROTATE' 'MIN_ROTATE_TIMEOUT_150000_MS' 'PS1_TIMEOUT_GUARD'
            $script:ExitCode = 2
            break
        }

        # N4: Only change console OutputEncoding when -JsonOutput or redirected; restore in finally
        if ($JsonOutput.IsPresent -or $script:IsOutputRedirected) {
            try {
                [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
                $script:ChangedOutEnc = $true
            } catch {
                $script:ChangedOutEnc = $false
            }
        }

        # D-I2: Strict UTF-8 no-BOM catalog load (fail-closed)
        if ([string]::IsNullOrWhiteSpace($I18nPath)) {
            $I18nPath = Join-Path $PSScriptRoot 'runtime\channel-gateway\setup.zh-TW.json'
        }
        $catalog = $null
        try {
            $catalog = Load-I18nCatalog $I18nPath
        } catch {
            Write-FallbackJsonError 'I18N_LOAD_FAILED' '' ''
            $script:ExitCode = 1
            break
        }

        $cliPath = Join-Path $PSScriptRoot 'runtime\channel-gateway\bin\setup-cli.js'
        if (-not [System.IO.File]::Exists($cliPath)) {
            Write-JsonLine @{ ok = $false; code = 'SETUP_CLI_MISSING' } $true
            $script:ExitCode = 1
            break
        }

        if ($Action -eq 'clear-clipboard') {
            $clipRes = Invoke-ClipboardConsentFlow $ClearClipboard.IsPresent $ClearClipboardHistory.IsPresent
            Write-JsonLine ([ordered]@{ ok = $true; result = [ordered]@{ action = 'clear-clipboard'; clipboard = $clipRes } }) $false
            $script:ExitCode = 0
            break
        }

        if ($Action -ne 'menu') {
            $cliArgs = @()
            $secretBytes = $null
            try {
                switch ($Action) {
                    'status' {
                        $cliArgs = @('status')
                        if (-not [string]::IsNullOrWhiteSpace($ConfigPath)) { $cliArgs += @('--config', $ConfigPath) }
                        if (-not [string]::IsNullOrWhiteSpace($AccountId)) { $cliArgs += @('--account-id', $AccountId) }
                    }
                    'init' {
                        $cliArgs = @('init')
                        if (-not [string]::IsNullOrWhiteSpace($ConfigPath)) { $cliArgs += @('--config', $ConfigPath) }
                        if (-not [string]::IsNullOrWhiteSpace($AccountId)) { $cliArgs += @('--account-id', $AccountId) }
                        if (-not [string]::IsNullOrWhiteSpace($AccountLabel)) { $cliArgs += @('--account-label', $AccountLabel) }
                        if (-not [string]::IsNullOrWhiteSpace($ArchiveRootChoice)) { $cliArgs += @('--archive-root-choice', $ArchiveRootChoice) }
                        if (-not [string]::IsNullOrWhiteSpace($CustomArchiveRoot)) { $cliArgs += @('--custom-archive-root', $CustomArchiveRoot) }
                        if ($NoCreateDirs.IsPresent) { $cliArgs += '--no-create-dirs' }
                        if ($EnsureHmac.IsPresent) { $cliArgs += '--ensure-hmac' }
                    }
                    'set-token' {
                        $cliArgs = @('set-secret', '--kind', 'telegram-bot-token')
                        if (-not [string]::IsNullOrWhiteSpace($AccountId)) { $cliArgs += @('--account-id', $AccountId) }
                    }
                    'rotate-token' {
                        $cliArgs = @('rotate-secret', '--kind', 'telegram-bot-token')
                        if (-not [string]::IsNullOrWhiteSpace($AccountId)) { $cliArgs += @('--account-id', $AccountId) }
                    }
                    'remove-token' {
                        $cliArgs = @('remove-secret', '--kind', 'telegram-bot-token')
                        if (-not [string]::IsNullOrWhiteSpace($AccountId)) { $cliArgs += @('--account-id', $AccountId) }
                    }
                    'ensure-hmac' {
                        $cliArgs = @('set-secret', '--kind', 'hmac')
                    }
                    'rotate-hmac' {
                        $cliArgs = @('rotate-secret', '--kind', 'hmac')
                    }
                    'write-launcher' {
                        $cliArgs = @('write-launcher')
                        if (-not [string]::IsNullOrWhiteSpace($ConfigPath)) { $cliArgs += @('--config', $ConfigPath) }
                        if (-not [string]::IsNullOrWhiteSpace($LauncherPath)) { $cliArgs += @('--launcher', $LauncherPath) }
                    }
                }

                if ($Action -eq 'set-token' -or $Action -eq 'rotate-token') {
                    if ($ReadSecretFromStdin.IsPresent) {
                        $readRes = Read-BoundedRawSecretFromStdin $script:MaxStdinSecretBytes
                        if (-not $readRes.ok) {
                            Write-FallbackJsonError $readRes.code '' 'PS1_STDIN_GUARD'
                            $script:ExitCode = 2
                            break
                        }
                        $secretBytes = $readRes.bytes
                    } else {
                        $secretBytes = Read-InteractiveSecretBytes $catalog 'prompt_secret'
                        if ($null -eq $secretBytes) {
                            Write-FallbackJsonError 'SECRET_ENCODING_INVALID' '' 'PS1_STDIN_GUARD'
                            $script:ExitCode = 2
                            break
                        }
                    }
                }

                $isCredWrite = ($Action -in @('set-token', 'rotate-token', 'remove-token', 'ensure-hmac', 'rotate-hmac')) -or ($Action -eq 'init' -and $EnsureHmac.IsPresent)
                $runRes = Invoke-SetupCli $cliPath $cliArgs $secretBytes $TimeoutMs $isCredWrite
                if ($runRes.exitCode -ne 0) {
                    Emit-CliResponse $runRes $JsonOutput.IsPresent
                    $script:ExitCode = $runRes.exitCode
                    break
                }
                $parsed = Parse-CliJson $runRes.stdout
                if ($null -eq $parsed -or $parsed['ok'] -ne $true) {
                    Emit-CliResponse $runRes $JsonOutput.IsPresent
                    $script:ExitCode = 1
                    break
                }
                if (($Action -eq 'set-token' -or $Action -eq 'rotate-token') -and ($ClearClipboard.IsPresent -or $ClearClipboardHistory.IsPresent)) {
                    $clipRes = Invoke-ClipboardConsentFlow $ClearClipboard.IsPresent $ClearClipboardHistory.IsPresent
                    $parsed['result']['clipboard'] = $clipRes
                    Write-JsonLine $parsed $false
                } else {
                    Emit-CliResponse $runRes $JsonOutput.IsPresent
                }
                $script:ExitCode = 0
                break
            } finally {
                if ($null -ne $secretBytes -and $secretBytes.Length -gt 0) {
                    [Array]::Clear($secretBytes, 0, $secretBytes.Length)
                }
            }
        }

        # Interactive menu mode (D-I3 / D-I4)
        [Console]::Out.WriteLine((Get-UiText $catalog 'title' 'HH.AI_v2 Setup'))
        [Console]::Out.WriteLine((Get-UiText $catalog 'launch_hint' ''))
        while ($true) {
            [Console]::Out.WriteLine('')
            [Console]::Out.WriteLine((Get-UiText $catalog 'menu_header' '---'))
            foreach ($mk in @('menu_1', 'menu_2', 'menu_3', 'menu_4', 'menu_5', 'menu_6', 'menu_7', 'menu_8', 'menu_9', 'menu_0')) {
                [Console]::Out.WriteLine((Get-UiText $catalog $mk $mk))
            }
            $choice = Read-Host -Prompt (Get-UiText $catalog 'prompt_choice' 'Choice')
            if ($choice -eq '0') {
                $script:ExitCode = 0
                break
            }
            $mArgs = $null
            $mSecret = $null
            $askClip = $false
            try {
                if ($choice -eq '1') {
                    $cfg = Read-Host -Prompt (Get-UiText $catalog 'prompt_config_optional' 'Config path (optional)')
                    $mArgs = @('status')
                    if (-not [string]::IsNullOrWhiteSpace($cfg)) { $mArgs += @('--config', $cfg) }
                    $rr = Invoke-SetupCli $cliPath $mArgs $null $TimeoutMs $false
                    Emit-CliResponse $rr $false
                } elseif ($choice -eq '2') {
                    $cfg = Read-Host -Prompt (Get-UiText $catalog 'prompt_config' 'Config path')
                    $aid = Read-Host -Prompt (Get-UiText $catalog 'prompt_account_optional' 'Account ID (optional)')
                    $mArgs = @('init', '--config', $cfg, '--ensure-hmac')
                    if (-not [string]::IsNullOrWhiteSpace($aid)) { $mArgs += @('--account-id', $aid) }
                    $rr = Invoke-SetupCli $cliPath $mArgs $null $TimeoutMs $true
                    $parsed = Parse-CliJson $rr.stderr
                    if ($rr.exitCode -ne 0 -and $null -ne $parsed -and $parsed['code'] -eq 'ARCHIVE_ROOT_CHOICE_REQUIRED') {
                        [Console]::Out.WriteLine((Get-UiText $catalog 'onedrive_detected' 'Desktop redirected'))
                        $arc = Read-Host -Prompt (Get-UiText $catalog 'prompt_archive_choice' 'local/custom/desktop')
                        $mArgs += @('--archive-root-choice', $arc)
                        if ($arc -eq 'custom') {
                            $croot = Read-Host -Prompt (Get-UiText $catalog 'prompt_custom_archive' 'Custom path')
                            $mArgs += @('--custom-archive-root', $croot)
                        }
                        $rr = Invoke-SetupCli $cliPath $mArgs $null $TimeoutMs $true
                    }
                    Emit-CliResponse $rr $false
                } elseif ($choice -eq '3' -or $choice -eq '4') {
                    if ($choice -eq '4' -and $TimeoutMs -lt $script:MinRotateTimeoutMs) {
                        Write-FallbackJsonError 'TIMEOUT_TOO_LOW_FOR_ROTATE' 'MIN_ROTATE_TIMEOUT_150000_MS' 'PS1_TIMEOUT_GUARD'
                    } else {
                        $aid = Read-Host -Prompt (Get-UiText $catalog 'prompt_account' 'Account ID')
                        $sub = 'set-secret'
                        if ($choice -eq '4') { $sub = 'rotate-secret' }
                        $mSecret = Read-InteractiveSecretBytes $catalog 'prompt_secret'
                        if ($null -eq $mSecret) {
                            Write-FallbackJsonError 'SECRET_ENCODING_INVALID' '' 'PS1_STDIN_GUARD'
                        } else {
                            $rr = Invoke-SetupCli $cliPath @($sub, '--kind', 'telegram-bot-token', '--account-id', $aid) $mSecret $TimeoutMs $true
                            Emit-CliResponse $rr $false
                            if ($rr.exitCode -eq 0) { $askClip = $true }
                        }
                    }
                } elseif ($choice -eq '5') {
                    $aid = Read-Host -Prompt (Get-UiText $catalog 'prompt_account' 'Account ID')
                    $rr = Invoke-SetupCli $cliPath @('remove-secret', '--kind', 'telegram-bot-token', '--account-id', $aid) $null $TimeoutMs $true
                    Emit-CliResponse $rr $false
                } elseif ($choice -eq '6') {
                    $rr = Invoke-SetupCli $cliPath @('set-secret', '--kind', 'hmac') $null $TimeoutMs $true
                    Emit-CliResponse $rr $false
                } elseif ($choice -eq '7') {
                    if ($TimeoutMs -lt $script:MinRotateTimeoutMs) {
                        Write-FallbackJsonError 'TIMEOUT_TOO_LOW_FOR_ROTATE' 'MIN_ROTATE_TIMEOUT_150000_MS' 'PS1_TIMEOUT_GUARD'
                    } else {
                        $rr = Invoke-SetupCli $cliPath @('rotate-secret', '--kind', 'hmac') $null $TimeoutMs $true
                        Emit-CliResponse $rr $false
                    }
                } elseif ($choice -eq '8') {
                    $cfg = Read-Host -Prompt (Get-UiText $catalog 'prompt_config' 'Config path')
                    $lp = Read-Host -Prompt (Get-UiText $catalog 'prompt_launcher' 'Launcher path')
                    $rr = Invoke-SetupCli $cliPath @('write-launcher', '--config', $cfg, '--launcher', $lp) $null $TimeoutMs $false
                    Emit-CliResponse $rr $false
                } elseif ($choice -eq '9') {
                    $askClip = $true
                }
                if ($askClip) {
                    $c1 = Read-Host -Prompt (Get-UiText $catalog 'prompt_clear_clipboard' 'Clear current clipboard? (Y/N)')
                    $doCur = ($c1 -eq 'Y' -or $c1 -eq 'y')
                    $doHist = $false
                    if ($doCur) {
                        $c2 = Read-Host -Prompt (Get-UiText $catalog 'prompt_clear_history' 'Attempt WinRT ClearHistory()? (Y/N)')
                        $doHist = ($c2 -eq 'Y' -or $c2 -eq 'y')
                    }
                    $clipRes = Invoke-ClipboardConsentFlow $doCur $doHist
                    Write-JsonLine ([ordered]@{ ok = $true; result = [ordered]@{ clipboard = $clipRes } }) $false
                    [Console]::Out.WriteLine((Get-UiText $catalog 'clipboard_reminder' ''))
                }
            } finally {
                if ($null -ne $mSecret -and $mSecret.Length -gt 0) {
                    [Array]::Clear($mSecret, 0, $mSecret.Length)
                }
            }
        }
    } while ($false)
} finally {
    if ($script:ChangedOutEnc -and $null -ne $script:OrigOutEnc) {
        try { [Console]::OutputEncoding = $script:OrigOutEnc } catch { }
    }
    if ($script:ChangedInEnc -and $null -ne $script:OrigInEnc) {
        try { [Console]::InputEncoding = $script:OrigInEnc } catch { }
    }
}

exit $script:ExitCode
