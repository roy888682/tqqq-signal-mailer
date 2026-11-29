# Windows 작업 스케줄러에 '화~토 오전 8시' 실행 작업을 등록합니다.
# 이 PC의 시간대가 한국 표준시(KST)라고 가정합니다. 설정(.env)은 프로젝트 폴더의 .env 에서 읽습니다.
#
# 사용(프로젝트 폴더에서 PowerShell 로):
#   powershell -ExecutionPolicy Bypass -File scripts\register_windows_task.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\register_windows_task.ps1 -At 07:50 -TaskName 'TQQQ-Signal'
# 지우기:
#   Unregister-ScheduledTask -TaskName 'TQQQ-Daily-Signal' -Confirm:$false
param(
    [string]$TaskName = 'TQQQ-Daily-Signal',
    [string]$At = '08:00'
)

$root = Split-Path -Parent $PSScriptRoot
$python = (Get-Command python -ErrorAction SilentlyContinue).Source
if (-not $python -or $python -like '*WindowsApps*') {
    Write-Error 'python.exe 를 찾지 못했습니다. python.org 에서 Python 3.9 이상을 설치하고(Add to PATH 선택) 다시 실행하세요.'
    exit 1
}
# 콘솔 창이 뜨지 않도록 pythonw.exe 를 우선 사용합니다(출력은 logs\tqqq-signal.log 에 남습니다).
$pythonw = Join-Path (Split-Path $python) 'pythonw.exe'
$exe = if (Test-Path $pythonw) { $pythonw } else { $python }

$tz = (Get-TimeZone).Id
if ($tz -ne 'Korea Standard Time') {
    Write-Warning "이 PC 시간대가 '$tz' 입니다. 작업은 이 PC 시간 기준 $At 에 실행됩니다."
}

$action = New-ScheduledTaskAction -Execute $exe -Argument '-m tqqq_signal --log-file logs\tqqq-signal.log' -WorkingDirectory $root
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek Tuesday, Wednesday, Thursday, Friday, Saturday -At $At
# StartWhenAvailable: 8시에 PC가 꺼져 있었으면 켜진 뒤 바로 실행합니다.
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit (New-TimeSpan -Minutes 30)

try {
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
        -Description 'QQQ·QLD·TQQQ 종가로 TQQQ 매수 규칙을 적용해 결과를 메일로 보냅니다(tqqq-signal-mailer).' `
        -Force -ErrorAction Stop | Out-Null
} catch {
    Write-Error "작업 등록에 실패했습니다: $($_.Exception.Message)"
    exit 1
}

Write-Host "등록 완료: '$TaskName' — 매주 화~토 $At 실행 ($exe)"
Write-Host "지금 한 번 시험하려면:  Start-ScheduledTask -TaskName '$TaskName'"
Write-Host "실행 기록:              $root\logs\tqqq-signal.log"
