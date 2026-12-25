import { useEffect, useState } from 'react'
import { Badge, Button, Empty, Skeleton } from '../../components/ui'
import { Table, TBody, TD, TH, THead, TR } from '../../components/ui'
import { formatElapsed, formatTime } from '../../lib/format'
import type { SessionBrief } from '../../api/checks'
import type { JobState } from './types'

export type CheckTaskListProps = {
  sessions: SessionBrief[]
  job: JobState | null
  loading: boolean
  onOpen: (sessionId: string) => void
  onDelete: (sessionId: string) => void
  onRetry: () => void
  onNew: () => void
  limit?: number
}

export function CheckTaskList({
  sessions,
  job,
  loading,
  onOpen,
  onDelete,
  onRetry,
  onNew,
  limit,
}: CheckTaskListProps) {
  const [now, setNow] = useState(() => Date.now())

  useEffect(() => {
    if (job?.status !== 'running') return
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [job?.status])

  const rows = typeof limit === 'number' ? sessions.slice(0, limit) : sessions

  if (loading && sessions.length === 0 && !job) {
    return (
      <div className="flex flex-col gap-2 rounded-card border border-line bg-panel p-4">
        <Skeleton className="h-4 w-1/3" />
        <Skeleton className="h-3 w-2/3" />
        <Skeleton className="h-3 w-1/2" />
      </div>
    )
  }

  if (!job && rows.length === 0) {
    return (
      <Empty
        title="还没有检查记录"
        desc="上传一个 .zip 提交包，检查结果会留在这里，随时可以回看报告。"
        action={
          <Button variant="primary" onClick={onNew}>
            新建检查
          </Button>
        }
      />
    )
  }

  return (
    <Table>
      <THead>
        <TR>
          <TH>文档</TH>
          <TH>状态</TH>
          <TH>问题</TH>
          <TH>时间</TH>
          <TH>操作</TH>
        </TR>
      </THead>
      <TBody>
        {job && (
          <TR className="bg-panel2/40">
            <TD className="max-w-[240px] truncate text-fg" title={job.name}>
              {job.name}
            </TD>
            <TD>
              {job.status === 'running' ? (
                <Badge tone="accent" dot>
                  分析中 · {formatElapsed(now - job.startedAt)}
                </Badge>
              ) : (
                <Badge tone="danger" dot>
                  失败
                </Badge>
              )}
            </TD>
            <TD className={job.status === 'failed' ? 'text-danger' : 'text-weak'}>
              {job.status === 'failed' ? job.error : '等待服务端返回结论'}
            </TD>
            <TD className="tabular-nums">—</TD>
            <TD>
              {job.status === 'failed' ? (
                <Button size="sm" onClick={onRetry}>
                  只跑规则层
                </Button>
              ) : (
                <span className="text-weak">进行中</span>
              )}
            </TD>
          </TR>
        )}
        {rows.map((session) => (
          <TR key={session.session_id}>
            <TD className="max-w-[240px] truncate text-fg" title={session.zip_name}>
              {session.zip_name}
            </TD>
            <TD>
              <Badge tone={session.report_id ? 'success' : 'neutral'} dot>
                {session.report_id ? '已完成' : '无报告'}
              </Badge>
            </TD>
            <TD className="tabular-nums">
              {session.critical + session.warning + session.suggestion === 0
                ? '未通过 0 项'
                : `严重 ${session.critical} · 提醒 ${session.warning} · 建议 ${session.suggestion}`}
            </TD>
            <TD className="tabular-nums">{formatTime(session.created_at)}</TD>
            <TD>
              <div className="flex items-center gap-1">
                <Button size="sm" variant="ghost" onClick={() => onOpen(session.session_id)}>
                  查看报告
                </Button>
                <Button size="sm" variant="ghost" onClick={() => onDelete(session.session_id)}>
                  删除
                </Button>
              </div>
            </TD>
          </TR>
        ))}
      </TBody>
    </Table>
  )
}
