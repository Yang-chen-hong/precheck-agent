# 前端 API 契约（只读清单）

> 用途：新前端（`web/`）只按这份契约写请求，不猜字段。
> 约束：本文档**只描述现状**。任何接口的语义、字段、错误码都由后端决定，前端不得要求后端为迁就界面而改。新增接口（如阶段事件）另行标注。

版本基线：`master @ 1c678ec`。路由总数 35（`GET /`、`/healthz`、两个页面入口、31 个 `/api/*`）。

---

## 0. 通用约定

| 项 | 约定 |
|---|---|
| Base | 同源。开发期 Vite `proxy` 把 `/api` 转发到 `127.0.0.1:8000` |
| 鉴权 | `Authorization: Bearer <token>`，token 由 `/api/login`、`/api/register` 返回，有效期 7 天 |
| 内容类型 | JSON 用 `application/json`；上传一律 `multipart/form-data` |
| 错误体 | FastAPI 统一 `{"detail": "中文原因"}`；鉴权失败 `401`，无权限/不存在 `404`，超限 `429`，文件过大 `413` |
| 限流 | 按 `(IP, 接口)` 计数，窗口 60 秒：`/api/login` 10、`/api/register` 10、`/api/check` 20、`/api/material` 20、`/api/chat` 30、`/api/assignment/check` 10、`/api/teacher/batch` 10，其余默认 300 |
| 上传上限 | 单文件 30 MB（`MAX_UPLOAD_BYTES`，`api.py:129`）；整班 zip 内最多 60 份 |
| 报告归属 | 报告按 `report_id` 存储，读取时校验 `owner == 当前用户`，否则一律 `404`（不区分"不存在"与"不是你的"） |
| SSE | `POST /api/chat/stream`、`POST /api/assignment/session` 返回 `text/event-stream`。**`EventSource` 不能带 `Authorization` 头**，前端必须用 `fetch` + `ReadableStream` 自行解析 `data:` 帧 |

### 前端必须沿用的 localStorage key

迁移期间不改名，否则用户会"莫名其妙掉登录/丢数据"：

| key | 含义 |
|---|---|
| `pk_token` / `pk_user` / `pk_role` | 登录态与角色（`student` / `teacher`） |
| `pk_llm_key` / `pk_llm_base` / `pk_llm_model` | 用户自己的模型配置，随请求以 `X-LLM-Key` / `X-LLM-Base` / `X-LLM-Model` 发送 |
| `pk_tasks_<user>` | 提醒任务（仅浏览器） |
| `pk_schedule_<user>` | 课表（仅浏览器） |
| `pk_notes_<user>` | 错题复盘（仅浏览器） |
| `pk_courses_<user>` | 课程名（仅浏览器） |
| `pk_chat_sid` / `pk_focus` | 上次对话、专注模式开关 |

---

## 1. 认证

### POST /api/login

```json
{"username": "uicheck", "password": "test123456"}
```

200：

```json
{"token": "<48 字节 urlsafe>", "username": "uicheck"}
```

错误：`401 {"detail":"用户名或密码不对"}`；同一 IP+用户名连续失败 5 次锁定 10 分钟（`429` 带剩余秒数）。

### POST /api/register

请求同上（密码 ≥ 6 位）。200 同 `/api/login`。错误：`400` 用户名已存在 / 密码太短。

### POST /api/logout

需鉴权。200 `{"ok": true}`，当前 token 立即作废。

### GET /api/me

需鉴权。200 `{"username": "uicheck"}`。

### POST /api/password

```json
{"old_password": "…", "new_password": "…"}
```

需鉴权。200 `{"ok": true, "token": "<新 token>", "username": "uicheck"}`。改密后**旧 token 全部作废**（多设备需重新登录）。

---

## 2. 检查（学生主链路）

### POST /api/check

`multipart/form-data`，需鉴权。

