import { useNavigate } from 'react-router-dom'
import { Button } from '../../components/ui'
import { PageHeader } from '../../components/layout/PageHeader'
import { NewCheckCard } from './NewCheckCard'
import { ProgressTimeline } from './ProgressTimeline'
import { useCheckRunner } from './useCheckRunner'

export default function NewCheckPage() {
  const navigate = useNavigate()
  const { job, start, retry } = useCheckRunner()

  return (
    <div className="mx-auto flex w-full max-w-[720px] flex-col gap-6">
      <PageHeader
        title="新建检查"
        desc="上传提交包，规则层会立刻给出结论；开启深入检查才会调用模型。"
        actions={
          <Button variant="ghost" onClick={() => navigate('/app')}>
            返回工作台
          </Button>
        }
      />
      <NewCheckCard busy={job?.status === 'running'} onStart={start} />
      {job && <ProgressTimeline job={job} onRetry={retry} />}
      <p className="text-xs text-dim">
        单文件上限 30 MB。检查只作用于你账号下的副本，报告与原文快照按账号隔离。
      </p>
    </div>
  )
}
