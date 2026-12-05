# G2-11：注册 Windows 计划任务（每日 03:30 / 11:30，Asia/Shanghai 本机时间）
# 用法：pwsh -NoProfile -File scripts/register_schedule.ps1 [-Unregister]
param([switch]$Unregister)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$py = (Get-Command python).Source
# pythonw：无控制台窗口运行，子进程收不到 Ctrl+C / 关闭窗口等控制台事件（2026-12-05 两次运行均以 0xC000013A 结束）
$pyw = Join-Path (Split-Path -Parent $py) 'pythonw.exe'
if (-not (Test-Path $pyw)) { $pyw = $py }
$tasks = @(
  @{ Name = 'cnepg-daily-0330'; Time = '03:30'; Slot = '0330' },
  @{ Name = 'cnepg-daily-1130'; Time = '11:30'; Slot = '1130' }
)
foreach ($t in $tasks) {
  if ($Unregister) {
    if (Get-ScheduledTask -TaskName $t.Name -ErrorAction SilentlyContinue) { Unregister-ScheduledTask -TaskName $t.Name -Confirm:$false; Write-Output "unregistered $($t.Name)" }
    continue
  }
  $action = New-ScheduledTaskAction -Execute $pyw -Argument "scripts/daily_run.py --slot $($t.Slot)" -WorkingDirectory $root
  $trigger = New-ScheduledTaskTrigger -Daily -At $t.Time
  $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Hours 2) -MultipleInstances IgnoreNew
  Register-ScheduledTask -TaskName $t.Name -Action $action -Trigger $trigger -Settings $settings -Description 'cnepg EPG daily pipeline' -Force | Out-Null
  Write-Output "registered $($t.Name) at $($t.Time) -> $pyw scripts/daily_run.py --slot $($t.Slot)"
}
