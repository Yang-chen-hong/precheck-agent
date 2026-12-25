import { useRef, useState, type DragEvent } from 'react'
import { Badge, Button, Card, CardBody, CardDesc, CardFooter, CardHeader, CardTitle } from '../../components/ui'
import { cn } from '../../lib/cn'
import { formatBytes } from '../../lib/format'

export type NewCheckCardProps = {
  busy: boolean
  onStart: (file: File, options: { deep: boolean }) => void
}

export function NewCheckCard({ busy, onStart }: NewCheckCardProps) {
  const [file, setFile] = useState<File | null>(null)
  const [deep, setDeep] = useState(false)
  const [dragging, setDragging] = useState(false)
  const [error, setError] = useState('')
  const inputRef = useRef<HTMLInputElement>(null)

  function pick(next: File | null | undefined) {
    if (!next) return
    if (!next.name.toLowerCase().endsWith('.zip')) {
      setError('只支持 .zip 提交包')
      return
    }
    setError('')
    setFile(next)
  }

  function onDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault()
    setDragging(false)
    pick(event.dataTransfer.files?.[0])
  }

  return (
    <Card>
      <CardHeader>
        <div>
          <CardTitle>新建检查</CardTitle>
          <CardDesc className="mt-1">把 .zip 提交包拖进来，或选择文件后开始检查。</CardDesc>
        </div>
        <Badge tone="accent">主流程</Badge>
      </CardHeader>

      <CardBody className="flex flex-col gap-4">
        <div className="flex flex-wrap items-center gap-1 rounded-ctl border border-line bg-panel2 p-1">
          <span className="flex-1 rounded-[6px] bg-panel px-3 py-1.5 text-center text-xs text-fg shadow-1">
            提交包预检
          </span>
          <span
            className="flex-1 cursor-not-allowed rounded-[6px] px-3 py-1.5 text-center text-xs text-weak"
            title="要求对照检查在教师端接入后开放"
          >
            要求对照（后续接入）
          </span>
        </div>

        <div
          role="button"
          tabIndex={0}
          onClick={() => inputRef.current?.click()}
          onKeyDown={(event) => {
            if (event.key === 'Enter' || event.key === ' ') inputRef.current?.click()
          }}
          onDragOver={(event) => {
            event.preventDefault()
            setDragging(true)
          }}
          onDragLeave={() => setDragging(false)}
          onDrop={onDrop}
          className={cn(
            'flex cursor-pointer flex-col items-center justify-center gap-1.5 rounded-card border border-dashed px-6 py-8 text-center transition-colors duration-[var(--dur)] ease-soft focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60',
            dragging ? 'border-accent bg-accent-soft' : 'border-line2 hover:border-line2 hover:bg-panel2/40',
          )}
        >
          <p className="text-sm text-fg">{file ? file.name : '拖入 .zip，或点击选择文件'}</p>
          <p className="text-xs text-dim">
            {file ? `${formatBytes(file.size)} · 点击可重新选择` : '单个文件不超过 30 MB'}
          </p>
          <input
            ref={inputRef}
            type="file"
            accept=".zip,application/zip"
            className="hidden"
            onChange={(event) => pick(event.target.files?.[0])}
          />
        </div>

        {error && <p className="text-xs text-danger">{error}</p>}

        <button
          type="button"
          aria-pressed={deep}
          onClick={() => setDeep((value) => !value)}
          className={cn(
            'flex items-center gap-2.5 rounded-ctl border px-3 py-2 text-left transition-colors duration-[var(--dur)] ease-soft',
            deep ? 'border-accent/40 bg-accent-soft' : 'border-line bg-panel2/40 hover:border-line2',
          )}
        >
          <span
            aria-hidden
            className={cn(
              'relative h-4 w-7 shrink-0 rounded-full transition-colors',
              deep ? 'bg-accent' : 'bg-line2',
            )}
          >
            <span
              className={cn(
                'absolute top-0.5 size-3 rounded-full bg-panel transition-all duration-[var(--dur)] ease-soft',
                deep ? 'left-3.5' : 'left-0.5',
              )}
            />
          </span>
          <span className="min-w-0">
            <span className="block text-xs text-fg">深入检查</span>
            <span className="block text-xxs text-dim">让模型读正文，判定语义层规则；需要先在设置里配置 Key。</span>
          </span>
        </button>
      </CardBody>

      <CardFooter className="justify-between">
        <Button size="sm" variant="ghost" onClick={() => setFile(null)} disabled={!file || busy}>
          移除文件
        </Button>
        <Button
          size="md"
          variant="primary"
          disabled={!file}
          loading={busy}
          onClick={() => file && onStart(file, { deep })}
        >
          开始检查
        </Button>
      </CardFooter>
    </Card>
  )
}
