import { useEffect, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { cn } from '../../lib/cn'

export type SheetProps = {
  open: boolean
  onClose: () => void
  title?: string
  side?: 'left' | 'right'
  footer?: ReactNode
  children?: ReactNode
}

/** 侧滑抽屉：移动端导航与筛选面板，不另起一套视觉。 */
export function Sheet({ open, onClose, title, side = 'right', footer, children }: SheetProps) {
  useEffect(() => {
    if (!open) return
    function onKey(event: KeyboardEvent) {
      if (event.key === 'Escape') onClose()
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [open, onClose])

  if (!open) return null

  return createPortal(
    <div className="fixed inset-0 z-50 flex">
      <div className="anim-fade absolute inset-0 bg-scrim" onClick={onClose} aria-hidden />
      <div
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className={cn(
          'relative flex w-[320px] max-w-[86vw] flex-col border-line2 bg-panel shadow-pop',
          side === 'right' ? 'anim-slide-left ml-auto border-l' : 'anim-slide-right border-r',
        )}
      >
        <div className="flex items-center justify-between gap-3 border-b border-line px-4 py-3">
          <h2 className="text-h3 font-semibold text-fg">{title}</h2>
          <button
            type="button"
            onClick={onClose}
            aria-label="关闭"
            className="rounded-ctl px-2 py-1 text-dim transition-colors hover:bg-panel2 hover:text-fg"
          >
            ✕
          </button>
        </div>
        <div className="min-h-0 flex-1 overflow-y-auto px-4 py-4">{children}</div>
        {footer && <div className="border-t border-line px-4 py-3">{footer}</div>}
      </div>
    </div>,
    document.body,
  )
}
