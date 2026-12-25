import { useId, type InputHTMLAttributes, type TextareaHTMLAttributes } from 'react'
import { cn } from '../../lib/cn'

const control =
  'w-full rounded-ctl border bg-panel2 px-3 text-sm text-fg transition-colors placeholder:text-weak focus:outline-none focus:ring-2 focus:ring-accent/50 disabled:opacity-50'

function stateCls(error?: string) {
  return error ? 'border-danger' : 'border-line focus:border-line2'
}

export type InputProps = InputHTMLAttributes<HTMLInputElement> & {
  label?: string
  hint?: string
  error?: string
}

export function Input({ label, hint, error, id, className, ...rest }: InputProps) {
  const autoId = useId()
  const inputId = id ?? autoId
  const field = (
    <input
      id={inputId}
      aria-invalid={error ? true : undefined}
      className={cn(control, 'h-9', stateCls(error), className)}
      {...rest}
    />
  )

  if (!label && !hint && !error) return field

  return (
    <div className="flex flex-col gap-1.5">
      {label && (
        <label htmlFor={inputId} className="text-xs font-medium text-dim">
          {label}
        </label>
      )}
      {field}
      {error ? (
        <p className="text-xs text-danger">{error}</p>
      ) : hint ? (
        <p className="text-xs text-weak">{hint}</p>
      ) : null}
    </div>
  )
}

export type TextareaProps = TextareaHTMLAttributes<HTMLTextAreaElement> & {
  label?: string
  hint?: string
  error?: string
}

export function Textarea({ label, hint, error, id, className, rows = 4, ...rest }: TextareaProps) {
  const autoId = useId()
  const areaId = id ?? autoId
  const field = (
    <textarea
      id={areaId}
      rows={rows}
      aria-invalid={error ? true : undefined}
      className={cn(control, 'resize-y py-2 leading-relaxed', stateCls(error), className)}
      {...rest}
    />
  )

  if (!label && !hint && !error) return field

  return (
    <div className="flex flex-col gap-1.5">
      {label && (
        <label htmlFor={areaId} className="text-xs font-medium text-dim">
          {label}
        </label>
      )}
      {field}
      {error ? (
        <p className="text-xs text-danger">{error}</p>
      ) : hint ? (
        <p className="text-xs text-weak">{hint}</p>
      ) : null}
    </div>
  )
}
