$ErrorActionPreference = 'Stop'
$name = 'PersonalTrainingData-DailySync'
$runner = Join-Path $PSScriptRoot 'sync.ps1'
$existing = Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue
if ($existing -and -not ($existing.Actions.Arguments -like "*$runner*")) {
    throw 'The Windows task name is already in use by a different program.'
}
$shell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
$arguments = '-NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -File "' + $runner + '" --if-due'
$action = New-ScheduledTaskAction -Execute $shell -Argument $arguments -WorkingDirectory $PSScriptRoot
$trigger = New-ScheduledTaskTrigger -Daily -At ([datetime]::Today.AddHours(22).AddMinutes(30))
$identity = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $identity -LogonType Interactive -RunLevel Limited
$settingsParams = @{
    StartWhenAvailable = $true
    AllowStartIfOnBatteries = $true
    DontStopIfGoingOnBatteries = $true
    MultipleInstances = 'IgnoreNew'
    RestartCount = 2
    RestartInterval = New-TimeSpan -Minutes 20
    ExecutionTimeLimit = New-TimeSpan -Hours 6
}
$taskParams = @{
    TaskName = $name
    TaskPath = '\'
    Action = $action
    Trigger = $trigger
    Settings = New-ScheduledTaskSettingsSet @settingsParams
    Principal = $principal
    Description = 'Update the local Huawei Health and Intervals.icu SQLite archive.'
}
Register-ScheduledTask @taskParams -Force | Out-Null
Get-ScheduledTaskInfo -TaskName $name -TaskPath '\' | Select-Object TaskName,NextRunTime,LastTaskResult
