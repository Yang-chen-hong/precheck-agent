/** 教师端接口封装：路径与参数集中在处，页面里不再各写 fetch。 */
import { api } from '../../api/client'
import type { BatchResult, PluginInfo, Project, ProjectBrief } from './types'

type ProjectListResponse = { ok: boolean; projects: ProjectBrief[] }
type ProjectResponse = { ok: boolean; project: Project }

export function listProjects(): Promise<ProjectBrief[]> {
  return api<ProjectListResponse>('/api/teacher/projects').then((data) => data.projects ?? [])
}

export function getProject(pid: string): Promise<Project> {
  return api<ProjectResponse>(`/api/teacher/projects/${pid}`).then((data) => data.project)
}

export type ProjectForm = {
  name: string
  requirementText: string
  answerKey: string
  checks: string[]
  plugin: string
}

function projectFormData(form: ProjectForm): FormData {
  const body = new FormData()
  body.append('name', form.name)
  body.append('requirement_text', form.requirementText)
  body.append('answer_key', form.answerKey)
  body.append('plugin', form.plugin)
  body.append('checks', form.checks.join(','))
  return body
}

/** 新建/更新只返回简版项目（`_brief`），要拿要求原文需要再 GET 一次详情。 */
export function createProject(form: ProjectForm): Promise<ProjectBrief> {
  return api<{ ok: boolean; project: ProjectBrief }>('/api/teacher/projects', {
    form: projectFormData(form),
  }).then((data) => data.project)
}

export function updateProject(pid: string, form: ProjectForm): Promise<ProjectBrief> {
  return api<{ ok: boolean; project: ProjectBrief }>(`/api/teacher/projects/${pid}`, {
    form: projectFormData(form),
  }).then((data) => data.project)
}

export function deleteProject(pid: string): Promise<void> {
  return api<{ ok: boolean }>(`/api/teacher/projects/${pid}`, { method: 'DELETE' }).then(() => undefined)
}

/** 整班检查：一次请求返回全部分项结果，不做流式，前端也不伪造中间进度。 */
export function runBatch(pid: string, files: File[]): Promise<BatchResult> {
  const body = new FormData()
  for (const file of files) body.append('submissions', file)
  return api<BatchResult>(`/api/teacher/projects/${pid}/batch`, { form: body })
}

export function exportReportMarkdown(pid: string): Promise<string> {
  return api<string>(`/api/teacher/projects/${pid}/report.md`)
}

export function parseDocument(file: File): Promise<{ text: string; filename: string }> {
  const body = new FormData()
  body.append('file', file)
  return api<{ ok: boolean; text: string; filename: string }>('/api/teacher/parse-document', {
    form: body,
  })
}

export function listPlugins(): Promise<PluginInfo[]> {
  return api<{ ok: boolean; plugins: PluginInfo[] }>('/api/plugins').then((data) => data.plugins ?? [])
}
