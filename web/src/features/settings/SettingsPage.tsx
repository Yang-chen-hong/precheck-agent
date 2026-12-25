import { useState, type FormEvent } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardDesc,
  CardFooter,
  CardHeader,
  CardTitle,
  Input,
  Tabs,
  useToast,
} from '../../components/ui'
import { PageHeader } from '../../components/layout/PageHeader'
import { api } from '../../api/client'
import { clearSession, readSession, writeSession } from '../../lib/auth'
import { clearLlm, llmHeaders, providerLabel, providerOfBase, providers, readLlm, writeLlm } from '../../lib/llm'
import { cn } from '../../lib/cn'

type TabValue = 'profile' | 'model' | 'security'

const tabs = [
  { value: 'profile', label: '个人资料' },
  { value: 'model', label: 'AI 模型' },
  { value: 'security', label: '安全' },
]

export default function SettingsPage() {
  const navigate = useNavigate()
  const toast = useToast()
  const session = readSession()

  const [tab, setTab] = useState<TabValue>('model')

  const [initial] = useState(() => readLlm())
  const [key, setKey] = useState(initial.key)
  const [base, setBase] = useState(initial.base)
  const [model, setModel] = useState(initial.model)
  const [testing, setTesting] = useState(false)

  const [oldPassword, setOldPassword] = useState('')
  const [newPassword, setNewPassword] = useState('')
  const [confirmPassword, setConfirmPassword] = useState('')
  const [changing, setChanging] = useState(false)

  const activeProvider = providerOfBase(base)

  function useProvider(id: (typeof providers)[number]['id']) {
    const found = providers.find((item) => item.id === id)
    if (!found) return
    if (found.base) setBase(found.base)
    if (found.model) setModel(found.model)
  }

  async function testConnection() {
    if (!key.trim()) {
      toast({ title: '先填写 API Key', desc: '未填写时会退回服务端默认配置，无法验证你自己的 Key。', tone: 'info' })
      return
    }
    setTesting(true)
    try {
      const data = await api<{ ok: boolean; reply: string }>('/api/llm/test', {
        method: 'POST',
        headers: llmHeaders({ key, base, model }),
      })
      toast({ title: '连接正常', desc: data.reply || '模型已返回响应', tone: 'success' })
    } catch (err) {
      toast({
        title: '连接失败',
        desc: err instanceof Error ? err.message : '请检查 Key、Base URL 与模型名',
        tone: 'danger',
      })
    } finally {
      setTesting(false)
    }
  }

  function saveModel() {
    writeLlm({ key, base, model })
    toast({ title: '已保存到这台浏览器', desc: `${providerLabel(base)} · ${model || '默认模型'}`, tone: 'success' })
  }

  function resetModel() {
    clearLlm()
    const next = readLlm()
    setKey(next.key)
    setBase(next.base)
    setModel(next.model)
    toast({ title: '已清除本地模型配置', desc: '之后会使用服务端默认模型。', tone: 'neutral' })
  }

  async function changePassword(event: FormEvent) {
    event.preventDefault()
    if (newPassword.length < 6) {
      toast({ title: '新密码至少 6 位', tone: 'danger' })
      return
    }
    if (newPassword !== confirmPassword) {
      toast({ title: '两次输入的新密码不一致', tone: 'danger' })
      return
    }
    setChanging(true)
    try {
      const data = await api<{ ok: boolean; token: string; username: string }>('/api/password', {
        json: { old_password: oldPassword, new_password: newPassword },
      })
      writeSession({ token: data.token, user: data.username, role: session?.role ?? 'student' })
      setOldPassword('')
      setNewPassword('')
      setConfirmPassword('')
      toast({ title: '密码已更新', desc: '其他设备上的登录已失效。', tone: 'success' })
    } catch (err) {
      toast({ title: '修改失败', desc: err instanceof Error ? err.message : '请检查原密码', tone: 'danger' })
    } finally {
      setChanging(false)
    }
  }

  async function logout() {
    try {
      await api('/api/logout', { method: 'POST' })
    } catch {
      // 本地照常清理
    }
    clearSession()
    navigate('/login', { replace: true })
  }

  return (
    <div className="min-h-full bg-bg">
      <header className="mx-auto flex h-14 w-full max-w-[1200px] items-center justify-between px-6">
        <button
          type="button"
          onClick={() => navigate('/app')}
          className="flex items-center gap-2.5 rounded-ctl focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
        >
          <span className="grid size-7 place-items-center rounded-ctl bg-accent text-xs font-bold text-accent-fg">
            P
          </span>
          <span className="text-sm font-semibold tracking-tight">Precheck Agent</span>
        </button>
        <Button size="sm" variant="ghost" onClick={() => navigate('/app')}>
          返回工作台
        </Button>
      </header>

      <main className="mx-auto flex w-full max-w-[720px] flex-col gap-6 px-6 pb-16 pt-4">
        <PageHeader title="设置" desc="个人资料、AI 模型与账号安全。" />
        <Tabs items={tabs} value={tab} onChange={(value) => setTab(value as TabValue)} />

        {tab === 'profile' && (
          <Card>
            <CardHeader>
              <div>
                <CardTitle>账号</CardTitle>
                <CardDesc className="mt-1">账号信息由服务端保存，密码不存明文。</CardDesc>
              </div>
              <Badge tone="neutral">{session?.role === 'teacher' ? '教师' : '学生'}</Badge>
            </CardHeader>
            <CardBody className="flex flex-col gap-3 text-sm">
              <div className="flex items-center justify-between border-b border-line pb-3">
                <span className="text-dim">用户名</span>
                <span className="text-fg">{session?.user ?? '未登录'}</span>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-dim">身份</span>
                <span className="text-fg">{session?.role === 'teacher' ? '教师' : '学生'}</span>
              </div>
            </CardBody>
            <CardFooter>
              <Button size="sm" variant="danger" onClick={logout}>
                退出登录
              </Button>
            </CardFooter>
          </Card>
        )}

        {tab === 'model' && (
          <Card>
            <CardHeader>
              <div>
                <CardTitle>AI 模型</CardTitle>
                <CardDesc className="mt-1">
                  不填则使用服务端默认模型。密钥只保存在这台设备，请求时随 X-LLM-Key 头传给服务端，仅用于本次调用。
                </CardDesc>
              </div>
              <Badge tone={key ? 'success' : 'neutral'} dot>
                {key ? '已配置' : '服务端默认'}
              </Badge>
            </CardHeader>
            <CardBody className="flex flex-col gap-4">
              <div className="flex items-center gap-1 rounded-ctl border border-line bg-panel2 p-1">
                {providers.map((item) => (
                  <button
                    key={item.id}
                    type="button"
                    aria-pressed={activeProvider === item.id}
                    onClick={() => useProvider(item.id)}
                    className={cn(
                      'flex-1 rounded-[6px] px-3 py-1.5 text-xs transition-colors duration-[var(--dur)] ease-soft',
                      activeProvider === item.id ? 'bg-panel text-fg shadow-1' : 'text-dim hover:text-fg',
                    )}
                  >
                    {item.label}
                  </button>
                ))}
              </div>

              <Input
                label="Base URL"
                value={base}
                onChange={(event) => setBase(event.target.value)}
                hint="通常是 /v1 结尾的兼容地址。"
              />
              <Input
                label="模型名"
                value={model}
                onChange={(event) => setModel(event.target.value)}
                hint="例如 deepseek-chat、gpt-4o-mini。"
              />
              <Input
                label="API Key"
                type="password"
                value={key}
                onChange={(event) => setKey(event.target.value)}
                placeholder="sk-…"
                autoComplete="off"
                hint="留空表示使用服务端默认配置。"
              />
            </CardBody>
            <CardFooter className="justify-between">
              <Button size="sm" variant="ghost" onClick={resetModel}>
                清除
              </Button>
              <div className="flex items-center gap-2">
                <Button size="sm" onClick={testConnection} loading={testing}>
                  测试连接
                </Button>
                <Button size="sm" variant="primary" onClick={saveModel}>
                  保存
                </Button>
              </div>
            </CardFooter>
          </Card>
        )}

        {tab === 'security' && (
          <Card>
            <CardHeader>
              <div>
                <CardTitle>修改密码</CardTitle>
                <CardDesc className="mt-1">改密后其他设备上的登录会立即失效。</CardDesc>
              </div>
            </CardHeader>
            <CardBody>
              <form onSubmit={changePassword} className="flex flex-col gap-4">
                <Input
                  label="当前密码"
                  type="password"
                  value={oldPassword}
                  onChange={(event) => setOldPassword(event.target.value)}
                  autoComplete="current-password"
                />
                <Input
                  label="新密码"
                  type="password"
                  value={newPassword}
                  onChange={(event) => setNewPassword(event.target.value)}
                  autoComplete="new-password"
                  hint="至少 6 位。"
                />
                <Input
                  label="确认新密码"
                  type="password"
                  value={confirmPassword}
                  onChange={(event) => setConfirmPassword(event.target.value)}
                  autoComplete="new-password"
                />
                <div className="flex justify-end">
                  <Button type="submit" variant="primary" loading={changing}>
                    更新密码
                  </Button>
                </div>
              </form>
            </CardBody>
          </Card>
        )}
      </main>
    </div>
  )
}
