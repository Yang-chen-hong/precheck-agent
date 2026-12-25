import { useState } from 'react'
import { NavLink, Outlet, useNavigate } from 'react-router-dom'
import { Button, Sheet } from '../ui'
import { api } from '../../api/client'
import { clearSession, readSession } from '../../lib/auth'
import { providerLabel, readLlm } from '../../lib/llm'
import { cn } from '../../lib/cn'

const groups = [
  {
    title: '工作空间',
    items: [
      { to: '/app', label: '工作台', short: '工作', end: true },
      { to: '/app/checks', label: '检查历史', short: '历史' },
    ],
  },
  {
    title: '学习工具',
    items: [
      { to: '/app/materials', label: '资料库', short: '资料' },
      { to: '/app/schedule', label: '课表', short: '课表' },
      { to: '/app/mistakes', label: '错题复盘', short: '错题' },
    ],
  },
]

function NavItems({ collapsed = false, onNavigate }: { collapsed?: boolean; onNavigate?: () => void }) {
  return (
    <nav className="flex flex-col gap-5">
      {groups.map((group) => (
        <div key={group.title}>
          {!collapsed && (
            <p className="px-2 pb-1.5 text-xxs font-semibold uppercase tracking-[0.12em] text-weak">
              {group.title}
            </p>
          )}
          <div className="flex flex-col gap-0.5">
            {group.items.map((item) => (
              <NavLink
                key={item.to}
                to={item.to}
                end={item.end}
                onClick={onNavigate}
                className={({ isActive }) =>
                  cn(
                    'rounded-ctl py-1.5 text-sm transition-colors duration-[var(--dur)] ease-soft',
                    collapsed ? 'px-2 text-center text-xs' : 'px-2.5',
                    isActive ? 'bg-accent-soft text-accent' : 'text-dim hover:bg-panel2 hover:text-fg',
                  )
                }
              >
                {collapsed ? item.short : item.label}
              </NavLink>
            ))}
          </div>
        </div>
      ))}
    </nav>
  )
}

export default function AppShell() {
  const session = readSession()
  const navigate = useNavigate()
  const [collapsed, setCollapsed] = useState(false)
  const [sheetOpen, setSheetOpen] = useState(false)
  const llm = readLlm()

  async function logout() {
    try {
      await api('/api/logout', { method: 'POST' })
    } catch {
      // token 已失效也照样清本地
    }
    clearSession()
    navigate('/login', { replace: true })
  }

  return (
    <div className="flex min-h-full bg-bg">
      <aside
        className={cn(
          'hidden shrink-0 flex-col border-r border-line bg-bg2 md:flex',
          collapsed ? 'w-16' : 'w-60',
        )}
      >
        <div className="flex h-14 items-center justify-between border-b border-line px-3">
          {!collapsed && <span className="pl-1 text-sm font-semibold tracking-tight">Precheck</span>}
          <button
            type="button"
            onClick={() => setCollapsed((value) => !value)}
            aria-label={collapsed ? '展开侧栏' : '收起侧栏'}
            className="rounded-ctl px-1.5 py-1 text-dim transition-colors hover:bg-panel2 hover:text-fg"
          >
            {collapsed ? '»' : '«'}
          </button>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto px-2 py-4">
          <NavItems collapsed={collapsed} />
        </div>
        <div className="border-t border-line px-3 py-2.5 text-xxs text-weak">
          {collapsed ? 'QA' : '学术质量检查'}
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-14 shrink-0 items-center gap-3 border-b border-line px-4 md:px-6">
          <Button
            size="sm"
            variant="ghost"
            className="md:hidden"
            aria-label="打开导航"
            onClick={() => setSheetOpen(true)}
          >
            ☰
          </Button>
          <span className="text-sm font-medium text-fg">{session?.user ?? '未登录'}</span>
          <div className="ml-auto flex items-center gap-3">
            <div className="hidden items-center gap-2 rounded-full border border-line px-2.5 py-1 sm:flex">
              <span className={cn('size-1.5 rounded-full', llm.key ? 'bg-success' : 'bg-weak')} />
              <span className="text-xxs text-dim">AI 服务</span>
              <span className="text-xxs text-fg">
                {llm.key ? `${providerLabel(llm.base)} · ${llm.model}` : '服务端默认'}
              </span>
            </div>
            <div className="flex items-center gap-1">
              <Button size="sm" variant="ghost" onClick={() => navigate('/settings')}>
                设置
              </Button>
              <Button size="sm" variant="ghost" onClick={logout}>
                退出
              </Button>
            </div>
          </div>
        </header>
        <main className="min-w-0 flex-1 px-4 py-6 md:px-8">
          <Outlet />
        </main>
      </div>

      <Sheet open={sheetOpen} onClose={() => setSheetOpen(false)} title="导航" side="left">
        <NavItems onNavigate={() => setSheetOpen(false)} />
      </Sheet>
    </div>
  )
}
