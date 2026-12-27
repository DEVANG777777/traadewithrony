# Registers user-scoped Windows Scheduled Task (NO admin required) to start TradeWithRony silently
# before NSE open (09:00 IST, Mon-Fri) AND at Windows logon (plus Startup shortcut backup).
# Automatically converts 09:00 IST into this PC's local Windows timezone!

$ErrorActionPreference = "Stop"
$TaskName = "TradeWithRony-AutoBot"
$RepoDir = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PywExe = Join-Path $RepoDir ".venv\Scripts\pythonw.exe"
$Launcher = Join-Path $RepoDir "desktop_launcher.py"

if (-not (Test-Path $PywExe)) {
    throw "pythonw.exe not found at $PywExe"
}

$ist = [TimeZoneInfo]::FindSystemTimeZoneById("India Standard Time")
$localTz = [TimeZoneInfo]::Local
$nowIst = [TimeZoneInfo]::ConvertTimeFromUtc([DateTime]::UtcNow, $ist)
$daysToMon = ([int][DayOfWeek]::Monday - [int]$nowIst.DayOfWeek + 7) % 7
if ($daysToMon -eq 0 -and ($nowIst.Hour -gt 9 -or ($nowIst.Hour -eq 9 -and $nowIst.Minute -ge 0))) {
    $daysToMon = 7
}
$monIst = $nowIst.Date.AddDays($daysToMon).AddHours(9)
$monLocal = [TimeZoneInfo]::ConvertTime($monIst, $ist, $localTz)

$dayShift = ($monLocal.Date - $monIst.Date).Days
$istWeekdays = @([DayOfWeek]::Monday, [DayOfWeek]::Tuesday, [DayOfWeek]::Wednesday, [DayOfWeek]::Thursday, [DayOfWeek]::Friday)
$localDays = $istWeekdays | ForEach-Object { [DayOfWeek]((([int]$_ + $dayShift) % 7 + 7) % 7) }
$timeStr = $monLocal.ToString("HH:mm")

# Always install user Startup folder shortcut so reboot/logon auto-starts Auto-Bot silently
$startupDir = [Environment]::GetFolderPath("Startup")
$ws = New-Object -ComObject WScript.Shell
$lnk = $ws.CreateShortcut((Join-Path $startupDir "TradeWithRony-AutoBot.lnk"))
$lnk.TargetPath = $PywExe
$lnk.Arguments = "`"$Launcher`" --server-only"
$lnk.WorkingDirectory = $RepoDir
$lnk.IconLocation = (Join-Path $RepoDir "static\app_icon.ico") + ",0"
$lnk.Description = "Auto-start TradeWithRony silent Paper Trading Auto-Bot at logon"
$lnk.Save()
Write-Output "STARTUP_SHORTCUT_OK=$startupDir"

# Register current-user Scheduled Task for Mon-Fri 09:00 IST (converted to local timezone)
try {
    $Action = New-ScheduledTaskAction -Execute $PywExe -Argument "`"$Launcher`" --server-only" -WorkingDirectory $RepoDir
    $WeeklyTrigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $localDays -At $timeStr
    $Principal = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
    $Settings = New-ScheduledTaskSettingsSet `
        -StartWhenAvailable `
        -AllowStartIfOnBatteries `
        -DontStopIfGoingOnBatteries `
        -ExecutionTimeLimit ([TimeSpan]::Zero) `
        -MultipleInstances IgnoreNew
    Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $WeeklyTrigger -Principal $Principal -Settings $Settings -Description "Starts TradeWithRony Paper Trading Auto-Bot at 09:00 IST (Mon-Fri)." -Force | Out-Null
    $t = Get-ScheduledTask -TaskName $TaskName
    Write-Output "TASK_REGISTERED=$($t.TaskName) STATE=$($t.State)"
} catch {
    # Fallback via schtasks (works cleanly in non-admin interactive sessions)
    $dayMap = @{ Monday="MON"; Tuesday="TUE"; Wednesday="WED"; Thursday="THU"; Friday="FRI"; Saturday="SAT"; Sunday="SUN" }
    $dArg = ($localDays | ForEach-Object { $dayMap[$_.ToString()] }) -join ","
    $trCmd = "`"$PywExe`" `"$Launcher`" --server-only"
    schtasks /Create /F /SC WEEKLY /D $dArg /ST $timeStr /TN $TaskName /TR $trCmd | Out-Null
    Write-Output "SCHTASKS_CREATED=$TaskName DAYS=$dArg TIME=$timeStr"
}
Write-Output "LOCAL_TZ=$($localTz.Id) | 09:00_IST_EQUIV=$($monLocal.ToString('ddd HH:mm')) | DAYS=$($localDays -join ',')"
