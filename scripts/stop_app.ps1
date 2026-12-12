param(
  [Parameter(Mandatory=$true)][int]$TargetPid,
  [Parameter(Mandatory=$true)][string]$RunPyPath,
  [Parameter(Mandatory=$true)][string]$StopTokenFile,
  [string]$HostAddr = '127.0.0.1',
  [int]$Port = 8000,
  [int]$GraceSeconds = 20
)

$ErrorActionPreference = 'SilentlyContinue'
$idScript = Join-Path $PSScriptRoot 'proc_identity.ps1'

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

# 1) 请求优雅关闭（触发 uvicorn should_exit，lifespan 正常执行）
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

# 3) 超时强杀，强杀前重新校验身份，避免 PID 复用误杀
$out2 = & powershell -NoProfile -ExecutionPolicy Bypass -File $idScript -TargetPid $TargetPid -RunPyPath $RunPyPath
if(-not ($out2 | Where-Object { $_ -eq 'IS_OURS=1' })){
  Write-Output 'RESULT=NOT_OURS_ON_RECHECK'
  exit 2
}
Stop-Process -Id $TargetPid -Force -ErrorAction SilentlyContinue
Write-Output 'RESULT=FORCED'
exit 0