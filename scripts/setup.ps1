# 一键初始化开发环境（Windows PowerShell）
# 用法：powershell -ExecutionPolicy Bypass -File scripts\setup.ps1
#       powershell -ExecutionPolicy Bypass -File scripts\setup.ps1 -Python "C:\keyan\python.exe"
param([string]$Python = "C:\keyan\python.exe")

$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root

if (-not (Test-Path $Python)) {
    throw "找不到 Python：$Python。请用 -Python 指定解释器路径（where.exe python）。"
}

Write-Host "[1/4] 创建 .venv ..." -ForegroundColor Cyan
& $Python -m venv .venv

$pip = ".venv\Scripts\python.exe"
$index = "https://pypi.tuna.tsinghua.edu.cn/simple"

Write-Host "[2/4] 安装依赖 ..." -ForegroundColor Cyan
& $pip -m pip install -U pip -i $index
& $pip -m pip install -e . -i $index

Write-Host "[3/4] 生成基准包 ..." -ForegroundColor Cyan
& $pip bench/gen_cases.py --verify

Write-Host "[4/4] 校验真值 + 确定性规则空跑 ..." -ForegroundColor Cyan
& $pip bench/validate_truth.py
& $pip bench/check_deterministic.py

Write-Host "`n环境就绪：.venv\Scripts\Activate.ps1 激活后可用 precheck 命令" -ForegroundColor Green
