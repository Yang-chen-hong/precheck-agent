import { useRef, type KeyboardEvent } from 'react'
import { cn } from '../../lib/cn'

export type TabItem = {
  value: string
  label: string
  count?: number
}

export type TabsProps = {
  items: TabItem[]
  value: string
  onChange: (value: string) => void
  className?: string
}

/** 下划线式页签：语义差异用位置表达，不换主色。 */
export function Tabs({ items, value, onChange, className }: TabsProps) {
  const listRef = useRef<HTMLDivElement>(null)

  function onKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft') return
    event.preventDefault()
    const index = items.findIndex((item) => item.value === value)
    const step = event.key === 'ArrowRight' ? 1 : -1
    const next = (index + step + items.length) % items.length
    onChange(items[next].value)
    listRef.current?.querySelectorAll<HTMLButtonElement>('[role="tab"]')[next]?.focus()
  }

  return (
    <div
      ref={listRef}
      role="tablist"
      onKeyDown={onKeyDown}
      className={cn('flex items-center gap-1 border-b border-line', className)}
    >
      {items.map((item) => {
        const active = item.value === value
        return (
          <button
            key={item.value}
            role="tab"
            type="button"
            aria-selected={active}
            tabIndex={active ? 0 : -1}
            onClick={() => onChange(item.value)}
            className={cn(
              '-mb-px border-b-2 px-3 py-2 text-sm transition-colors duration-[var(--dur)] ease-soft focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60',
              active
                ? 'border-accent text-fg'
                : 'border-transparent text-dim hover:border-line2 hover:text-fg',
            )}
          >
            {item.label}
            {typeof item.count === 'number' && (
              <span className={cn('ml-1.5 text-xs tabular-nums', active ? 'text-accent' : 'text-weak')}>
                {item.count}
              </span>
            )}
          </button>
        )
      })}
    </div>
  )
}
