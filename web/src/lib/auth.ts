/** 登录态：三个 key 与旧前端完全一致，迁移期间不能让用户"莫名掉登录"。 */
export type Role = 'student' | 'teacher'

export type Session = {
  token: string
  user: string
  role: Role
}

const KEYS = { token: 'pk_token', user: 'pk_user', role: 'pk_role' } as const

export function readSession(): Session | null {
  const token = localStorage.getItem(KEYS.token)
  const user = localStorage.getItem(KEYS.user)
  if (!token || !user) return null
  const role: Role = localStorage.getItem(KEYS.role) === 'teacher' ? 'teacher' : 'student'
  return { token, user, role }
}

export function writeSession(session: Session): void {
  localStorage.setItem(KEYS.token, session.token)
  localStorage.setItem(KEYS.user, session.user)
  localStorage.setItem(KEYS.role, session.role)
}

export function clearSession(): void {
  localStorage.removeItem(KEYS.token)
  localStorage.removeItem(KEYS.user)
  localStorage.removeItem(KEYS.role)
}
