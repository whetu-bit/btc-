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

# 解析解释器选项，定位真正的脚本入口参数
# -W / -X 会消费下一个 token 作为其值；-c / -m 表示无脚本文件
$scriptArg = $null
$i = 1
while($i -lt $tokens.Count){
  $t = $tokens[$i]

  if($t -eq '--'){
    if($i + 1 -lt $tokens.Count){ $scriptArg = $tokens[$i + 1] }
    break
  }

  # 单独的 "-" 表示从标准输入执行代码，其后 token 均为 sys.argv，不是脚本入口
  if($t -eq '-'){
    Write-Output 'IS_OURS=0'
    Write-Output 'REASON=stdin_script'
    Write-Output 'OPTION=-'
    exit 0
  }

  if($t.StartsWith('-')){
    if($t -eq '-c' -or $t -eq '-m'){
      Write-Output 'IS_OURS=0'
      Write-Output 'REASON=no_script_file'
      Write-Output ("OPTION=" + $t)
      exit 0
    }
    # --check-hash-based-pycs 需要消费后续参数（分离形式）；连写形式只跳过自身
    if($t -eq '--check-hash-based-pycs'){
      $i += 2
      continue
    }
    if($t -match '^--check-hash-based-pycs=.*'){
      $i += 1
      continue
    }
    if($t -eq '-W' -or $t -eq '-X'){
      $i += 2
      continue
    }
    if($t -match '^-[WX].+'){
      $i += 1
      continue
    }
    $i += 1
    continue
  }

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

if([string]::Equals($expected, $actual, [StringComparison]::OrdinalIgnoreCase)){
  Write-Output 'IS_OURS=1'
  exit 0
}
Write-Output 'IS_OURS=0'
Write-Output 'REASON=script_arg_mismatch'
Write-Output ("EXPECTED=" + $expected)
Write-Output ("ACTUAL=" + $actual)
exit 0