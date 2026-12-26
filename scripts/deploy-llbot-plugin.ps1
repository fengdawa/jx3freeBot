[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^[A-Za-z0-9_.-]+@[A-Za-z0-9_.-]+$')]
    [string]$Target,
    [Parameter(Mandatory = $true)]
    [ValidatePattern('^/.+')]
    [string]$LlbotDir,
    [string]$RestartCommand = 'sudo systemctl restart llbot.service',
    [switch]$SkipTests
)

Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'

$RobotRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$PluginRoot = Join-Path $RobotRoot 'llbot_plugin_jx3'

function Stop-Deploy([string]$Message) {
    throw "错误: $Message"
}

function Invoke-Checked([string]$FilePath, [string[]]$Arguments) {
    & $FilePath @Arguments
    if ($LASTEXITCODE -ne 0) {
        Stop-Deploy "命令执行失败: $FilePath $($Arguments -join ' ')"
    }
}

function ConvertTo-ShellSingleQuoted([string]$Value) {
    $Replacement = [string]::Concat("'", [char]92, "'", "'")
    return [string]::Concat("'", $Value.Replace("'", $Replacement), "'")
}

function Invoke-SshScript([string]$SshPath, [string]$SshTarget, [string]$Script) {
    $Info = New-Object Diagnostics.ProcessStartInfo
    $Info.FileName = $SshPath
    $Info.Arguments = "$SshTarget bash -s"
    $Info.UseShellExecute = $false
    $Info.CreateNoWindow = $true
    $Info.RedirectStandardInput = $true
    $Info.RedirectStandardOutput = $true
    $Info.RedirectStandardError = $true
    $Process = New-Object Diagnostics.Process
    $Process.StartInfo = $Info
    if (-not $Process.Start()) {
        Stop-Deploy '无法启动 ssh'
    }
    $Bytes = [Text.Encoding]::UTF8.GetBytes($Script.Replace("`r`n", "`n"))
    $Process.StandardInput.BaseStream.Write($Bytes, 0, $Bytes.Length)
    $Process.StandardInput.Close()
    $StdoutTask = $Process.StandardOutput.ReadToEndAsync()
    $StderrTask = $Process.StandardError.ReadToEndAsync()
    $Process.WaitForExit()
    $Stdout = $StdoutTask.Result
    $Stderr = $StderrTask.Result
    if ($Process.ExitCode -ne 0) {
        if (-not [string]::IsNullOrWhiteSpace($Stderr)) { Write-Error $Stderr.Trim() }
        Stop-Deploy '远端 LLBot 插件部署失败'
    }
    if (-not [string]::IsNullOrWhiteSpace($Stderr)) { Write-Warning $Stderr.Trim() }
    if (-not [string]::IsNullOrWhiteSpace($Stdout)) { Write-Host $Stdout.Trim() }
}

foreach ($Required in @('package.json', 'tsconfig.json', 'src', 'python_worker.py')) {
    $Path = Join-Path $PluginRoot $Required
    if (-not (Test-Path -LiteralPath $Path)) {
        Stop-Deploy "插件目录缺少 $Required"
    }
}

$Npm = Get-Command npm.exe -ErrorAction SilentlyContinue
if (-not $Npm) { $Npm = Get-Command npm -ErrorAction SilentlyContinue }
if (-not $Npm) { Stop-Deploy '找不到 npm' }
$Ssh = Get-Command ssh.exe -ErrorAction SilentlyContinue
$Scp = Get-Command scp.exe -ErrorAction SilentlyContinue
if (-not $Ssh -or -not $Scp) { Stop-Deploy '部署需要 ssh.exe 和 scp.exe' }

