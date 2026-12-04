"""最简 MCP 握手：initialize + tools/list，带超时保护。

注意：MCP stdio 传的是 UTF-8 JSON，而 Windows 默认 locale 是 GBK。
`subprocess.Popen(..., text=True)` 不带 encoding 时会用 locale 解码，
server 返回的中文工具描述会直接把客户端打崩（UnicodeDecodeError: 'gbk'）。
所以这里显式 encoding="utf-8"，并给子进程设 PYTHONIOENCODING。
"""
import json
import os
import subprocess
import sys
import time

env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
p = subprocess.Popen(
    [sys.executable, "-m", "precheck.mcp.server"],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=subprocess.PIPE,
    text=True,
    encoding="utf-8",
    errors="replace",
    env=env,
)
time.sleep(0.5)  # 给 server 一点启动时间


def send(msg: dict) -> dict:
    p.stdin.write(json.dumps(msg) + "\n")
    p.stdin.flush()
    while True:
        line = p.stdout.readline()
        if not line:
            err = p.stderr.read(2000)
            raise RuntimeError(f"Server closed stdout. stderr={err}")
        line = line.strip()
        if line:
            return json.loads(line)


def notify(msg: dict) -> None:
    p.stdin.write(json.dumps(msg) + "\n")
    p.stdin.flush()


try:
    r = send({
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                   "clientInfo": {"name": "t", "version": "0"}},
    })
    info = r["result"]["serverInfo"]
    print(f"[OK] init: {info['name']} v{info['version']}")

    notify({"jsonrpc": "2.0", "method": "notifications/initialized"})
    time.sleep(0.3)

    r = send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
    if "error" in r:
        print(f"[ERR] tools/list: {r['error']}")
        sys.exit(1)
    tools = r["result"]["tools"]
    print(f"[OK] tools/list: {len(tools)} 个工具")
    for t in tools:
        print(f"    - {t['name']}")
finally:
    p.kill()
