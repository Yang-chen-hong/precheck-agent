import { useState, type FormEvent } from 'react'
import { Navigate, useNavigate, useSearchParams } from 'react-router-dom'
import { Button, Card, CardBody, Input } from '../../components/ui'
import { api } from '../../api/client'
import { readSession, writeSession, type Role } from '../../lib/auth'
import { cn } from '../../lib/cn'

type Mode = 'login' | 'register'

type AuthResult = { token: string; username: string }

const roleLabels: Record<Role, string> = { student: '学生', teacher: '教师' }

export default function LoginPage() {
  const navigate = useNavigate()
  const [params] = useSearchParams()
  const [mode, setMode] = useState<Mode>('login')
  const [role, setRole] = useState<Role>(params.get('role') === 'teacher' ? 'teacher' : 'student')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const session = readSession()

  if (session) return <Navigate to="/app" replace />

  async function submit(event: FormEvent) {
    event.preventDefault()
    setError('')

    if (!username.trim()) {
      setError('请填写用户名')
      return
    }
    if (password.length < 6) {
      setError('密码至少 6 位')
      return
    }
    if (mode === 'register' && password !== confirm) {
      setError('两次输入的密码不一致')
      return
    }

    setBusy(true)
    try {
      const path = mode === 'login' ? '/api/login' : '/api/register'
      const data = await api<AuthResult>(path, {
        json: { username: username.trim(), password },
        auth: false,
      })
      writeSession({ token: data.token, user: data.username, role })
      if (role === 'teacher') {
        // 整页跳转交给服务端决定新旧教师端：PRECHECK_WEB=next 时返回新前端，否则仍是旧页
        window.location.assign('/teacher')
      } else {
        navigate('/app', { replace: true })
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : '登录失败，请重试')
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="flex min-h-full flex-col bg-bg">
      <header className="mx-auto flex h-16 w-full max-w-[1200px] items-center px-6">
        <button
          type="button"
          onClick={() => navigate('/')}
          className="flex items-center gap-2.5 rounded-ctl focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
        >
          <span className="grid size-7 place-items-center rounded-ctl bg-accent text-xs font-bold text-accent-fg">
            P
          </span>
          <span className="text-sm font-semibold tracking-tight">Precheck Agent</span>
        </button>
      </header>

      <main className="flex flex-1 items-start justify-center px-6 pb-20 pt-6 sm:pt-12">
        <div className="w-full max-w-[400px]">
          <h1 className="text-h1 font-semibold tracking-tight text-fg">
            {mode === 'login' ? '登录' : '创建账号'}
          </h1>
          <p className="mt-2 text-sm text-dim">
            {mode === 'login'
              ? '登录后进入你的检查工作台。'
              : '注册后即可上传提交包做第一次预检。'}
          </p>

          <Card className="mt-6">
            <CardBody className="flex flex-col gap-4">
              <div className="flex items-center gap-1 rounded-ctl border border-line bg-panel2 p-1">
                {(['student', 'teacher'] as Role[]).map((item) => (
                  <button
                    key={item}
                    type="button"
                    aria-pressed={role === item}
                    onClick={() => setRole(item)}
                    className={cn(
                      'flex-1 rounded-[6px] px-3 py-1.5 text-xs transition-colors duration-[var(--dur)] ease-soft',
                      role === item ? 'bg-panel text-fg shadow-1' : 'text-dim hover:text-fg',
                    )}
                  >
                    {roleLabels[item]}
                  </button>
                ))}
              </div>

              <form onSubmit={submit} className="flex flex-col gap-4">
                <Input
                  label="用户名"
                  value={username}
                  onChange={(event) => setUsername(event.target.value)}
                  autoComplete="username"
                  placeholder="输入用户名"
                />
                <Input
                  label="密码"
                  type="password"
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                  autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
                  placeholder="至少 6 位"
                />
                {mode === 'register' && (
                  <Input
                    label="确认密码"
                    type="password"
                    value={confirm}
                    onChange={(event) => setConfirm(event.target.value)}
                    autoComplete="new-password"
                    placeholder="再输入一次"
                  />
                )}

                {error && <p className="text-xs text-danger">{error}</p>}

                <Button type="submit" variant="primary" block loading={busy}>
                  {mode === 'login' ? '登录' : '注册并登录'}
                </Button>
              </form>

              <div className="flex items-center justify-between text-xs">
                <button
                  type="button"
                  onClick={() => {
                    setMode(mode === 'login' ? 'register' : 'login')
                    setError('')
                  }}
                  className="text-dim transition-colors hover:text-fg"
                >
                  {mode === 'login' ? '没有账号？注册' : '已有账号？登录'}
                </button>
                <button
                  type="button"
                  onClick={() => navigate('/')}
                  className="text-accent underline underline-offset-4"
                >
                  返回首页
                </button>
              </div>
            </CardBody>
          </Card>

          <p className="mt-4 text-center text-xxs text-weak">
            {role === 'teacher' ? '教师身份进入教师工作台。' : '登录状态保留 7 天，到期后需重新登录。'}
          </p>
        </div>
      </main>
    </div>
  )
}
