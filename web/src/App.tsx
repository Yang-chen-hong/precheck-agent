import { useEffect, useState } from 'react'
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom'
import UiGallery from './dev/UiGallery'

/** 占位首页：只验证同源后端可达。T3 会把它换成真正的门户与工作台外壳。 */
function Scaffold() {
  const [health, setHealth] = useState('检测中…')

  useEffect(() => {
    fetch('/healthz')
      .then((r) => r.json())
      .then((d: { status: string; version: string }) => setHealth(`${d.status} · v${d.version}`))
      .catch(() => setHealth('后端不可达'))
  }, [])

  return (
    <main className="mx-auto flex min-h-full max-w-[720px] flex-col justify-center gap-4 px-6">
      <p className="text-xxs font-semibold uppercase tracking-[0.16em] text-accent">Frontend 2.0</p>
      <h1 className="text-h1 font-semibold tracking-tight">Precheck Agent · 新前端脚手架</h1>
      <p className="text-sm text-dim">
        React + TypeScript + Vite 已挂在 <code className="font-mono text-fg">/app</code>。旧页面仍在{' '}
        <code className="font-mono text-fg">/</code>，随时可回退。
      </p>
      <dl className="grid grid-cols-[96px_1fr] gap-y-2 border-t border-line pt-4 text-sm">
        <dt className="text-dim">后端</dt>
        <dd data-testid="health">{health}</dd>
        <dt className="text-dim">构建基址</dt>
        <dd>/app/</dd>
        <dt className="text-dim">组件总览</dt>
        <dd>
          <a className="text-accent underline underline-offset-4" href="/app/dev/ui">
            /app/dev/ui
          </a>
        </dd>
      </dl>
    </main>
  )
}

export default function App() {
  return (
    <BrowserRouter basename="/app">
      <Routes>
        <Route path="/" element={<Scaffold />} />
        <Route path="/dev/ui" element={<UiGallery />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </BrowserRouter>
  )
}
