# Launch the local elevated command bridge for MaaFramework input calibration.
# The user approves one UAC prompt; the bridge only runs this project's allow-listed
# endfield_autotest commands (capture / click / recommend / analyze-screenshot / probe).
$ErrorActionPreference = 'Stop'
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$auto = Split-Path -Parent $here
$python = Join-Path $auto '.venv\Scripts\pythonw.exe'
if (-not (Test-Path -LiteralPath $python)) { $python = Join-Path $auto '.venv\Scripts\python.exe' }
$bridge = Join-Path $here 'elevated_bridge.py'
if (-not (Test-Path -LiteralPath $python)) { Write-Host "Python venv not found: $python"; exit 1 }
if (-not (Test-Path -LiteralPath $bridge)) { Write-Host "Bridge script not found: $bridge"; exit 1 }
Start-Process -FilePath $python -ArgumentList @($bridge) -WorkingDirectory $auto -Verb RunAs
Write-Host '已请求以管理员身份启动本项目的本地桥接进程（UAC 请点“是”）。'
Write-Host '管理员桥在后台运行（无终端窗口），只调用本项目允许的 MaaFW 截图/点击/决策命令，不监听网络。'
Start-Sleep -Seconds 2