Push-Location $PluginRoot
try {
    if (-not (Test-Path -LiteralPath (Join-Path $PluginRoot 'node_modules/.bin/tsc.cmd'))) {
        Write-Host '[deploy] 安装本地 Node 依赖'
        Invoke-Checked $Npm.Source @('ci')
    }
    if (-not $SkipTests) {
        Write-Host '[deploy] 运行 TypeScript 类型检查'
        Invoke-Checked $Npm.Source @('run', 'check')
    }
    Write-Host '[deploy] 生成 LLBot 插件包'
    $PackOutput = & $Npm.Source pack --json 2>&1
    if ($LASTEXITCODE -ne 0) {
        Stop-Deploy "npm pack 失败: $($PackOutput -join ' ')"
    }
    $PackText = ($PackOutput -join "`n")
    $Start = $PackText.IndexOf('[')
    $End = $PackText.LastIndexOf(']')
    if ($Start -lt 0 -or $End -le $Start) { Stop-Deploy '无法读取 npm pack 输出' }
    $PackInfo = $PackText.Substring($Start, $End - $Start + 1) | ConvertFrom-Json
    $Archive = Join-Path $PluginRoot ([string]$PackInfo[0].filename)
    if (-not (Test-Path -LiteralPath $Archive -PathType Leaf)) { Stop-Deploy "找不到插件包: $Archive" }

    $Hash = (Get-FileHash -Algorithm SHA256 -LiteralPath $Archive).Hash.ToLowerInvariant()
    $Checksum = "$Archive.sha256"
    [IO.File]::WriteAllText($Checksum, "$Hash  $(Split-Path -Leaf $Archive)`n", (New-Object Text.UTF8Encoding($false)))
    Write-Host "[deploy] 包: $Archive"
    Write-Host "[deploy] SHA-256: $Hash"

    $RemoteFile = "/tmp/.jx3-llbot-plugin-$PID.tgz"
    $TargetQ = ConvertTo-ShellSingleQuoted $Target
    $LlbotDirQ = ConvertTo-ShellSingleQuoted $LlbotDir
    $RemoteFileQ = ConvertTo-ShellSingleQuoted $RemoteFile
    Invoke-Checked $Scp.Source @($Archive, "$Target`:$RemoteFile")

    $RestartLine = ''
    if (-not [string]::IsNullOrWhiteSpace($RestartCommand)) {
        $RestartQ = ConvertTo-ShellSingleQuoted $RestartCommand
        $RestartLine = "`nif [ -n $RestartQ ]; then`n  bash -lc $RestartQ`nfi"
    }
    $RemoteScript = @'
set -Eeuo pipefail
llbot_dir=__LLBOT_DIR__
remote_file=__REMOTE_FILE__
test -d "$llbot_dir" || { echo "LLBot 目录不存在: $llbot_dir" >&2; exit 2; }
test -f "$llbot_dir/package.json" || { echo "不是 LLBot Node 运行目录: $llbot_dir" >&2; exit 2; }
test -f "$remote_file" || { echo "上传包不存在" >&2; exit 2; }
actual="$(sha256sum "$remote_file" | cut -d ' ' -f1)"
test "$actual" = '__HASH__' || { echo '插件包 SHA-256 校验失败' >&2; exit 2; }
stamp="$(date +%Y%m%d%H%M%S)"
plugin="$llbot_dir/node_modules/@jx3tool/llbot-plugin-jx3"
backup="$llbot_dir/.backups/jx3-llbot-plugin-$stamp.tgz"
mkdir -p "$llbot_dir/.backups"
if [ -d "$plugin" ]; then
  tar -C "$plugin" -czf "$backup" .
  echo "backup=$backup"
else
  echo 'backup=none'
fi
(cd "$llbot_dir" && npm install --no-save --no-package-lock "$remote_file")
test -f "$plugin/package.json"
rm -f "$remote_file"
__RESTART_LINE__
echo "installed=$plugin"
'@
    $RemoteScript = $RemoteScript.Replace('__LLBOT_DIR__', $LlbotDirQ)
    $RemoteScript = $RemoteScript.Replace('__REMOTE_FILE__', $RemoteFileQ)
    $RemoteScript = $RemoteScript.Replace('__HASH__', $Hash)
    $RemoteScript = $RemoteScript.Replace('__RESTART_LINE__', $RestartLine)
    Invoke-SshScript $Ssh.Source $Target $RemoteScript
    Write-Host '[deploy] LLBot 插件部署完成。首次安装请在 LLBot WebUI 启用插件并填写访问控制。'
} finally {
    Pop-Location
}