| 字段 | 类型 | 说明 |
|---|---|---|
| `file` | 文件，必填 | `.zip` 提交包 |
| `route` | `off` / `safe` / `fast`，默认 `fast` | 自适应路由：`off` 不判语义适用性 |
| `deep` | `"true"` / `"false"`，默认 `false` | `true` 才调模型跑 R07–R10 语义层 |
| `thread_id` | 字符串，可空 | 传入则把结果追加到该对话（复检对比） |

200（实测字段，值已裁剪）：

```json
{
  "report_id": "85f41455ba1e",
  "report_url": "/api/report/85f41455ba1e",
  "verdicts": [{"rule": "R07", "verdict": "pass", "confidence": 0.97, "evidence": "…"}],
  "route": "fast",
  "route_note": "未运行语义层（deep=false），R07–R10 未判定",
  "ran_llm": false,
  "session_id": "ab45f5aa2340",
  "thread_id": "ab45f5aa2340",
  "stats": {"total": 19, "violated": 5, "critical": 2, "warning": 3, "suggestion": 0, "passed": 7, "skipped": 7},
  "findings": [{
    "rule_id": "R01", "severity": "critical", "desc": "根目录存在 README.md",
    "status": "violated", "evidence": "根目录没有 README.md",
    "check_type": "deterministic", "plain": "…", "fix": "…", "violated": true
  }],
  "zip": "实验报告.zip",
  "delta": null
}
```

要点：
- `findings` 只有 19 条确定性规则，**不含 R07–R10**；语义结果在 `verdicts`，新前端必须自己合并（当前旧前端在报告抽屉里合并，见 `index_new.html:2288`）。
- `stats` 是服务端算好的，不要在前端重算。
- 同对话再次提交会返回 `delta`：`{prev_violated, now_violated, prev_stats, fixed[], added[], still[]}`。
- 错误：`400` 非 zip / 解包失败 / 语义层不可用；`413` 超过 30 MB。

> **待新增（T5）**：`POST /api/check/stream`，SSE 推送 `parse → requirements → evidence → judge` 阶段与 `done{report_id, stats}`。本接口行为不变，供 CLI 与现有测试继续使用。

### GET /api/report/{report_id}

需鉴权 + 归属校验。返回 `text/plain; charset=utf-8` 的 Markdown 报告全文。`404` 覆盖"格式非法 / 不存在 / 不是你的"。

### GET /api/report/{report_id}/source

需鉴权 + 归属校验。原文快照目录与定位偏移：

```json
{
  "documents": [{"index": 0, "name": "202530233001_张伟_实验报告.md", "length": 1260, "preview": "# 实验报告：化学需氧量…"}],
  "spans": {"R07": {"doc": 0, "start": 116, "end": 124, "quote": "## 一、实验目的"}},
  "hints": {"R07": 0, "R10": 9},
  "total_chars": 11261
}
```

- `spans`：证据在原文中的**精确**偏移，找不到就不给（不伪造）。
- `hints`：只定位到文件的弱提示（证据里提到了文件名，但没有可引用的句子）。
- 没有快照（老报告 / 纯图片提交）时 `documents` 为空数组，HTTP 仍 200。

### GET /api/report/{report_id}/source/{index}?start=&end=&context=600

返回某份文档的一个窗口：

```json
{"index": 0, "name": "…", "text": "…窗口正文…", "start": 516, "end": 1724, "total": 1260, "quote": "## 一、实验目的"}
```

- `start`/`end` 是绝对偏移；`context` 前后各带多少字（0–5000，默认 600）。
- 不给 `start`/`end` 则返回开头一段（用于"只看文档"）。
- `404`：文档序号越界。

### POST /api/chat

```json
{"session_id": "ab45f5aa2340", "question": "先改哪个？", "mode": "chat"}
```

需鉴权；`mode` 可取 `chat` / `focus`（专注模式，只回学习相关问题）。200 返回一条回复对象（含 `text`、可选 `code`、`chips`、`source`）。限流 30/分钟。

### POST /api/chat/stream

同请求体，返回 `text/event-stream`。帧格式：

```
data: {"delta": "…"}\n\n
data: {"done": true}\n\n
```

