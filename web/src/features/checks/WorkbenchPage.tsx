import { Button, Empty } from '../../components/ui'
import { PageHeader } from '../../components/layout/PageHeader'
import { readSession } from '../../lib/auth'

/** T4 会把这里换成「新建检查 + 任务中心」；本批次只保证登录后落地与空态写法。 */
export default function WorkbenchPage() {
  const session = readSession()

  return (
    <div className="mx-auto flex w-full max-w-[1200px] flex-col gap-6">
      <PageHeader
        title={`${session?.user ?? ''} 的工作台`}
        desc="上传提交包或稿件，检查结果会留在这里，随时可以回看报告。"
      />
      <Empty
        title="还没有检查记录"
        desc="新建检查在下一批次接入。先确认登录、导航与空态在你的账号下都正常。"
        action={
          <Button variant="primary" disabled>
            新建检查
          </Button>
        }
      />
    </div>
  )
}
