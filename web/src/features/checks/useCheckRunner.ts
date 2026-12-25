import { useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { useToast } from '../../components/ui'
import { runCheck } from '../../api/checks'
import type { JobState } from './types'

/** 上传 → 结果 → 跳报告：工作台与新建检查页共用同一套状态机。 */
export function useCheckRunner() {
  const navigate = useNavigate()
  const toast = useToast()
  const [job, setJob] = useState<JobState | null>(null)
  const [version, setVersion] = useState(0)
  const lastFile = useRef<File | null>(null)

  async function submit(file: File, deep: boolean) {
    lastFile.current = file
    setJob({ name: file.name, startedAt: Date.now(), status: 'running' })
    try {
      const result = await runCheck(file, { deep })
      setJob(null)
      setVersion((value) => value + 1)
      toast({
        title: '检查完成',
        desc:
          result.stats.violated > 0
            ? `${result.stats.violated} 条未通过，正在打开报告`
            : '全部规则通过',
        tone: result.stats.violated > 0 ? 'info' : 'success',
      })
      navigate(`/app/checks/${result.session_id}`)
    } catch (err) {
      const message = err instanceof Error ? err.message : '检查失败，请重试'
      setJob({ name: file.name, startedAt: Date.now(), status: 'failed', error: message })
      setVersion((value) => value + 1)
      toast({ title: '检查失败', desc: message, tone: 'danger' })
    }
  }

  function start(file: File, options: { deep: boolean }) {
    void submit(file, options.deep)
  }

  /** 失败后只跑规则层：不调用模型，避免同一个 Key 问题再失败一次。 */
  function retry() {
    const file = lastFile.current
    if (!file) return
    void submit(file, false)
  }

  return { job, start, retry, version }
}