前端解析规则：按行切分，`data: ` 之后是 JSON，忽略空行与 `[DONE]` 类心跳。**必须用 fetch 流式读取**（见 §0）。

### GET /api/sessions

需鉴权。返回数组，按 `created_at` 倒序：

```json
[{"session_id": "f7b72099ffa7", "zip_name": "实验报告.zip", "created_at": 1798116411.03,
  "report_id": "07f0f5831251", "checks": 1, "critical": 2, "warning": 3, "suggestion": 0}]
```

### GET /api/session/{sid}/messages

```json
{"session_id": "f7b72099ffa7", "zip_name": "实验报告.zip",
 "messages": [
   {"role": "me", "text": "📦 实验报告.zip"},
   {"role": "result", "data": {"stats": {}, "findings": [], "verdicts": [], "ran_llm": true,
                               "report_url": "/api/report/07f0f5831251", "zip": "实验报告.zip", "delta": null}},
   {"role": "bot", "text": "…", "chips": ["先改哪个？"], "source": "模型"}
 ]}
```

注意：`result.data` 里**只有 `report_url`，没有 `report_id`**，需要从 URL 末段取。这是当前抽屉"历史报告打不开原文"的根因，新前端统一从 `report_url` 解析。

### DELETE /api/session/{sid}

需鉴权。200 `{"ok": true}`。

---

## 3. 资料 / 课表

### POST /api/material

`multipart/form-data`：`file`（pdf/docx/pptx/txt/md/csv）、`course`（字符串，可空）。200 返回该条资料的元信息与提炼后的笔记；格式不支持时 `400`。

### GET /api/materials

200 `{"items": [{"id": "…", "course": "…", "name": "…", "at": 1798114267.8, "chars": 1200}]}`（`items` 为空时是 `{"items": []}`）。

### GET /api/material/{mid}

需鉴权。直接返回该资料的 JSON（含 `name`、`course`、`at`、`md` 等实测字段，以实际响应为准）。不存在时 `404 {"detail":"笔记不存在"}`。

### GET /api/material/{mid}/md

`text/plain`，返回笔记 Markdown，用于导出。

### DELETE /api/material/{mid}

200 `{"ok": true}`。

### POST /api/course/rename

```json
{"old": "高数", "new": "高等数学"}
```

把该用户下所有旧课程名的资料改成新名；`new` 传空串表示取消归类。200 `{"ok": true, "updated": 3}`；缺 `old` 时 `400 {"detail":"缺少原课程名"}`。

### POST /api/schedule/ocr

`multipart/form-data`：`file`（png/jpg/webp/bmp，≤10 MB）。200 返回识别出的课程节次数组；无文字时返回空数组（不是错误）。

### POST /api/llm/test

需鉴权。请求头带 `X-LLM-Key` / `X-LLM-Base` / `X-LLM-Model` 时用用户配置，否则用服务端配置。200 `{"ok": true, "reply": "<模型回复前 80 字>"}`；失败 `400` 带原因。

### GET /api/plugins

200 `{"ok": true, "plugins": [{"id": "cs-course-design", "name": "计算机课程设计提交包", "majors": ["…"], "description": "…", "default_checks": ["completeness", "hygiene"], "tools": ["unpack_submission", "…"]}]}`。

---

## 4. 要求检查（旧 `/assignment` 页，待并入主产品）

### GET /api/assignment/cases

200 返回 12 个专业示例：[{`id`, `label`}]。

### POST /api/assignment/check

`multipart/form-data`：`case_id`（示例 ID，可空）、`requirement`（文件，可空）、`submission`（文件，可空）、`with_learning`（布尔）。

200：

```json
{"ok": true,
 "summary": {"total": 12, "pass_rate": 0.75, "missing_mandatory": 1, "risk": "中", "deadline": "…"},
 "html": "<表格 HTML>",
 "learning": {"weak_points": [], "questions": [{"question": "…", "answer_hint": "…", "knowledge_point": "…"}],
              "review_queue": [{"offset_days": 1}]},
 "source": "规则+模型"}
```

### POST /api/assignment/session

