import { useCallback, useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { Button, Card, CardBody, Dialog, useToast } from '../../components/ui'
import { PageHeader } from '../../components/layout/PageHeader'
import { deleteSession, listSessions, type SessionBrief } from '../../api/checks'
import { CheckTaskList } from './CheckTaskList'

export default function CheckHistoryPage() {
  const navigate = useNavigate()
  const toast = useToast()
  const [sessions, setSessions] = useState<SessionBrief[]>([])
  const [loading, setLoading] = useState(true)
  const [pending, setPending] = useState<SessionBrief | null>(null)

  const load = useCallback(async () => {
    try {
      setSessions(await listSessions())
    } catch (err) {
      toast({
        title: '任务列表加载失败',
        desc: err instanceof Error ? err.message : '请稍后重试',
        tone: 'danger',
      })
    } finally {
      setLoading(false)
    }
  }, [toast])

  useEffect(() => {
    void load()
  }, [load])

  async function confirmDelete() {
    if (!pending) return
    try {
      await deleteSession(pending.session_id)
      setSessions((prev) => prev.filter((item) => item.session_id !== pending.session_id))
      toast({ title: '已删除该记录', tone: 'neutral' })
    } catch (err) {
      toast({
        title: '删除失败',
        desc: err instanceof Error ? err.message : '请稍后重试',
        tone: 'danger',
      })
    } finally {
      setPending(null)
    }
  }

  return (
    <div className="mx-auto flex w-full max-w-[1200px] flex-col gap-6">
      <PageHeader
        title="检查历史"
        desc="全部检查记录，按时间倒序。"
        actions={
          <Button variant="primary" onClick={() => navigate('/app/new')}>
            新建检查
          </Button>
        }
      />
      <Card>
        <CardBody className="p-0">
          <CheckTaskList
            sessions={sessions}
            job={null}
            loading={loading}
            onOpen={(id) => navigate(`/app/checks/${id}`)}
            onDelete={(id) => setPending(sessions.find((item) => item.session_id === id) ?? null)}
            onRetry={() => undefined}
            onNew={() => navigate('/app/new')}
          />
        </CardBody>
      </Card>

      <Dialog
        open={Boolean(pending)}
        onClose={() => setPending(null)}
        title="删除这条检查记录？"
        description={pending ? `${pending.zip_name} 的报告与原文快照会一起删除，无法恢复。` : undefined}
        footer={
          <>
            <Button variant="ghost" onClick={() => setPending(null)}>
              取消
            </Button>
            <Button variant="danger" onClick={confirmDelete}>
              删除
            </Button>
          </>
        }
      />
    </div>
  )
}
