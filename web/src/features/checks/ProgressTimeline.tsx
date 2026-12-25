import { useEffect, useState } from 'react'
import { Badge, Button, Card, CardBody, CardDesc, CardHeader, CardTitle } from '../../components/ui'
import type { CheckStage } from '../../api/checks'
import { formatElapsed } from '../../lib/format'
import { cn } from '../../lib/cn'
import type { JobState } from './types'

const stages: Array<{ id: CheckStage; label: string }> = [
  { id: 'parse', label: '解析提交包' },
  { id: 'requirements', label: '判定要求适用性' },
  { id: 'evidence', label: '收集证据与判定' },
  { id: 'judge', label: '生成报告与快照' },
]

/** 阶段时间线：只显示服务端真实推送的阶段，未到达的一律"等待"。 */
export function ProgressTimeline({ job, onRetry }: { job: JobState; onRetry: () => void }) {
  const [now, setNow] = useState(() => Date.now())

  useEffect(() => {
    if (job.status !== 'running') return
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [job.status])

  const detailOf = (id: CheckStage) => {
    const done = [...job.events].reverse().find((event) => event.stage === id && event.status === 'done')
    if (done?.detail) return done.detail
    const start = [...job.events].reverse().find((event) => event.stage === id)
    return start?.detail ?? ''
  }

  const statusOf = (id: CheckStage) => {
    const events = job.events.filter((event) => event.stage === id)
    if (events.some((event) => event.status === 'done')) return 'done'
    if (events.length > 0) return 'active'
    return 'pending'
  }

  return (
    <Card>
      <CardHeader>
        <div className="min-w-0">
          <CardTitle className="truncate">{job.name}</CardTitle>
          <CardDesc className="mt-1">
            {job.status === 'running'
              ? `进行中 · 已用 ${formatElapsed(now - job.startedAt)} · 可以离开此页，结果会留在检查历史`
              : '检查失败'}
          </CardDesc>
        </div>
        <Badge tone={job.status === 'running' ? 'accent' : 'danger'} dot>
          {job.status === 'running' ? '分析中' : '失败'}
        </Badge>
      </CardHeader>

      <CardBody className="flex flex-col gap-0 p-0">
        {job.status === 'running' && (
          <div className="h-0.5 w-full overflow-hidden bg-panel2">
            <div className="h-full w-1/3 animate-pulse bg-accent" />
          </div>
        )}
        {stages.map((stage, index) => {
          const status = statusOf(stage.id)
          return (
            <div
              key={stage.id}
              className="flex items-start gap-3 border-b border-line px-5 py-2.5 last:border-0"
            >
              <span
                aria-hidden
                className={cn(
                  'mt-1 grid size-4 shrink-0 place-items-center rounded-full border text-[9px] font-semibold',
                  status === 'done'
                    ? 'border-success/40 bg-success-soft text-success'
                    : status === 'active'
                      ? 'border-accent/50 bg-accent-soft text-accent'
                      : 'border-line2 text-weak',
                )}
              >
                {status === 'done' ? '✓' : index + 1}
              </span>
              <div className="min-w-0 flex-1">
                <p className={cn('text-sm', status === 'pending' ? 'text-weak' : 'text-fg')}>
                  {stage.label}
                </p>
                <p className="text-xs text-dim">
                  {status === 'pending' ? '等待' : detailOf(stage.id) || (status === 'active' ? '进行中…' : '完成')}
                </p>
              </div>
            </div>
          )
        })}

        {job.status === 'failed' && (
          <div className="flex flex-wrap items-center justify-between gap-3 px-5 py-3">
            <p className="min-w-0 flex-1 text-xs text-danger">{job.error}</p>
            <Button size="sm" onClick={onRetry}>
              只跑规则层重试
            </Button>
          </div>
        )}
      </CardBody>
    </Card>
  )
}