同一份结果的"可追问会话"，返回 `text/event-stream`（帧同 §2）。

---

## 5. 教师端

均需鉴权 + 教师准入（`PRECHECK_TEACHERS` 白名单；留空时任何登录账号可用）。不属于教师时 `403`。

| 接口 | 说明 |
|---|---|
| `GET /api/teacher/projects` | 200 `{"ok": true, "projects": [...]}`（`list_projects` 的 brief：id / name / 时间 / 检查次数） |
| `POST /api/teacher/projects` | 新建项目（`name`、`requirement_text`、可选 `requirement` 文件）→ `{"ok": true, "project": {...}}` |
| `GET /api/teacher/projects/{pid}` | `{"ok": true, "project": {...}}`：要求、参考答案、稿件清单、历史检查 |
| `POST /api/teacher/projects/{pid}` | 更新要求 / 参考答案 |
| `DELETE /api/teacher/projects/{pid}` | 删除项目 |
| `POST /api/teacher/projects/{pid}/batch` | 班级批量检查（`submissions` 多文件，整班 zip 自动解压，≤60 份）→ 班级报告 markdown + html + 分项结果 |
| `GET /api/teacher/projects/{pid}/report.md` | 最近一次班级报告 Markdown |
| `POST /api/teacher/batch` | 无项目的临时批量（同一份逻辑，限流 10/分钟） |
| `POST /api/teacher/parse-document` | 解析老师上传的要求文档 → 纯文本 |

批量接口是**阻塞请求**：返回前没有中间态。前端若要做进度，需等后端的阶段事件（T5 的同类能力），此前只能显示不确定态，**不得用定时器伪造百分比**。

---

## 6. 页面入口（非 JSON）

| 路径 | 内容 | 迁移后 |
|---|---|---|
| `GET /` | 旧学生端单页（`INDEX_HTML`，127 KB） | `PRECHECK_WEB=next` 时改指新前端 |
| `GET /assignment` | 旧要求检查页 | 301 → `/app/new?mode=requirement` |
| `GET /teacher` | 旧教师端（907 行） | 保留至教师端迁移完成 |
| `GET /healthz` | `{"status":"ok","version":"0.8.0","llm_configured":true,"model":"deepseek-chat"}` | 不变 |

---

## 7. 验收脚本（可复制执行）

```bash
B=http://127.0.0.1:8000
T=$(curl -s -X POST $B/api/login -H 'Content-Type: application/json' \
      -d '{"username":"uicheck","password":"test123456"}' | python -c 'import sys,json;print(json.load(sys.stdin)["token"])')

curl -s $B/api/me            -H "Authorization: Bearer $T"          # {"username": "uicheck"}
curl -s $B/api/sessions      -H "Authorization: Bearer $T"          # 数组
curl -s $B/api/materials     -H "Authorization: Bearer $T"          # {"items": []}
curl -s $B/api/plugins       -H "Authorization: Bearer $T"          # {"ok": true, "plugins": [...]}
curl -s -o /dev/null -w '%{http_code}\n' $B/api/sessions            # 401（未登录）

# 检查 → 报告 → 原文
RID=$(curl -s -X POST $B/api/check -H "Authorization: Bearer $T" \
      -F 'file=@assignment/evals/zip_upload/实验报告.zip' -F route=fast -F deep=false \
      | python -c 'import sys,json;print(json.load(sys.stdin)["report_id"])')
curl -s $B/api/report/$RID/source -H "Authorization: Bearer $T" | head -c 300
```

全部命令返回 200（除明确标注的 401）即视为契约成立。

---

## 8. 变更规则

1. **只增不改**：新前端需要的字段，通过新增接口或新增可选字段解决，不改已有字段语义。
2. **不改业务**：`rules/`、`assignment/`、`pipeline.py`、鉴权逻辑在重构期间冻结。
3. **不绕过归属校验**：任何新接口都必须走 `current_user` + owner 校验（参照 `api.py:786` `_own_report`）。
4. **不把 Key 落盘**：`X-LLM-*` 只在请求生命周期内使用（`api.py:44` 中间件）。
