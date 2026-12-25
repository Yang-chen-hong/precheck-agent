import { useState } from 'react'
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardHeader,
  CardTitle,
  Empty,
  Table,
  TBody,
  TD,
  TH,
  THead,
  TR,
  useToast,
  type BadgeTone,
} from '../../components/ui'
import { cn } from '../../lib/cn'
import { exportReportMarkdown } from './teacherApi'
import type { ItemSlot, Project, StudentRow } from './types'

type Tone = 'danger' | 'accent' | 'success'

const BAR_COLORS: Record<Tone, string> = {
  danger: '[&::-webkit-progress-value]:bg-danger [&::-moz-progress-bar]:bg-danger',
  accent: '[&::-webkit-progress-value]:bg-accent [&::-moz-progress-bar]:bg-accent',
  success: '[&::-webkit-progress-value]:bg-success [&::-moz-progress-bar]:bg-success',
}

const TONE_TEXT: Record<Tone, string> = {
  danger: 'text-danger',
  accent: 'text-accent',
  success: 'text-success',
}

const TYPE_LABEL: Record<string, string> = {
  content: '内容/论点',
  format: '格式/排版',
  quantity: '数量/字数',
  cite: '引用/参考文献',
  other: '其他',
}

function errorTone(rate: number): Tone {
  if (rate >= 50) return 'danger'
  if (rate >= 20) return 'accent'
  return 'success'
}

function passTone(rate: number): Tone {
  if (rate >= 80) return 'success'
  if (rate >= 60) return 'accent'
  return 'danger'
}

function adviceTone(item: ItemSlot): Tone {
  if (item.missing_rate >= 50) return 'danger'
  if (item.partial_rate >= 50 || item.missing_rate + item.partial_rate >= 30) return 'accent'
  return 'success'
}

function riskTone(risk: string): BadgeTone {
  if (risk === '高') return 'danger'
  if (risk === '中') return 'accent'
  return 'success'
}

const ADVICE_CLASS: Record<Tone, string> = {
  danger: 'border-l-danger bg-danger-soft',
  accent: 'border-l-accent bg-accent-soft',
  success: 'border-l-success bg-success-soft',
}

/** 只用原生 progress 表达比率：不写内联 style，也不伪造高度。 */
function RateBar({ value, tone, label }: { value: number; tone: Tone; label: string }) {
  const clamped = Math.max(0, Math.min(100, value))
  return (
    <progress
      value={clamped}
      max={100}
      aria-label={label}
      className={cn(
        'h-1.5 w-full appearance-none overflow-hidden rounded-full bg-panel2',
        '[&::-webkit-progress-bar]:bg-panel2 [&::-webkit-progress-value]:rounded-full [&::-moz-progress-bar]:rounded-full',
        BAR_COLORS[tone],
      )}
    />
  )
}

function Stat({ label, value, hint, tone }: { label: string; value: string; hint?: string; tone?: Tone }) {
  return (
    <Card>
      <CardBody className="py-3">
        <p className="text-xxs uppercase tracking-wider text-weak">{label}</p>
        <p className={cn('mt-1 text-h2 font-semibold tabular-nums', tone ? TONE_TEXT[tone] : 'text-fg')}>{value}</p>
        {hint && <p className="mt-0.5 text-xxs text-dim">{hint}</p>}
      </CardBody>
    </Card>
  )
}

export type ClassReportProps = {
  project: Project
  onGoCheck: () => void
}

