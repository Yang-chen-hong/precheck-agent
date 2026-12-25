import { readSession } from '../lib/auth'

export class ApiError extends Error {
  status: number

  constructor(status: number, message: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

type Options = {
  method?: string
  json?: unknown
  form?: FormData
  /** 默认带 Authorization；登录/注册显式置 false */
  auth?: boolean
  signal?: AbortSignal
}

/** 同源请求的唯一入口：统一错误体（{detail}）与鉴权头，页面里不再各自写 fetch。 */
export async function api<T>(path: string, options: Options = {}): Promise<T> {
  const { json, form, auth = true, signal } = options
  const method = options.method ?? (json !== undefined || form ? 'POST' : 'GET')

  const headers: Record<string, string> = {}
  const session = auth ? readSession() : null
  if (session) headers.Authorization = `Bearer ${session.token}`

  let body: BodyInit | undefined
  if (json !== undefined) {
    headers['Content-Type'] = 'application/json'
    body = JSON.stringify(json)
  } else if (form) {
    body = form
  }

  const response = await fetch(path, { method, headers, body, signal })

  if (!response.ok) {
    let message = `请求失败（HTTP ${response.status}）`
    try {
      const data: unknown = await response.json()
      if (data && typeof data === 'object' && 'detail' in data && typeof data.detail === 'string') {
        message = data.detail
      }
    } catch {
      // 错误体不是 JSON 时保留 HTTP 状态文案
    }
    throw new ApiError(response.status, message)
  }

  const type = response.headers.get('content-type') ?? ''
  if (!type.includes('application/json')) return (await response.text()) as T
  return (await response.json()) as T
}
