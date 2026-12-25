import { Badge, Button, Skeleton } from '../../components/ui'
import { cn } from '../../lib/cn'
import type { ProjectBrief } from './types'

export type ProjectListProps = {
  projects: ProjectBrief[]
  currentId: string | null
  loading: boolean
  onSelect: (id: string) => void
  onCreate: () => void
  onDelete: (project: ProjectBrief) => void
}

/** 教师端项目列表：一个项目 = 一份要求 + 多次班级检查。 */
export function ProjectList({ projects, currentId, loading, onSelect, onCreate, onDelete }: ProjectListProps) {
  return (
    <div className="flex h-full min-h-0 flex-col">
      <div className="flex items-center justify-between gap-2 px-3 pb-2 pt-3">
        <span className="text-xxs font-semibold uppercase tracking-[0.12em] text-weak">项目</span>
        <Button size="sm" variant="ghost" onClick={onCreate}>
          ＋ 新建
        </Button>
      </div>

      <div className="min-h-0 flex-1 overflow-y-auto px-2 pb-3">
        {loading && (
          <div className="flex flex-col gap-2 px-1">
            <Skeleton className="h-12 w-full" />
            <Skeleton className="h-12 w-full" />
            <Skeleton className="h-12 w-full" />
          </div>
        )}

        {!loading && projects.length === 0 && (
          <p className="px-2 py-6 text-center text-xs leading-relaxed text-weak">
            还没有项目。
            <br />
            点「新建」填一份老师的要求，之后可以反复做班级检查。
          </p>
        )}

        <div className="flex flex-col gap-1">
          {projects.map((project) => {
            const active = project.id === currentId
            return (
              <div
                key={project.id}
                className={cn(
                  'group flex items-center gap-1 rounded-ctl border pr-1 transition-colors duration-[var(--dur)] ease-soft',
                  active
                    ? 'border-accent/40 bg-accent-soft'
                    : 'border-transparent hover:border-line hover:bg-panel2',
                )}
              >
                <button
                  type="button"
                  onClick={() => onSelect(project.id)}
                  aria-current={active ? 'true' : undefined}
                  className="min-w-0 flex-1 rounded-ctl px-2.5 py-2 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/60"
                >
                  <span className="block truncate text-sm text-fg">{project.name}</span>
                  <span className="mt-0.5 flex items-center gap-1.5 text-xxs text-dim">
                    {project.latest ? (
                      <>
                        <span className="tabular-nums">
                          {project.runs} 次 · {project.latest.avg_pass_rate}%
                        </span>
                        {project.latest.high_risk > 0 && <Badge tone="danger">高风险 {project.latest.high_risk}</Badge>}
                      </>
                    ) : (
                      '未检查'
                    )}
                  </span>
                </button>
                <button
                  type="button"
                  onClick={() => onDelete(project)}
                  aria-label={`删除项目 ${project.name}`}
                  title="删除项目"
                  className="rounded-ctl px-1.5 py-1 text-xs text-weak opacity-0 transition-colors hover:text-danger focus-visible:opacity-100 group-hover:opacity-100"
                >
                  ✕
                </button>
              </div>
            )
          })}
        </div>
      </div>
    </div>
  )
}
