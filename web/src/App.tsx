import { useEffect, useState } from 'react'

/**
 * T1 只验证一件事：新工程能构建、能挂在 /app、能同源访问后端。
 * 真正的外壳与路由在 T3 落地，这里刻意不写任何业务界面。
 */
export default function App() {
  const [health, setHealth] = useState('检测中…')

  useEffect(() => {
    fetch('/healthz')
      .then((r) => r.json())
      .then((d: { status: string; version: string }) => setHealth(`${d.status} · v${d.version}`))
      .catch(() => setHealth('后端不可达'))
  }, [])

  return (
    <main className="mx-auto flex min-h-full max-w-[720px] flex-col justify-center gap-4 px-6">
      <p className="text-[11px] uppercase tracking-[0.16em] text-[var(--accent)]">Frontend 2.0</p>
      <h1 className="text-[28px] font-bold leading-tight tracking-tight">Precheck Agent · 新前端脚手架</h1>
      <p className="text-[var(--dim)]">
        React + TypeScript + Vite 已挂在 <code className="text-[var(--fg)]">/app</code>。
        旧页面仍在 <code className="text-[var(--fg)]">/</code>，随时可回退。
      </p>
      <dl className="grid grid-cols-[96px_1fr] gap-y-2 border-t border-[var(--line)] pt-4 text-[13px]">
        <dt className="text-[var(--dim)]">后端</dt>
        <dd data-testid="health">{health}</dd>
        <dt className="text-[var(--dim)]">构建基址</dt>
        <dd>/app/</dd>
      </dl>
    </main>
  )
}
