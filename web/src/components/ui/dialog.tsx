import { useEffect, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { cn } from '../../lib/cn'

const sizes = {
  sm: 'max-w-[400px]',
  md: 'max-w-[520px]',
  lg: 'max-w-[720px]',
}

export type DialogProps = {
  open: boolean
  onClose: () => void
  title?: string
  description?: string
  footer?: ReactNode
  size?: keyof typeof sizes
  children?: ReactNode
}

export function Dialog({ open, onClose, title, description, footer, size = 'md', children }: DialogProps) {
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
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <div className="anim-fade absolute inset-0 bg-scrim" onClick={onClose} aria-hidden />
      <div
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className={cn(
          'anim-pop relative flex w-full flex-col rounded-panel border border-line2 bg-panel shadow-pop',
          sizes[size],
        )}
      >
        {(title || description) && (
          <div className="flex flex-col gap-1 border-b border-line px-6 py-4">
            {title && <h2 className="text-h3 font-semibold text-fg">{title}</h2>}
            {description && <p className="text-sm text-dim">{description}</p>}
          </div>
        )}
        <div className="px-6 py-5">{children}</div>
        {footer && (
          <div className="flex flex-wrap items-center justify-end gap-2 border-t border-line px-6 py-3">
            {footer}
          </div>
        )}
      </div>
    </div>,
    document.body,
  )
}