/** 分析页签：把服务端的班级汇总渲染成可读视图，并导出 Markdown。 */
export function ClassReport({ project, onGoCheck }: ClassReportProps) {
  const toast = useToast()
  const [exporting, setExporting] = useState(false)

  const runs = project.runs ?? []
  const latest = runs[runs.length - 1]

  if (!latest) {
    return (
      <Empty
        title="还没有检查记录"
        desc="在「检查」里上传一个班的稿件，跑完这里会出现分析：错误排名、薄弱类型、学生排名与教学建议。"
        action={<Button variant="primary" onClick={onGoCheck}>去检查</Button>}
      />
    )
  }

  const summary = latest.summary
  const total = summary.students || 0
  const highRisk = summary.risk_counts?.['高'] ?? 0
  const questions = summary.questions ?? []
  const items = summary.items ?? []
  const typeRows = summary.type_rows ?? []
  const ranking = summary.ranking ?? []
  const weak = items.filter((item) => item.error_rate > 0).slice(0, 6)

  async function exportMd() {
    setExporting(true)
    try {
      const text = await exportReportMarkdown(project.id)
      const blob = new Blob([text], { type: 'text/markdown;charset=utf-8' })
      const url = URL.createObjectURL(blob)
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = `${project.name.replace(/[\\/:*?"<>|]/g, '_')}-检查报告.md`
      document.body.appendChild(anchor)
      anchor.click()
      anchor.remove()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
      toast({ title: '已导出报告', desc: 'Markdown 文件已开始下载', tone: 'success' })
    } catch (err) {
      toast({
        title: '导出失败',
        desc: err instanceof Error ? err.message : '请稍后重试',
        tone: 'danger',
      })
    } finally {
      setExporting(false)
    }
  }

  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="min-w-0">
          <h2 className="text-h3 font-semibold text-fg">最近一次检查</h2>
          <p className="mt-1 text-sm text-dim">
            {latest.at} · {total} 份 · 平均达标率 {latest.avg_pass_rate}%
            {latest.failed > 0 ? ` · ${latest.failed} 份未计入统计` : ''}
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {summary.checks?.map((module) => (
            <Badge key={module} tone="neutral">
              {module === 'completeness'
                ? '完整性'
                : module === 'answer'
                  ? '对错'
                  : module === 'similarity'
                    ? '相似度'
                    : '写作规范'}
            </Badge>
          ))}
          <Button size="sm" loading={exporting} onClick={exportMd}>
            导出报告（.md）
          </Button>
        </div>
      </div>

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Stat label="参与检查稿件" value={String(total)} hint={`提交 ${latest.students + latest.failed} 份`} />
        <Stat
          label="平均达标率"
          value={`${latest.avg_pass_rate}%`}
          tone={passTone(latest.avg_pass_rate)}
          hint="按每份稿件的通过条目占比取平均"
        />
        <Stat
          label="高风险（硬性缺失）"
          value={String(highRisk)}
          tone={highRisk > 0 ? 'danger' : 'success'}
          hint="至少缺一条硬性要求"
        />
        <Stat
          label="要求条目"
          value={String(summary.requirement_count)}
          hint={summary.answer_points > 0 ? `含答案要点 ${summary.answer_points} 条` : '从要求文档抽取'}
        />
      </div>

      <p className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xxs text-weak">
        <span className="inline-flex items-center gap-1.5">
          <i className="size-1.5 rounded-full bg-danger" />红：需重点关注
        </span>
        <span className="inline-flex items-center gap-1.5">
          <i className="size-1.5 rounded-full bg-accent" />橙：需要留意
        </span>
        <span className="inline-flex items-center gap-1.5">
          <i className="size-1.5 rounded-full bg-success" />绿：基本达标
        </span>
      </p>

      {questions.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle>按题目：错误人数</CardTitle>
          </CardHeader>
          <CardBody className="flex flex-col gap-3">
            {questions.map((question) => {
              const tone = errorTone(question.error_rate)
              return (
                <div key={question.label} className="flex flex-col gap-1">
                  <div className="flex items-center justify-between gap-3">
                    <span className="min-w-0 truncate text-sm text-fg">{question.label}</span>
                    <span className={cn('shrink-0 text-xs tabular-nums', TONE_TEXT[tone])}>
                      {question.wrong}/{question.total || total}
                    </span>
                  </div>
                  <RateBar value={question.error_rate} tone={tone} label={`${question.label}错误率`} />
                </div>
              )
            })}
          </CardBody>
        </Card>
      )}

      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader>
            <CardTitle>错误排名</CardTitle>
            <span className="text-xxs text-weak">按「缺失 + 部分达标」人数</span>
          </CardHeader>
          <CardBody className="flex flex-col gap-0 py-1">
            {items.length === 0 && <p className="py-4 text-xs text-dim">没有可统计的条目。</p>}
            {items.slice(0, 8).map((item, index) => {
              const tone = errorTone(item.error_rate)
              return (
                <div key={item.id} className="flex flex-col gap-1 border-b border-line py-2.5 last:border-0">
                  <div className="flex items-center gap-2">
                    <span className="w-4 shrink-0 text-xxs tabular-nums text-weak">{index + 1}</span>
                    <span className="min-w-0 flex-1 truncate text-sm text-fg" title={item.desc}>
                      {item.desc}
                    </span>
                    <Badge tone="neutral">{TYPE_LABEL[item.type] ?? item.type}</Badge>
                    <span className={cn('w-12 shrink-0 text-right text-xs tabular-nums', TONE_TEXT[tone])}>
                      {item.error_rate}%
                    </span>
                  </div>
                  <div className="pl-6">
                    <RateBar value={item.error_rate} tone={tone} label={`${item.desc}错误率`} />
                    <p className="mt-1 text-xxs text-weak">
                      缺 {item.missing}/{total} · 部分 {item.partial}/{total} · {item.advice}
                    </p>
                  </div>
                </div>
              )
            })}
          </CardBody>
        </Card>

        <div className="flex flex-col gap-4">
          <Card>
            <CardHeader>
              <CardTitle>按类型看薄弱环节</CardTitle>
            </CardHeader>
            <CardBody className="flex flex-col gap-3">
              {typeRows.length === 0 && <p className="text-xs text-dim">没有可统计的类型。</p>}
              {typeRows.map((row) => {
                const tone = errorTone(row.avg_error_rate)
                return (
                  <div key={row.type} className="flex flex-col gap-1">
                    <div className="flex items-center justify-between gap-3">
                      <span className="min-w-0 truncate text-sm text-fg">
                        {TYPE_LABEL[row.type] ?? row.type}
                        <span className="ml-1.5 text-xxs text-weak">（{row.count} 条）</span>
                      </span>
                      <span className={cn('shrink-0 text-xs tabular-nums', TONE_TEXT[tone])}>
                        {row.avg_error_rate}%
                      </span>
                    </div>
                    <RateBar value={row.avg_error_rate} tone={tone} label={`${row.type}平均错误率`} />
                  </div>
                )
              })}
            </CardBody>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle>学生排名</CardTitle>
              <span className="text-xxs text-weak">达标率降序 · 前 10</span>
            </CardHeader>
            <CardBody className="p-0">
              {ranking.length === 0 ? (
                <p className="px-5 py-4 text-xs text-dim">没有可排名的学生。</p>
              ) : (
                <Table className="text-xs">
                  <THead>
                    <TR>
                      <TH className="w-10">#</TH>
                      <TH>学生</TH>
                      <TH className="w-[38%]">达标率</TH>
                      <TH className="w-16">风险</TH>
                    </TR>
                  </THead>
                  <TBody>
                    {ranking.slice(0, 10).map((student: StudentRow) => (
                      <TR key={`${student.rank}-${student.name}`}>
                        <TD className="tabular-nums text-weak">{student.rank}</TD>
                        <TD className="max-w-[160px] truncate text-fg" title={student.name}>
                          {student.name}
                        </TD>
                        <TD>
                          <div className="flex items-center gap-2">
                            <RateBar
                              value={student.pass_rate}
                              tone={passTone(student.pass_rate)}
                              label={`${student.name}达标率`}
                            />
                            <span className={cn('w-10 shrink-0 text-right tabular-nums', TONE_TEXT[passTone(student.pass_rate)])}>
                              {student.pass_rate}%
                            </span>
                          </div>
                        </TD>
                        <TD>
                          <Badge tone={riskTone(student.risk)}>{student.risk || '低'}</Badge>
                        </TD>
                      </TR>
                    ))}
                  </TBody>
                </Table>
              )}
            </CardBody>
          </Card>
        </div>
      </div>

      <Card>
        <CardHeader>
          <CardTitle>教学建议</CardTitle>
          <span className="text-xxs text-weak">规则生成，可逐条核对</span>
        </CardHeader>
        <CardBody className="flex flex-col gap-2">
          {weak.length === 0 ? (
            <p className="text-sm text-success">所有条目均达标。</p>
          ) : (
            weak.map((item) => {
              const tone = adviceTone(item)
              return (
                <div
                  key={item.id}
                  className={cn('rounded-card border border-line border-l-2 px-3 py-2', ADVICE_CLASS[tone])}
                >
                  <p className="text-sm text-fg">{item.desc}</p>
                  <p className="mt-0.5 text-xs text-dim">
                    错误率 {item.error_rate}%（缺 {item.missing}/{total}） · {item.advice}
                  </p>
                </div>
              )
            })
          )}
          {latest.failed > 0 && (
            <p className="text-xs text-weak">有 {latest.failed} 份解析失败，未计入统计。</p>
          )}
        </CardBody>
      </Card>

      {summary.similarity && (
        <Card>
          <CardHeader>
            <CardTitle>班级相似度互查</CardTitle>
            <span className="text-xxs text-weak">
              {summary.similarity.engine || ''} · 阈值 {summary.similarity.threshold ?? 0.6} · 仅作线索
            </span>
          </CardHeader>
          <CardBody className="p-0">
            {(summary.similarity.pairs ?? []).length === 0 ? (
              <p className="px-5 py-4 text-sm text-success">
                没有发现相似度超过 {summary.similarity.threshold ?? 0.6} 的作业对。
              </p>
            ) : (
              <Table className="text-xs">
                <THead>
                  <TR>
                    <TH>学生 A</TH>
                    <TH>学生 B</TH>
                    <TH className="w-24">相似度</TH>
                  </TR>
                </THead>
                <TBody>
                  {(summary.similarity.pairs ?? []).slice(0, 10).map((pair) => {
                    const percent = Math.round(pair.similarity * 100)
                    return (
                      <TR key={`${pair.a}-${pair.b}`}>
                        <TD className="text-fg">{pair.a}</TD>
                        <TD className="text-fg">{pair.b}</TD>
                        <TD className={cn('tabular-nums', TONE_TEXT[passTone(percent)])}>{percent}%</TD>
                      </TR>
                    )
                  })}
                </TBody>
              </Table>
            )}
          </CardBody>
        </Card>
      )}

      {summary.hygiene && (
        <Card>
          <CardHeader>
            <CardTitle>写作规范检查</CardTitle>
            <span className="text-xxs text-weak">确定性规则</span>
          </CardHeader>
          <CardBody className="flex flex-col gap-2">
            {(summary.hygiene.with_issues ?? []).length === 0 ? (
              <p className="text-sm text-success">未发现占位符或明显标点混用。</p>
            ) : (
              (summary.hygiene.with_issues ?? []).map((row) => (
                <div key={row.name} className={cn('rounded-card border border-line border-l-2 px-3 py-2', ADVICE_CLASS.accent)}>
                  <p className="text-sm text-fg">{row.name}</p>
                  <p className="mt-0.5 text-xs text-dim">
                    {row.findings.map((finding) => `${finding.kind}：${finding.detail}`).join('；')}
                  </p>
                </div>
              ))
            )}
          </CardBody>
        </Card>
      )}

      <Card>
        <CardHeader>
          <CardTitle>检查历史</CardTitle>
          <span className="text-xxs text-weak">{runs.length} 次</span>
        </CardHeader>
        <CardBody className="p-0">
          <Table className="text-xs">
            <THead>
              <TR>
                <TH>时间</TH>
                <TH className="w-16">份数</TH>
                <TH className="w-24">平均达标率</TH>
                <TH className="w-20">高风险</TH>
                <TH className="w-20">较上次</TH>
              </TR>
            </THead>
            <TBody>
              {runs.map((run, index) => {
                const previous = index > 0 ? runs[index - 1].avg_pass_rate : null
                const delta = previous === null ? null : Math.round((run.avg_pass_rate - previous) * 10) / 10
                return (
                  <TR key={run.id}>
                    <TD className="text-fg">{run.at}</TD>
                    <TD className="tabular-nums">{run.students}</TD>
                    <TD className="tabular-nums">{run.avg_pass_rate}%</TD>
                    <TD className="tabular-nums">{run.high_risk}</TD>
                    <TD className="tabular-nums">
                      {delta === null ? (
                        <span className="text-weak">—</span>
                      ) : delta > 0 ? (
                        <span className="text-success">+{delta} 点</span>
                      ) : delta < 0 ? (
                        <span className="text-danger">{delta} 点</span>
                      ) : (
                        <span className="text-dim">持平</span>
                      )}
                    </TD>
                  </TR>
                )
              })}
            </TBody>
          </Table>
        </CardBody>
      </Card>

      <details className="rounded-card border border-line bg-panel">
        <summary className="cursor-pointer px-5 py-3 text-sm text-fg">查看完整报告（Markdown）</summary>
        <pre className="max-h-[520px] overflow-auto border-t border-line px-5 py-4 whitespace-pre-wrap text-xs leading-relaxed text-dim">
          {latest.report_md}
        </pre>
      </details>
    </div>
  )
}
