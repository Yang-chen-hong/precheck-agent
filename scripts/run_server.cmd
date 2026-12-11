@echo off
REM 启动 Precheck Agent 演示服务（由计划任务调用，不依赖任何终端会话）
cd /d D:\Backup\Documents\deepseek-harness\precheck-agent
set PYTHONIOENCODING=utf-8
set PYTHONPATH=D:\Backup\Documents\deepseek-harness\precheck-agent\src
".venv\Scripts\precheck.exe" serve --host 0.0.0.0 --port 8000 >> reports\serve.log 2>> reports\serve.err.log
