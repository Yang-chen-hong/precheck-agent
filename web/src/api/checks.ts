import { api, ApiError } from './client'
import { readSession } from '../lib/auth'

export type Severity = 'critical' | 'warning' | 'suggestion'

export type Finding = {
  rule_id: string
  severity: Severity
  desc: string
  status: string
  evidence: string
  check_type: string
  plain?: string
  fix?: string
  violated: boolean
}

export type CheckStats = {
  total: number
  violated: number
  critical: number
  warning: number
  suggestion: number
  passed: number
  skipped: number
}

export type Verdict = {
  rule: string
  verdict: string
  confidence?: number
  evidence?: string
}

export type CheckResult = {
  report_id: string
  report_url: string
  verdicts: Verdict[]
  route: string
  route_note?: string
  ran_llm: boolean
  session_id: string
  thread_id?: string
  stats: CheckStats
  findings: Finding[]
  zip: string
}

export type SessionBrief = {
  session_id: string
  zip_name: string
  created_at: number
  report_id: string | null
  checks: number
  critical: number
  warning: number
  suggestion: number
}

export type SessionMessage =
  | { role: 'me'; text: string }
  | { role: 'result'; data: CheckResult }
  | { role: 'bot'; text: string; chips?: string[]; source?: string }

export type CheckOptions = {
  deep?: boolean
  route?: 'off' | 'safe' | 'fast'
}

export type CheckStage = 'parse' | 'requirements' | 'evidence' | 'judge'

export type StageEvent = {
  stage: CheckStage
  status: 'start' | 'done'
  detail?: string
}

export type StreamDone = {
  done: true
  report_id: string
  report_url: string
  session_id: string
  stats: CheckStats
  ran_llm: boolean
  route_note?: string
}

export function listSessions(): Promise<SessionBrief[]> {
  return api<SessionBrief[]>('/api/sessions')
}

/** 唯一的上传入口：一次只提交一个 .zip，deep 由用户显式开关决定。 */
export function runCheck(file: File, options: CheckOptions = {}): Promise<CheckResult> {
  const form = new FormData()
  form.append('file', file)
  form.append('route', options.route ?? 'fast')
  form.append('deep', options.deep ? 'true' : 'false')
  return api<CheckResult>('/api/check', { form })
}

/**
 * 阶段事件版本：与 /api/check 同一份后端逻辑，只是把 parse → requirements → evidence → judge
 * 推给前端。EventSource 不能带 Authorization，这里用 fetch + ReadableStream 自己拆帧。
 */
export async function runCheckStream(
  file: File,
  options: CheckOptions,
  onStage: (event: StageEvent) => void,
  signal?: AbortSignal,
): Promise<StreamDone> {
  const form = new FormData()
  form.append('file', file)
  form.append('route', options.route ?? 'fast')
  form.append('deep', options.deep ? 'true' : 'false')

  const session = readSession()
  const response = await fetch('/api/check/stream', {
    method: 'POST',
    headers: session ? { Authorization: `Bearer ${session.token}` } : undefined,
    body: form,
    signal,
  })

  if (!response.ok) {
    let message = `请求失败（HTTP ${response.status}）`
    try {
      const data: unknown = await response.json()
      if (data && typeof data === 'object' && 'detail' in data && typeof data.detail === 'string') {
        message = data.detail
      }
    } catch {
      // 非 JSON 错误体
    }
    throw new ApiError(response.status, message)
  }

  const reader = response.body?.getReader()
  if (!reader) throw new ApiError(0, '浏览器不支持流式读取，请换一个浏览器')

  const decoder = new TextDecoder()
  let buffer = ''
  let result: StreamDone | null = null

  while (true) {
    const { value, done } = await reader.read()
    if (done) break
    buffer += decoder.decode(value, { stream: true })
    const frames = buffer.split('\n\n')
    buffer = frames.pop() ?? ''
    for (const frame of frames) {
      const line = frame.split('\n').find((item) => item.startsWith('data: '))
      if (!line) continue
      const payload = JSON.parse(line.slice(6)) as
        | StageEvent
        | StreamDone
        | { error: { status: number; detail: string } }
      if ('error' in payload) {
        throw new ApiError(payload.error.status, payload.error.detail)
      }
      if ('done' in payload) result = payload
      else onStage(payload)
    }
  }

  if (!result) throw new ApiError(0, '连接中断，可重试')
  return result
}

export function sessionMessages(
  sessionId: string,
): Promise<{ session_id: string; zip_name: string; messages: SessionMessage[] }> {
  return api(`/api/session/${sessionId}/messages`)
}

export function deleteSession(sessionId: string): Promise<{ ok: boolean }> {
  return api(`/api/session/${sessionId}`, { method: 'DELETE' })
}

export function reportMarkdown(reportId: string): Promise<string> {
  return api<string>(`/api/report/${reportId}`)
}

export type SourceDoc = { index: number; name: string; length: number; preview: string }

export type SourceSpan = { doc: number; start: number; end: number; quote: string }

export type SourceIndex = {
  documents: SourceDoc[]
  spans: Record<string, SourceSpan>
  hints: Record<string, number>
  total_chars: number
}

export type SourceWindow = {
  index: number
  name: string
  text: string
  start: number
  end: number
  total: number
  quote?: string
}

/** 原文快照索引：spans 是精确偏移，hints 只到文件（前端不许自己找位置）。 */
export function sourceIndex(reportId: string): Promise<SourceIndex> {
  return api<SourceIndex>(`/api/report/${reportId}/source`)
}

export function sourceWindow(
  reportId: string,
  index: number,
  options: { start?: number; end?: number; context?: number } = {},
): Promise<SourceWindow> {
  const params = new URLSearchParams()
  if (typeof options.start === 'number') params.set('start', String(options.start))
  if (typeof options.end === 'number') params.set('end', String(options.end))
  params.set('context', String(options.context ?? 600))
  return api<SourceWindow>(`/api/report/${reportId}/source/${index}?${params.toString()}`)
}

/** 从 /api/session/{sid}/messages 里取最后一次检查结果（历史消息只有 report_url）。 */
export function lastResult(messages: SessionMessage[]): CheckResult | null {
  for (let index = messages.length - 1; index >= 0; index -= 1) {
    const message = messages[index]
    if (message.role === 'result') return message.data
  }
  return null
}

export function reportIdOf(result: CheckResult): string {
  if (result.report_id) return result.report_id
  const matched = /\/api\/report\/([A-Za-z0-9_-]+)/.exec(result.report_url ?? '')
  return matched ? matched[1] : ''
}
