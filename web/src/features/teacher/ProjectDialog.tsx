import { useEffect, useRef, useState } from 'react'
import { Button, Dialog, Input, Textarea, useToast } from '../../components/ui'
import { cn } from '../../lib/cn'
import { createProject, parseDocument, updateProject } from './teacherApi'
import { MODULES, type CheckModule, type PluginInfo, type Project, type ProjectBrief } from './types'

export type ProjectDialogProps = {
  open: boolean
  /** null = 新建；否则是编辑当前项目的要求 */
  project: Project | null
  plugins: PluginInfo[]
  onClose: () => void
  /** 服务端只回简版项目，调用方按 id 再取详情 */
  onSaved: (project: ProjectBrief) => void
}

const selectCls =
  'h-9 w-full rounded-ctl border border-line bg-panel2 px-3 text-sm text-fg transition-colors focus:border-line2 focus:outline-none focus:ring-2 focus:ring-accent/50'

export function ProjectDialog({ open, project, plugins, onClose, onSaved }: ProjectDialogProps) {
  const toast = useToast()
  const editing = Boolean(project)

  const [name, setName] = useState('')
  const [requirement, setRequirement] = useState('')
  const [answerKey, setAnswerKey] = useState('')
  const [plugin, setPlugin] = useState('')
  const [checks, setChecks] = useState<CheckModule[]>(['completeness'])
  const [reqHint, setReqHint] = useState('')
  const [keyHint, setKeyHint] = useState('')
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)

  const reqInput = useRef<HTMLInputElement>(null)
  const keyInput = useRef<HTMLInputElement>(null)

  useEffect(() => {
    if (!open) return
    setName(project?.name ?? '')
    setRequirement(project?.requirement_text ?? '')
    setAnswerKey(project?.answer_key ?? '')
    setPlugin(project?.plugin ?? '')
    setChecks(project?.checks?.length ? project.checks : ['completeness'])
    setReqHint('')
    setKeyHint('')
    setError('')
  }, [open, project])

  const pluginInfo = plugins.find((item) => item.id === plugin)

  function applyPlugin(next: string) {
    setPlugin(next)
    const found = plugins.find((item) => item.id === next)
    const defaults = found?.default_checks?.length ? found.default_checks : (['completeness'] as CheckModule[])
    setChecks(defaults)
  }

  function toggleCheck(id: CheckModule) {
    setChecks((prev) => (prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id]))
  }

  async function readFile(file: File | undefined, field: 'req' | 'key') {
    if (!file) return
    const setHint = field === 'req' ? setReqHint : setKeyHint
    setHint(`正在读取：${file.name} …`)
    try {
      const data = await parseDocument(file)
      if (field === 'req') setRequirement(data.text)
      else setAnswerKey(data.text)
      setHint(`已从文件读取：${data.filename || file.name}（${data.text.length} 字）`)
    } catch (err) {
      setHint(`读取失败：${err instanceof Error ? err.message : '请检查文件格式'}`)
    }
  }

  async function save() {
    if (!requirement.trim()) {
      setError('请填写老师的要求')
      return
    }
    if (checks.length === 0) {
      setError('请至少勾选一个检查模块')
      return
    }
    if (checks.includes('answer') && !answerKey.trim()) {
      setError('勾选了「对错」，请先填写或选择参考答案')
      return
    }

    setError('')
    setSaving(true)
    const form = {
      name: name.trim() || '未命名项目',
      requirementText: requirement,
      answerKey,
      checks,
      plugin,
    }
    try {
      const saved = project ? await updateProject(project.id, form) : await createProject(form)
      toast({ title: editing ? '已保存' : '项目已创建', tone: 'success' })
      onSaved(saved)
      onClose()
    } catch (err) {
      setError(err instanceof Error ? err.message : '保存失败')
    } finally {
      setSaving(false)
    }
  }

  return (
    <Dialog
      open={open}
      onClose={onClose}
      size="lg"
      title={editing ? '编辑要求' : '新建项目'}
      description={
        editing ? '改完只影响之后的检查，之前的检查结果保留。' : '一份老师的要求，下面可以反复做检查与历史对比。'
      }
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={saving}>
            取消
          </Button>
          <Button variant="primary" loading={saving} onClick={save}>
            {editing ? '保存' : '创建'}
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <Input
          label="项目名称"
          value={name}
          onChange={(event) => setName(event.target.value)}
          placeholder="例：数据库系统 · 课程设计"
        />

        <div className="flex flex-col gap-1.5">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-medium text-dim">老师的要求</span>
            <Button size="sm" variant="ghost" onClick={() => reqInput.current?.click()}>
              从文件读取
            </Button>
          </div>
          <Textarea
            value={requirement}
            onChange={(event) => setRequirement(event.target.value)}
            rows={4}
            placeholder="例：报告不少于 1500 字，须包含需求分析、数据库设计、系统实现、测试与结果分析四节…"
          />
          <p className="text-xxs text-weak">{reqHint || '支持 docx / pdf / md / txt；要求只抽取一次，全班复用。'}</p>
          <input
            ref={reqInput}
            type="file"
            accept=".docx,.pdf,.md,.txt"
            className="hidden"
            onChange={(event) => {
              void readFile(event.target.files?.[0], 'req')
              event.target.value = ''
            }}
          />
        </div>

        <div className="flex flex-col gap-1.5">
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-medium text-dim">参考答案 / 要点（可选）</span>
            <Button size="sm" variant="ghost" onClick={() => keyInput.current?.click()}>
              从文件读取
            </Button>
          </div>
          <Textarea
            value={answerKey}
            onChange={(event) => setAnswerKey(event.target.value)}
            rows={3}
            placeholder="例：需求分析应包含功能需求与非功能需求；数据库设计要给出 E-R 图与主要表结构…"
          />
          <p className="text-xxs text-weak">{keyHint || '填了才会拆成 K1..Kn 条要点一起判。'}</p>
          <input
            ref={keyInput}
            type="file"
            accept=".docx,.pdf,.md,.txt"
            className="hidden"
            onChange={(event) => {
              void readFile(event.target.files?.[0], 'key')
              event.target.value = ''
            }}
          />
        </div>

        <div className="flex flex-col gap-1.5">
          <label htmlFor="teacher-plugin" className="text-xs font-medium text-dim">
            专业插件
          </label>
          <select id="teacher-plugin" value={plugin} onChange={(event) => applyPlugin(event.target.value)} className={selectCls}>
            <option value="">通用（只按老师要求检查）</option>
            {plugins.map((item) => (
              <option key={item.id} value={item.id}>
                {item.name}
                {item.majors?.length ? `（${item.majors.join('、')}）` : ''}
              </option>
            ))}
          </select>
          <p className="text-xxs text-weak">
            {pluginInfo?.description || '不选插件：只按老师的要求抽取条目检查（通用）。'}
          </p>
        </div>

        <div className="flex flex-col gap-1.5">
          <span className="text-xs font-medium text-dim">检查模块</span>
          <div className="grid gap-2 sm:grid-cols-2">
            {MODULES.map((item) => {
              const checked = checks.includes(item.id)
              return (
                <label
                  key={item.id}
                  className={cn(
                    'flex cursor-pointer items-start gap-2 rounded-ctl border px-3 py-2 transition-colors duration-[var(--dur)] ease-soft',
                    checked ? 'border-accent/40 bg-accent-soft' : 'border-line bg-panel2/50 hover:border-line2',
                  )}
                >
                  <input
                    type="checkbox"
                    checked={checked}
                    onChange={() => toggleCheck(item.id)}
                    className="mt-0.5 size-4 shrink-0 accent-accent"
                  />
                  <span className="min-w-0">
                    <span className="block text-xs text-fg">{item.label}</span>
                    <span className="block text-xxs text-dim">{item.desc}</span>
                  </span>
                </label>
              )
            })}
          </div>
        </div>

        {error && <p className="text-xs text-danger">{error}</p>}
      </div>
    </Dialog>
  )
}
