import { useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import {
  Button,
  Dialog,
  Empty,
  Sheet,
  SkeletonCard,
  Tabs,
  useToast,
} from '../../components/ui'
import { ApiError, api } from '../../api/client'
import { clearSession, readSession } from '../../lib/auth'
import { providerLabel, readLlm } from '../../lib/llm'
import { cn } from '../../lib/cn'
import { CheckPanel } from './CheckPanel'
import { ClassReport } from './ClassReport'
import { ProjectDialog } from './ProjectDialog'
import { ProjectList } from './ProjectList'
import {
  deleteProject,
  getProject,
  listPlugins,
  listProjects,
  runBatch,
} from './teacherApi'
import type { BatchRecord, PluginInfo, Project, ProjectBrief } from './types'

type TabValue = 'check' | 'analyze'

/** 教师工作台：独立布局（不复用学生 AppShell），保留「项目 → 检查 / 分析」的原有信息结构。 */
export default function TeacherPage() {
  const navigate = useNavigate()
  const toast = useToast()
  const session = readSession()
  const llm = readLlm()

  const [projects, setProjects] = useState<ProjectBrief[]>([])
  const [plugins, setPlugins] = useState<PluginInfo[]>([])
  const [current, setCurrent] = useState<Project | null>(null)
  const [tab, setTab] = useState<TabValue>('check')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [denied, setDenied] = useState(false)

  const [busy, setBusy] = useState(false)
  const [record, setRecord] = useState<BatchRecord | null>(null)

  const [dialogOpen, setDialogOpen] = useState(false)
  const [editing, setEditing] = useState<Project | null>(null)
  const [pendingDelete, setPendingDelete] = useState<ProjectBrief | null>(null)
  const [deleting, setDeleting] = useState(false)
  const [sheetOpen, setSheetOpen] = useState(false)

  useEffect(() => {
    let alive = true
    void (async () => {
      try {
        const [items, pluginList] = await Promise.all([
          listProjects(),
          listPlugins().catch(() => [] as PluginInfo[]),
        ])
        if (!alive) return
        setProjects(items)
        setPlugins(pluginList)
        if (items.length > 0) {
          const first = await getProject(items[0].id)
          if (alive) setCurrent(first)
        }
      } catch (err) {
        if (!alive) return
        if (err instanceof ApiError && err.status === 403) setDenied(true)
        else setError(err instanceof Error ? err.message : '加载项目失败')
      } finally {
        if (alive) setLoading(false)
      }
    })()
    return () => {
      alive = false
    }
  }, [])

  async function openProject(id: string) {
    setError('')
    setSheetOpen(false)
    try {
      const project = await getProject(id)
      setCurrent(project)
      setTab('check')
      setRecord(null)
    } catch (err) {
      setError(err instanceof Error ? err.message : '打开项目失败')
    }
  }

  async function handleSaved(brief: ProjectBrief) {
    try {
      const [items, full] = await Promise.all([listProjects(), getProject(brief.id)])
      setProjects(items)
      setCurrent(full)
      setTab('check')
      setRecord(null)
    } catch (err) {
      setError(err instanceof Error ? err.message : '项目已保存，但刷新详情失败')
    }
  }

  async function run(files: File[]) {
    if (!current || busy) return
    const pid = current.id
    setBusy(true)
    setError('')
    try {
      const result = await runBatch(pid, files)
      setRecord({ submitted: files.length, result })
      const [items, project] = await Promise.all([listProjects(), getProject(pid)])
      setProjects(items)
      setCurrent(project)
      setTab('analyze')
      const processed = result.summary.students + result.failures.length
      toast({
        title: `已处理 ${processed} 份稿件`,
        desc: `成功 ${result.summary.students} 份${result.failures.length ? ` · 解析失败 ${result.failures.length} 份` : ''}`,
        tone: result.failures.length ? 'info' : 'success',
      })
    } catch (err) {
      const message = err instanceof Error ? err.message : '批量检查失败'
      setError(message)
      toast({ title: '检查失败', desc: message, tone: 'danger' })
    } finally {
      setBusy(false)
    }
  }

  async function removeProject() {
    if (!pendingDelete) return
    setDeleting(true)
    try {
      await deleteProject(pendingDelete.id)
      const items = await listProjects()
      setProjects(items)
      if (current?.id === pendingDelete.id) {
        setCurrent(null)
        setRecord(null)
      }
      setPendingDelete(null)
      toast({ title: '项目已删除', desc: '历史检查记录一并移除', tone: 'success' })
    } catch (err) {
      toast({
        title: '删除失败',
        desc: err instanceof Error ? err.message : '请稍后重试',
        tone: 'danger',
      })
    } finally {
      setDeleting(false)
    }
  }

  async function logout() {
    try {
      await api('/api/logout', { method: 'POST' })
    } catch {
      // token 已失效也照样清本地
    }
    clearSession()
    navigate('/login', { replace: true })
  }

  const sidebar = (
    <ProjectList
      projects={projects}
      currentId={current?.id ?? null}
      loading={loading}
      onSelect={(id) => void openProject(id)}
      onCreate={() => {
        setEditing(null)
        setDialogOpen(true)
        setSheetOpen(false)
      }}
      onDelete={(project) => {
        setPendingDelete(project)
        setSheetOpen(false)
      }}
    />
  )

  return (
    <div className="flex min-h-full bg-bg">
      <aside className="hidden w-[264px] shrink-0 flex-col border-r border-line bg-bg2 md:flex">
        <div className="flex h-14 items-center gap-2 border-b border-line px-3">
          <span className="grid size-7 place-items-center rounded-ctl bg-accent text-xs font-bold text-accent-fg">
            师
          </span>
          <div className="min-w-0">
            <p className="truncate text-sm font-semibold tracking-tight">教师工作台</p>
            <p className="text-xxs text-weak">要求对照 · 班级检查</p>
          </div>
        </div>
        <div className="min-h-0 flex-1">{sidebar}</div>
        <div className="flex flex-col gap-1 border-t border-line px-2 py-2">
          <Button size="sm" variant="ghost" className="justify-start" onClick={() => navigate('/app')}>
            ← 学生工作台
          </Button>
          <Button size="sm" variant="ghost" className="justify-start" onClick={() => navigate('/settings')}>
            设置
          </Button>
        </div>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-14 shrink-0 items-center gap-3 border-b border-line px-4 md:px-6">
          <Button
            size="sm"
            variant="ghost"
            className="md:hidden"
            aria-label="打开项目列表"
            onClick={() => setSheetOpen(true)}
          >
            ☰
          </Button>
          <span className="min-w-0 truncate text-sm font-medium text-fg">
            {current?.name ?? '教师工作台'}
          </span>
          <div className="ml-auto flex items-center gap-2">
            <div className="hidden items-center gap-2 rounded-full border border-line px-2.5 py-1 sm:flex">
              <span className={cn('size-1.5 rounded-full', llm.key ? 'bg-success' : 'bg-weak')} />
              <span className="text-xxs text-dim">AI 服务</span>
              <span className="text-xxs text-fg">
                {llm.key ? `${providerLabel(llm.base)} · ${llm.model}` : '服务端默认'}
              </span>
            </div>
            <span className="hidden text-xs text-dim sm:block">{session?.user ?? ''}</span>
            <Button size="sm" variant="ghost" onClick={() => navigate('/settings')}>
              设置
            </Button>
            <Button size="sm" variant="ghost" onClick={() => void logout()}>
              退出
            </Button>
          </div>
        </header>

        <main className="min-w-0 flex-1 px-4 py-6 md:px-8">
          <div className="mx-auto flex w-full max-w-[1200px] flex-col gap-4">
            {loading && <SkeletonCard />}

            {!loading && denied && (
              <Empty
                title="当前账号没有教师端权限"
                desc="服务端设置了教师白名单（PRECHECK_TEACHERS）。请联系管理员加入名单，或先回到学生工作台。"
                action={
                  <Button variant="primary" onClick={() => navigate('/app')}>
                    回到学生工作台
                  </Button>
                }
              />
            )}

            {!loading && !denied && error && (
              <div className="rounded-card border border-danger/35 bg-danger-soft px-4 py-3">
                <p className="text-sm text-danger">{error}</p>
                <Button size="sm" className="mt-2" onClick={() => window.location.reload()}>
                  重新加载
                </Button>
              </div>
            )}

            {!loading && !denied && !current && (
              <Empty
                title="还没有选中项目"
                desc="新建一个项目：一份老师的要求 + 一个班稿件。每次检查都会记在项目下，可回看历史与趋势。"
                action={
                  <Button
                    variant="primary"
                    onClick={() => {
                      setEditing(null)
                      setDialogOpen(true)
                    }}
                  >
                    新建项目
                  </Button>
                }
              />
            )}

            {!loading && !denied && current && (
              <>
                <div className="flex flex-wrap items-start justify-between gap-3 border-b border-line pb-4">
                  <div className="min-w-0">
                    <h1 className="text-h2 font-semibold text-fg">{current.name}</h1>
                    <p className="mt-1 text-sm text-dim">
                      创建于 {current.created_at || '—'} · {current.runs.length} 次检查
                      {current.runs.length > 0 ? ` · 最近 ${current.runs[current.runs.length - 1].at}` : ''}
                      {current.plugin
                        ? ` · 插件：${plugins.find((item) => item.id === current.plugin)?.name ?? current.plugin}`
                        : ''}
                    </p>
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <Button
                      size="sm"
                      onClick={() => {
                        setEditing(current)
                        setDialogOpen(true)
                      }}
                    >
                      编辑要求
                    </Button>
                    <Button
                      size="sm"
                      variant="danger"
                      onClick={() => {
                        const brief = projects.find((item) => item.id === current.id)
                        if (brief) setPendingDelete(brief)
                      }}
                    >
                      删除项目
                    </Button>
                  </div>
                </div>

                <Tabs
                  items={[
                    { value: 'check', label: '检查' },
                    { value: 'analyze', label: '分析', count: current.runs.length },
                  ]}
                  value={tab}
                  onChange={(value) => setTab(value as TabValue)}
                />

                {tab === 'check' ? (
                  <CheckPanel project={current} busy={busy} record={record} onRun={(files) => void run(files)} />
                ) : (
                  <ClassReport project={current} onGoCheck={() => setTab('check')} />
                )}
              </>
            )}
          </div>
        </main>
      </div>

      <Sheet open={sheetOpen} onClose={() => setSheetOpen(false)} title="项目" side="left">
        {sidebar}
      </Sheet>

      <ProjectDialog
        open={dialogOpen}
        project={editing}
        plugins={plugins}
        onClose={() => setDialogOpen(false)}
        onSaved={(brief) => void handleSaved(brief)}
      />

      <Dialog
        open={Boolean(pendingDelete)}
        onClose={() => setPendingDelete(null)}
        size="sm"
        title="删除项目"
        description={pendingDelete ? `「${pendingDelete.name}」及其历史检查会一起删掉，无法恢复。` : undefined}
        footer={
          <>
            <Button variant="ghost" onClick={() => setPendingDelete(null)} disabled={deleting}>
              取消
            </Button>
            <Button variant="danger" loading={deleting} onClick={() => void removeProject()}>
              删除
            </Button>
          </>
        }
      >
        <p className="text-sm text-dim">确认删除后，这个项目的检查记录与报告都会从服务端移除。</p>
      </Dialog>
    </div>
  )
}
