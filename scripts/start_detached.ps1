# 以「脱离终端」的方式启动演示服务
# 用 WMI 创建进程：父进程是系统服务，不会随终端/工具调用退出而终止。
# 用法：powershell -ExecutionPolicy Bypass -File scripts\start_detached.ps1

$repo = Split-Path -Parent $PSScriptRoot
$line = "cmd.exe /c cd /d $repo && .venv\Scripts\precheck.exe serve --host 0.0.0.0 --port 8000 >> reports\serve.log 2>> reports\serve.err.log"
$res = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{ CommandLine = $line }

if ($res.ReturnValue -eq 0) {
    Write-Host "已启动，PID=$($res.ProcessId)；约 10 秒后访问 http://localhost:8000/"
} else {
    Write-Host "启动失败，ReturnValue=$($res.ReturnValue)"
}

Start-Sleep -Seconds 8
try {
    $health = Invoke-WebRequest 'http://127.0.0.1:8000/healthz' -UseBasicParsing -TimeoutSec 8
    Write-Host "健康检查：$($health.Content)"
} catch {
    Write-Host "健康检查失败，看看 reports\serve.err.log"
}
