import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { cn } from '../../lib/cn'

export type ToastTone = 'neutral' | 'success' | 'danger' | 'info'

export type ToastInput = {
  title: string
  desc?: string
  tone?: ToastTone
  /** 毫秒，默认 3200 */
  duration?: number
}

type ToastItem = ToastInput & { id: number }

const tones: Record<ToastTone, string> = {
  neutral: 'border-line2',
  success: 'border-success/40',
  danger: 'border-danger/40',
  info: 'border-info/40',
}

const dots: Record<ToastTone, string> = {
  neutral: 'bg-weak',
  success: 'bg-success',
  danger: 'bg-danger',
  info: 'bg-info',
}

const ToastContext = createContext<(toast: ToastInput) => void>(() => {})

export function useToast() {
  return useContext(ToastContext)
}

function ToastCard({ item, onDone }: { item: ToastItem; onDone: (id: number) => void }) {
  useEffect(() => {
    const timer = window.setTimeout(() => onDone(item.id), item.duration ?? 3200)
    return () => window.clearTimeout(timer)
  }, [item.id, item.duration, onDone])

  const tone = item.tone ?? 'neutral'

  return (
    <div
      role="status"
      className={cn(
        'anim-pop flex items-start gap-2.5 rounded-card border bg-panel px-4 py-3 shadow-pop',
        tones[tone],
      )}
    >
      <span aria-hidden className={cn('mt-1.5 size-1.5 shrink-0 rounded-full', dots[tone])} />
      <div className="min-w-0 flex-1">
        <p className="text-sm font-medium text-fg">{item.title}</p>
        {item.desc && <p className="mt-0.5 break-words text-xs text-dim">{item.desc}</p>}
      </div>
      <button
        type="button"
        onClick={() => onDone(item.id)}
        aria-label="关闭提示"
        className="rounded-ctl px-1 text-dim transition-colors hover:text-fg"
      >
        ✕
      </button>
    </div>
  )
}

export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<ToastItem[]>([])
  const seq = useRef(0)

  const remove = useCallback((id: number) => {
    setItems((prev) => prev.filter((item) => item.id !== id))
  }, [])

  const push = useCallback((toast: ToastInput) => {
    seq.current += 1
    const id = seq.current
    setItems((prev) => [...prev.slice(-2), { ...toast, id }])
  }, [])

  const value = useMemo(() => push, [push])

  return (
    <ToastContext.Provider value={value}>
      {children}
      <div
        aria-live="polite"
        className="pointer-events-none fixed bottom-4 right-4 z-[60] flex w-[320px] max-w-[calc(100vw-2rem)] flex-col gap-2"
      >
        {items.map((item) => (
          <div key={item.id} className="pointer-events-auto">
            <ToastCard item={item} onDone={remove} />
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  )
}
