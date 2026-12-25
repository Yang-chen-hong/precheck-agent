import { useEffect, useRef, useState, type DragEvent } from 'react'
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardDesc,
  CardFooter,
  CardHeader,
  CardTitle,
} from '../../components/ui'
import { cn } from '../../lib/cn'
import { formatBytes } from '../../lib/format'
import { MODULE_LABELS, type BatchRecord, type CheckModule, type Project } from './types'

export type CheckPanelProps = {
  project: Project
  busy: boolean
  record: BatchRecord | null
  onRun: (files: File[]) => void
}

const ACCEPT = '.docx,.pdf,.md,.txt,.zip'

function accepted(file: File): boolean {
  return /\.(docx|pdf|md|txt|zip)$/i.test(file.name)
}

/** 检查页签：要求只读展示 + 全班稿件上传 + 批量检查。 */
export function CheckPanel({ project, busy, record, onRun }: CheckPanelProps) {
  const [files, setFiles] = useState<File[]>([])
  const [dragging, setDragging] = useState(false)
  const [error, setError] = useState('')
  const inputRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    // 服务端已经收下并处理完这一批，列表本地的文件就不必再留着
    if (record) setFiles([])
  }, [record])

  function addFiles(list: FileList | null) {
    if (!list) return
    const incoming = Array.from(list)
    const usable = incoming.filter(accepted)
    const skipped = incoming.length - usable.length

    setFiles((prev) => {
      const seen = new Set(prev.map((file) => `${file.name}:${file.size}`))
      const merged = [...prev]
      for (const file of usable) {
        const key = `${file.name}:${file.size}`
        if (seen.has(key)) continue
        seen.add(key)
        merged.push(file)
      }
      return merged.slice(0, 60)
    })
    setError(skipped ? `已跳过 ${skipped} 个不支持的文件（只收 docx / pdf / md / txt / zip）` : '')
  }

  function onDrop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault()
    setDragging(false)
    addFiles(event.dataTransfer.files)
  }

  const modules: CheckModule[] = project.checks?.length ? project.checks : ['completeness']
  const processed = record ? record.result.summary.students + record.result.failures.length : 0

  return (
    <div className="flex flex-col gap-4">
      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <div className="min-w-0">
              <CardTitle>老师的要求</CardTitle>
              <CardDesc className="mt-1">这一份只抽取一次 rubric，全班共用同一套条目编号。</CardDesc>
            </div>
            <div className="flex flex-wrap gap-1">
              {modules.map((module) => (
                <Badge key={module} tone={module === 'completeness' ? 'accent' : 'neutral'}>
                  {MODULE_LABELS[module]}
                </Badge>
              ))}
            </div>
          </CardHeader>
          <CardBody className="flex flex-col gap-4">
            <div>
              <p className="mb-1.5 text-xxs font-semibold uppercase tracking-wider text-weak">要求原文</p>
              <div className="max-h-[220px] overflow-y-auto whitespace-pre-wrap rounded-ctl border border-line bg-panel2/60 px-3 py-2 text-sm text-fg">
                {project.requirement_text || '（空）'}
              </div>
            </div>
            <div>
              <p className="mb-1.5 text-xxs font-semibold uppercase tracking-wider text-weak">
                参考答案 / 要点
              </p>
              <div className="max-h-[160px] overflow-y-auto whitespace-pre-wrap rounded-ctl border border-line bg-panel2/60 px-3 py-2 text-sm text-dim">
                {project.answer_key || '（没填参考答案；只判「符不符合要求」）'}
              </div>
            </div>
          </CardBody>
        </Card>

        <Card>
          <CardHeader>
            <div className="min-w-0">
              <CardTitle>全班稿件</CardTitle>
              <CardDesc className="mt-1">docx / pdf / md / txt，也可以直接传整班 zip。</CardDesc>
            </div>
            <Badge tone="neutral">{files.length} 个文件</Badge>
          </CardHeader>
          <CardBody className="flex flex-col gap-3">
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
                dragging ? 'border-accent bg-accent-soft' : 'border-line2 hover:bg-panel2/40',
              )}
            >
              <p className="text-sm text-fg">拖文件到这里，或点击选择</p>
              <p className="text-xs text-dim">zip 会自动解压，一次最多 60 份</p>
              <input
                ref={inputRef}
                type="file"
                multiple
                accept={ACCEPT}
                className="hidden"
                onChange={(event) => {
                  addFiles(event.target.files)
                  event.target.value = ''
                }}
              />
            </div>

            {files.length > 0 && (
              <div className="max-h-[180px] overflow-y-auto rounded-ctl border border-line">
                {files.map((file, index) => (
                  <div
                    key={`${file.name}:${file.size}`}
                    className="flex items-center gap-2 border-b border-line px-3 py-1.5 last:border-0"
                  >
                    <span className="min-w-0 flex-1 truncate text-xs text-fg" title={file.name}>
                      {file.name}
                    </span>
                    <span className="shrink-0 text-xxs tabular-nums text-weak">{formatBytes(file.size)}</span>
                    <button
                      type="button"
                      aria-label={`移除 ${file.name}`}
                      onClick={() => setFiles((prev) => prev.filter((_, i) => i !== index))}
                      className="shrink-0 rounded-ctl px-1 text-xs text-weak transition-colors hover:text-danger"
                    >
                      ✕
                    </button>
                  </div>
                ))}
              </div>
            )}

            {error && <p className="text-xs text-danger">{error}</p>}
          </CardBody>
          <CardFooter className="justify-between">
            <Button size="sm" variant="ghost" disabled={files.length === 0 || busy} onClick={() => setFiles([])}>
              清空文件
            </Button>
            <Button
              variant="primary"
              loading={busy}
              disabled={files.length === 0}
              onClick={() => onRun(files)}
            >
              开始检查
            </Button>
          </CardFooter>
        </Card>
      </div>

      {busy && (
        <Card>
          <CardBody className="flex flex-col gap-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="min-w-0">
                <p className="text-sm text-fg">正在检查 {files.length} 个文件</p>
                <p className="mt-0.5 text-xs text-dim">
                  要求抽取一次，随后逐份判定。批量接口一次性返回结果，这里不估算百分比。
                </p>
              </div>
              <Badge tone="accent" dot>
                检查中
              </Badge>
            </div>
            <div className="h-0.5 w-full overflow-hidden bg-panel2">
              <div className="h-full w-1/3 animate-pulse bg-accent" />
            </div>
            <p className="text-xxs text-weak">检查期间可以继续切换项目、编辑要求或打开其他页签。</p>
          </CardBody>
        </Card>
      )}

      {record && (
        <Card>
          <CardHeader>
            <div className="min-w-0">
              <CardTitle>上次运行</CardTitle>
              <CardDesc className="mt-1">
                提交 {record.submitted} 个文件，服务端已处理 {processed} 份
              </CardDesc>
            </div>
            <Badge tone={record.result.failures.length ? 'accent' : 'success'}>
              成功 {record.result.summary.students} · 失败 {record.result.failures.length}
            </Badge>
          </CardHeader>
          {record.result.failures.length > 0 && (
            <CardBody className="flex flex-col gap-1.5 pt-0">
              <p className="text-xxs font-semibold uppercase tracking-wider text-weak">解析失败，未计入统计</p>
              {record.result.failures.map((failure) => (
                <p key={failure.name} className="text-xs text-dim">
                  <span className="text-fg">{failure.name}</span>：{failure.error}
                </p>
              ))}
            </CardBody>
          )}
        </Card>
      )}

      <Card>
        <CardHeader>
          <CardTitle>这次会怎么检查</CardTitle>
        </CardHeader>
        <CardBody className="grid gap-2 text-xs leading-relaxed text-dim sm:grid-cols-2">
          <p>· 要求文档只抽一次 rubric，全班复用；条目编号一致，才能横向统计错误率。</p>
          <p>· 每份稿件跑两段式判定：先定位原文证据，再只凭证据下结论。</p>
          <p>· 填了参考答案时，会拆成 K1..Kn 条要点一起判，答得对不对有依据。</p>
          <p>· 勾选相似度会做班级内互查，结果仅作线索，需人工复核。</p>
        </CardBody>
      </Card>
    </div>
  )
}
