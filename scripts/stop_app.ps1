param(
  [Parameter(Mandatory=$true)][int]$TargetPid,
  [Parameter(Mandatory=$true)][string]$RunPyPath,
  [Parameter(Mandatory=$true)][string]$StopTokenFile,
  [string]$HostAddr = '127.0.0.1',
  [int]$Port = 8000,
  [int]$GraceSeconds = 20,
  [int]$KillWaitSeconds = 10
)

$ErrorActionPreference = 'SilentlyContinue'
$idScript = Join-Path $PSScriptRoot 'proc_identity.ps1'

function Test-Identity([int]$procId){
  $o = & powershell -NoProfile -ExecutionPolicy Bypass -File $idScript -TargetPid $procId -RunPyPath $RunPyPath
  return [bool]($o | Where-Object { $_ -eq 'IS_OURS=1' })
}

$out = & powershell -NoProfile -ExecutionPolicy Bypass -File $idScript -TargetPid $TargetPid -RunPyPath $RunPyPath
if(-not ($out | Where-Object { $_ -eq 'IS_OURS=1' })){
  Write-Output 'RESULT=NOT_OURS'
  $out | ForEach-Object { Write-Output $_ }
  exit 2
}

if(-not (Get-Process -Id $TargetPid -ErrorAction SilentlyContinue)){
  Write-Output 'RESULT=ALREADY_EXITED'
  exit 0
}

# 1) 优雅关闭
$token = ''
if(Test-Path -LiteralPath $StopTokenFile){
  $token = (Get-Content -LiteralPath $StopTokenFile -Raw).Trim()
}
if($token){
  try{
    Invoke-RestMethod -Method Post -Uri "http://${HostAddr}:${Port}/admin/shutdown" `
      -Headers @{ 'X-Stop-Token' = $token } -TimeoutSec 5 | Out-Null
    Write-Output 'SHUTDOWN_REQUESTED=1'
  }catch{
    Write-Output ('SHUTDOWN_REQUEST_FAILED=' + $_.Exception.Message)
  }
}else{
  Write-Output 'SHUTDOWN_REQUEST_SKIPPED=no_token'
}

# 2) 等待优雅退出
$sw = [Diagnostics.Stopwatch]::StartNew()
while($sw.Elapsed.TotalSeconds -lt $GraceSeconds){
  Start-Sleep -Milliseconds 500
  if(-not (Get-Process -Id $TargetPid -ErrorAction SilentlyContinue)){
    Write-Output 'RESULT=GRACEFUL'
    exit 0
  }
}
Write-Output ('GRACEFUL_TIMEOUT=' + $GraceSeconds)

# 3) 强杀前复检身份，防 PID 复用
if(-not (Test-Identity $TargetPid)){
  Write-Output 'RESULT=NOT_OURS_ON_RECHECK'
  exit 2
}

Stop-Process -Id $TargetPid -Force -ErrorAction SilentlyContinue

# 4) 强杀后二次确认是否真正退出
$sw2 = [Diagnostics.Stopwatch]::StartNew()
while($sw2.Elapsed.TotalSeconds -lt $KillWaitSeconds){
  Start-Sleep -Milliseconds 500
  if(-not (Get-Process -Id $TargetPid -ErrorAction SilentlyContinue)){
    Write-Output 'RESULT=FORCED'
    exit 0
  }
}

Write-Output 'RESULT=FORCE_FAILED'
Write-Output ('FAIL_REASON=process_still_alive pid=' + $TargetPid)
exit 3