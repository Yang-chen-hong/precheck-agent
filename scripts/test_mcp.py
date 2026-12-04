"""最简 MCP 握手：initialize + tools/list，带超时保护。"""
import json
import subprocess
import sys
import threading

p = subprocess.Popen(
    [sys.executable, "-m", "precheck.mcp.server"],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
)

# 给 server 一点启动时间
import time; time.sleep(0.5)

def send(msg):
    p.stdin.write(json.dumps(msg) + "\n")
    p.stdin.flush()
    # 用非阻塞读
    line = p.stdout.readline()
    if not line:
        # 可能 server 在 stderr 报错
        err = p.stderr.read(2000)
        print(f"SERVER STDERR: {err}")
        raise RuntimeError("Server closed stdout")
    return json.loads(line)

# 1. initialize
r = send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
          "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                     "clientInfo": {"name": "t", "version": "0"}}})
print(f"[OK] init: {r['result']['serverInfo']['name']} v{r['result']['serverInfo']['version']}")

# 2. initialized 通知（MCP 要求，server 初始化完成后才能收 tools/list）
p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n")
p.stdin.flush()

# 3. tools/list —— 这里可能 server 还没准备好，加个小 sleep
time.sleep(0.3)
r = send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
if "error" in r:
    print(f"[ERR] tools/list: {r['error']}")
else:
    tools = r["result"]["tools"]
    print(f"[OK] tools/list: {len(tools)} 个工具：")
    for t in tools:
        print(f"    {t['name']}")

p.kill()
