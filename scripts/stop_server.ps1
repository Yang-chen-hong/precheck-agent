# 停掉演示服务（只杀监听 8000 的进程）
# 用法：powershell -ExecutionPolicy Bypass -File scripts\stop_server.ps1

$conn = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
if (-not $conn) {
    Write-Host "8000 上没有服务在跑"
    exit 0
}
$conn | ForEach-Object {
    $procId = $_.OwningProcess
    $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
    Write-Host "停止 PID $procId ($($proc.ProcessName))"
    Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
}
Write-Host "已停止"
