import type { ReactNode } from 'react'

/** 页面标题区：标题 + 一句话说明 + 右侧主操作。全站唯一写法。 */
export function PageHeader({
  title,
  desc,
  actions,
}: {
  title: string
  desc?: string
  actions?: ReactNode
}) {
  return (
    <div className="flex flex-wrap items-end justify-between gap-3 border-b border-line pb-4">
      <div className="min-w-0">
        <h1 className="text-h2 font-semibold text-fg">{title}</h1>
        {desc && <p className="mt-1 text-sm text-dim">{desc}</p>}
      </div>
      {actions && <div className="flex flex-wrap items-center gap-2">{actions}</div>}
    </div>
  )
}
