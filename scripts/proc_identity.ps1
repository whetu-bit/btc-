param([Parameter(Mandatory=$true)][int]$TargetPid, [Parameter(Mandatory=$true)][string]$RunPyPath)

$ErrorActionPreference = 'SilentlyContinue'
$p = Get-CimInstance Win32_Process -Filter "ProcessId=$TargetPid"
if(-not $p){ Write-Output 'IS_OURS=0'; Write-Output 'REASON=not_found'; exit 0 }
if($p.Name -ne 'python.exe'){ Write-Output 'IS_OURS=0'; Write-Output 'REASON=not_python'; exit 0 }

$cmd = [string]$p.CommandLine
$norm = $RunPyPath.Replace('/','\')
if([string]::IsNullOrWhiteSpace($cmd)){ Write-Output 'IS_OURS=0'; Write-Output 'REASON=no_cmdline'; exit 0 }
if($cmd.IndexOf($norm, [StringComparison]::OrdinalIgnoreCase) -lt 0){
  Write-Output 'IS_OURS=0'; Write-Output 'REASON=cmdline_mismatch'
  Write-Output ("CMD=" + $cmd)
  exit 0
}
Write-Output 'IS_OURS=1'
Write-Output ("CMD=" + $cmd)
exit 0