import { useState, type ReactNode } from 'react'
import { cn } from '../../lib/cn'

export type ReportLayoutProps = {
  left: ReactNode
  middle: ReactNode
  right: ReactNode
}

/** 中列可拖拽的档位宽度（用类名而不是内联样式，拖动时按档位吸附）。 */
const widths = ['xl:w-[320px]', 'xl:w-[400px]', 'xl:w-[480px]', 'xl:w-[560px]', 'xl:w-[640px]']

/**
 * 报告三栏：左 280 固定，中列可拖拽调宽，右列占剩余空间。
 * 窄屏（<1280）不横向挤压，降级为「判定 / 原文」两个视图切换。
 */
export function ReportLayout({ left, middle, right }: ReportLayoutProps) {
  const [step, setStep] = useState(1)
  const [view, setView] = useState<'judge' | 'source'>('judge')

  function startDrag(event: React.MouseEvent) {
    event.preventDefault()
    const startX = event.clientX
    const startStep = step

    function onMove(moveEvent: MouseEvent) {
      const delta = Math.round((moveEvent.clientX - startX) / 80)
      setStep(Math.min(widths.length - 1, Math.max(0, startStep + delta)))
    }
    function onUp() {
      window.removeEventListener('mousemove', onMove)
      window.removeEventListener('mouseup', onUp)
    }
    window.addEventListener('mousemove', onMove)
    window.addEventListener('mouseup', onUp)
  }

  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-center gap-1 rounded-ctl border border-line bg-panel2 p-1 xl:hidden">
        {(
          [
            { id: 'judge', label: '判定' },
            { id: 'source', label: '原文' },
          ] as const
        ).map((item) => (
          <button
            key={item.id}
            type="button"
            onClick={() => setView(item.id)}
            className={cn(
              'flex-1 rounded-[6px] px-3 py-1.5 text-xs transition-colors duration-[var(--dur)] ease-soft',
              view === item.id ? 'bg-panel text-fg shadow-1' : 'text-dim hover:text-fg',
            )}
          >
            {item.label}
          </button>
        ))}
      </div>

      <div className="flex min-h-[560px] flex-col overflow-hidden rounded-card border border-line bg-panel xl:flex-row xl:items-stretch">
        <aside
          className={cn(
            'border-b border-line xl:w-[280px] xl:shrink-0 xl:border-b-0 xl:border-r',
            view === 'judge' ? 'block' : 'hidden xl:block',
          )}
        >
          <div className="max-h-72 overflow-y-auto xl:h-full xl:max-h-[720px]">{left}</div>
        </aside>

        <section
          className={cn(
            'min-w-0 border-line xl:shrink-0',
            widths[step],
            view === 'judge' ? 'block' : 'hidden xl:block',
          )}
        >
          <div className="h-full max-h-[720px] overflow-y-auto">{middle}</div>
        </section>

        <div
          role="separator"
          aria-orientation="vertical"
          aria-label="拖动调整判定栏宽度"
          onMouseDown={startDrag}
          className="hidden w-1 shrink-0 cursor-col-resize bg-line transition-colors hover:bg-accent/40 xl:block"
        />

        <section
          className={cn(
            'min-w-0 flex-1 border-line xl:border-l',
            view === 'source' ? 'block' : 'hidden xl:block',
          )}
        >
          <div className="h-full max-h-[720px] overflow-y-auto">{right}</div>
        </section>
      </div>
    </div>
  )
}
