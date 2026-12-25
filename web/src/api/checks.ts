import { api } from './client'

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
