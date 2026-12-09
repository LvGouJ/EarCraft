[CmdletBinding()]
param(
    [int]$Port = 8765,
    [ValidateSet('auto', 'starlette', 'stdlib')]
    [string]$Engine = 'auto',
    [switch]$NoBrowser,
    [switch]$Lan
)

$ErrorActionPreference = 'Stop'
chcp.com 65001 | Out-Null
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$OutputEncoding = [Console]::OutputEncoding

$ProjectRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location -LiteralPath $ProjectRoot

$PythonCmd = Get-Command python -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source
if (-not $PythonCmd) {
    $PythonCmd = Get-Command py -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1 -ExpandProperty Source
}
if (-not $PythonCmd) {
    throw '未找到 Python，请先安装 Python 3.10+ 并加入 PATH。'
}

$HostAddr = '127.0.0.1'
$PreferredPort = $Port
$BindAddress = [System.Net.IPAddress]::Loopback
if ($Lan) { $BindAddress = [System.Net.IPAddress]::Any }
if ($Port -lt 0 -or $Port -gt 65535) { throw '端口须在 0 到 65535 之间。' }
$SelectedPort = $null
if ($Port -ne 0) {
    for ($Candidate = $Port; $Candidate -le [Math]::Min(65535, $Port + 49); $Candidate++) {
        $Listener = [System.Net.Sockets.TcpListener]::new($BindAddress, $Candidate)
        try {
            $Listener.Start()
            $SelectedPort = $Candidate
            break
        } catch [System.Net.Sockets.SocketException] {
            # Try the next port; do not enable ReuseAddress.
        } finally {
            $Listener.Stop()
        }
    }
}
if ($null -eq $SelectedPort) {
    $Listener = [System.Net.Sockets.TcpListener]::new($BindAddress, 0)
    try {
        $Listener.Start()
        $SelectedPort = $Listener.LocalEndpoint.Port
    } finally { $Listener.Stop() }
}
$Port = $SelectedPort
if ($PreferredPort -ne 0 -and $Port -ne $PreferredPort) {
    Write-Host "端口 $PreferredPort 已被占用，已自动切换至空闲端口 $Port" -ForegroundColor Yellow
}
$BaseUrl = "http://${HostAddr}:${Port}/"
Write-Host "正在启动 EarCraft 1.0 ($Engine 引擎) -> $BaseUrl" -ForegroundColor Cyan

$env:PYTHONUTF8 = '1'
$ArgsList = @('server.py', '--port', "$Port", '--strict-port', '--engine', $Engine)
if ($Lan) { $ArgsList += '--lan' }

$Proc = Start-Process -FilePath $PythonCmd -ArgumentList $ArgsList -WorkingDirectory $ProjectRoot -PassThru -WindowStyle Hidden
try {
    $Ready = $false
    for ($i = 0; $i -lt 40; $i++) {
        if ($Proc.HasExited) {
            throw "EarCraft 服务启动失败，退出码：$($Proc.ExitCode)"
        }
        try {
            $Resp = Invoke-RestMethod -Uri "${BaseUrl}api/health" -TimeoutSec 2 -ErrorAction Stop
            if ($Resp.status -eq 'ok') {
                $Ready = $true
                break
            }
        } catch {
            Start-Sleep -Milliseconds 250
        }
    }
    if ($Ready) {
        Write-Host "服务已就绪：$BaseUrl" -ForegroundColor Green
        if ($Lan) {
            $NetworkInfo = Invoke-RestMethod -Uri "${BaseUrl}api/network-info" -TimeoutSec 3
            foreach ($LanUrl in $NetworkInfo.urls) {
                Write-Host "安卓手机 / 鸿蒙平板访问：$LanUrl" -ForegroundColor Cyan
            }
            if ($NetworkInfo.enable_hint) { Write-Host $NetworkInfo.enable_hint }
            Write-Host "请连接同一 Wi-Fi；Windows 防火墙请允许 Python 在专用网络上通过（TCP $Port）。"
        }
        if (-not $NoBrowser) { Start-Process $BaseUrl | Out-Null }
    } else {
        Write-Warning "健康检查超时，请手动访问 $BaseUrl 或检查端口 $Port 是否被占用。"
    }
    $Proc.WaitForExit()
} finally {
    if ($Proc -and -not $Proc.HasExited) {
        Stop-Process -Id $Proc.Id -Force -ErrorAction SilentlyContinue
    }
}
