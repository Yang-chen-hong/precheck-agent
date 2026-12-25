/** 工作台里的"本地上传任务"：服务端 /api/sessions 只有已完成记录，进行中与失败由这里持有。 */
export type JobState = {
  name: string
  startedAt: number
  status: 'running' | 'failed'
  error?: string
}
