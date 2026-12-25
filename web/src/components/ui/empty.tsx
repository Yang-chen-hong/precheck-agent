import type { ReactNode } from 'react'
import { cn } from '../../lib/cn'

export type EmptyProps = {
  title: string
  desc?: string
  /** 主动作：空态必须给出下一步，不允许只写"暂无数据" */
  action?: ReactNode
  className?: string
}

export function Empty({ title, desc, action, className }: EmptyProps) {
  return (
    <div
      className={cn(
        'flex flex-col items-center gap-2 rounded-card border border-dashed border-line2 px-6 py-10 text-center',
        className,
      )}
    >
      <svg
        aria-hidden
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.4"
        className="mb-1 size-6 text-weak"
      >
        <path d="M3 13h4l1.5 2h7L17 13h4" strokeLinecap="round" strokeLinejoin="round" />
        <path d="M5 13V6.5A1.5 1.5 0 0 1 6.5 5h11A1.5 1.5 0 0 1 19 6.5V13" strokeLinecap="round" />
      </svg>
      <p className="text-h3 font-medium text-fg">{title}</p>
      {desc && <p className="max-w-[46ch] text-sm text-dim">{desc}</p>}
      {action && <div className="mt-2">{action}</div>}
    </div>
  )
}
