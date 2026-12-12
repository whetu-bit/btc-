param(
  [Parameter(Mandatory=$true)][int]$TargetPid,
  [Parameter(Mandatory=$true)][string]$RunPyPath
)

$ErrorActionPreference = 'SilentlyContinue'
$p = Get-CimInstance Win32_Process -Filter "ProcessId=$TargetPid"
if(-not $p){ Write-Output 'IS_OURS=0'; Write-Output 'REASON=not_found'; exit 0 }
if($p.Name -ne 'python.exe'){ Write-Output 'IS_OURS=0'; Write-Output 'REASON=not_python'; exit 0 }

$cmd = [string]$p.CommandLine
if([string]::IsNullOrWhiteSpace($cmd)){ Write-Output 'IS_OURS=0'; Write-Output 'REASON=no_cmdline'; exit 0 }

function Split-Cmd([string]$s){
  $tokens = New-Object System.Collections.Generic.List[string]
  $sb = New-Object System.Text.StringBuilder
  $inQuote = $false
  $has = $false
  for($i=0; $i -lt $s.Length; $i++){
    $ch = $s[$i]
    if($ch -eq '"'){ $inQuote = -not $inQuote; $has = $true; continue }
    if(-not $inQuote -and ($ch -eq ' ' -or $ch -eq "`t")){
      if($has){ $tokens.Add($sb.ToString()); [void]$sb.Clear(); $has = $false }
      continue
    }
    [void]$sb.Append($ch); $has = $true
  }
  if($has){ $tokens.Add($sb.ToString()) }
  return ,$tokens
}

$tokens = Split-Cmd $cmd
Write-Output ("CMD=" + $cmd)
if($tokens.Count -lt 2){ Write-Output 'IS_OURS=0'; Write-Output 'REASON=no_script_arg'; exit 0 }

# 跳过解释器选项（-u / -X utf8 / -m 等），首个非选项 token 必须是脚本入口
$scriptArg = $null
for($i=1; $i -lt $tokens.Count; $i++){
  $t = $tokens[$i]
  if($t.StartsWith('-')){ continue }
  $scriptArg = $t
  break
}
if(-not $scriptArg){ Write-Output 'IS_OURS=0'; Write-Output 'REASON=no_script_arg'; exit 0 }
Write-Output ("SCRIPT_ARG=" + $scriptArg)

$expected = [IO.Path]::GetFullPath($RunPyPath)
$actual = $scriptArg
try{
  if([IO.Path]::IsPathRooted($actual)){ $actual = [IO.Path]::GetFullPath($actual) }
}catch{ }

# 严格匹配脚本入口参数本身，不做子串包含判断
if([string]::Equals($expected, $actual, [StringComparison]::OrdinalIgnoreCase)){
  Write-Output 'IS_OURS=1'
  exit 0
}
Write-Output 'IS_OURS=0'
Write-Output 'REASON=script_arg_mismatch'
Write-Output ("EXPECTED=" + $expected)
Write-Output ("ACTUAL=" + $actual)
exit 0