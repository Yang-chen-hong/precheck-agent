import { useEffect, useState } from 'react'
import {
  Badge,
  Empty,
  SkeletonText,
} from '../../components/ui'
import { sourceWindow, type SourceIndex, type SourceWindow } from '../../api/checks'
import { cn } from '../../lib/cn'

export type SourceViewerProps = {
  reportId: string
  ruleId: string | null
  source: SourceIndex | null
  loading: boolean
}

/** 右列：只用服务端给的 spans 定位，前端不自己解析 markdown、不"就近高亮"。 */
export function SourceViewer({ reportId, ruleId, source, loading }: SourceViewerProps) {
  const span = ruleId && source ? source.spans[ruleId] : undefined
  const hintDoc = ruleId && source ? source.hints[ruleId] : undefined
  const [docIndex, setDocIndex] = useState(0)
  const [window, setWindow] = useState<SourceWindow | null>(null)
  const [error, setError] = useState('')
  const [fetching, setFetching] = useState(false)

  const targetDoc = span ? span.doc : hintDoc

  useEffect(() => {
    if (targetDoc !== undefined) setDocIndex(targetDoc)
  }, [targetDoc])

  useEffect(() => {
    if (!source || source.documents.length === 0) return
    let alive = true
    setFetching(true)
    setError('')
    const activeSpan = span && span.doc === docIndex ? span : undefined
    sourceWindow(reportId, docIndex, activeSpan ? { start: activeSpan.start, end: activeSpan.end, context: 600 } : {})
      .then((data) => {
        if (alive) setWindow(data)
      })
      .catch((err: unknown) => {
        if (alive) setError(err instanceof Error ? err.message : '原文读取失败')
      })
      .finally(() => {
        if (alive) setFetching(false)
      })
    return () => {
      alive = false
    }
    // span 的引用随 ruleId 变化，这里显式依赖用到的字段
  }, [reportId, docIndex, source, span])

  if (loading) {
    return (
      <div className="px-5 py-4">
        <SkeletonText lines={6} />
      </div>
    )
  }

  if (!source || source.documents.length === 0) {
    return (
      <Empty
        title="这份报告没有原文快照"
        desc="纯图片提交或更早的报告不会保存文本层，判定仍以上面的证据为准。"
        className="m-4"
      />
    )
  }

  const docs = source.documents
  const current = window && window.index === docIndex ? window : null

  return (
    <div className="flex h-full flex-col">
      <div className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-2.5">
        {docs.map((doc) => (
          <button
            key={doc.index}
            type="button"
            onClick={() => setDocIndex(doc.index)}
            className={cn(
              'max-w-[220px] truncate rounded-ctl border px-2 py-0.5 text-xxs transition-colors',
              doc.index === docIndex
                ? 'border-accent/40 bg-accent-soft text-accent'
                : 'border-line text-dim hover:text-fg',
            )}
            title={doc.name}
          >
            {doc.name}
          </button>
        ))}
        {span ? (
          <Badge tone="success" dot>
            已定位
          </Badge>
        ) : hintDoc !== undefined ? (
          <Badge tone="accent">仅到文件</Badge>
        ) : (
          <Badge tone="neutral">无原文依据</Badge>
        )}
      </div>

      {error && <p className="px-4 py-3 text-xs text-danger">{error}</p>}

      <div className="min-h-0 flex-1 overflow-y-auto px-4 py-3">
        {fetching && !current && <SkeletonText lines={8} />}
        {current ? (
          <pre className="whitespace-pre-wrap break-words font-mono text-xs leading-relaxed text-dim">
            {renderWindow(current, span && span.doc === current.index ? span : undefined)}
          </pre>
        ) : null}
        {!fetching && !current && !error && (
          <p className="text-xs text-weak">选择一份文档查看原文。</p>
        )}
      </div>

      {ruleId && (
        <p className="border-t border-line px-4 py-2 text-xxs text-weak">
          {span
            ? `命中原文第 ${span.start}–${span.end} 字`
            : hintDoc !== undefined
              ? '证据只提到了文件名，定位到文件开头'
              : '结构判定：没有可引用的原文句子'}
        </p>
      )}
    </div>
  )
}

/** 用 <mark> 标出精确偏移；偏移不在本窗口内则不标，绝不做"就近"高亮。 */
function renderWindow(window: SourceWindow, span?: { start: number; end: number; quote?: string }) {
  if (!span) return window.text
  const start = span.start - window.start
  const end = span.end - window.start
  if (start < 0 || end > window.text.length || end <= start) return window.text
  return (
    <>
      {window.text.slice(0, start)}
      <mark className="rounded-[3px] bg-accent/25 px-0.5 text-fg">
        {window.text.slice(start, end)}
      </mark>
      {window.text.slice(end)}
    </>
  )
}
