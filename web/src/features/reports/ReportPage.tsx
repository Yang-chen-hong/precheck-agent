import { useEffect, useMemo, useState } from 'react'
import { useNavigate, useParams } from 'react-router-dom'
import { Button, Empty, SkeletonCard, useToast } from '../../components/ui'
import { PageHeader } from '../../components/layout/PageHeader'
import {
  lastResult,
  reportIdOf,
  reportMarkdown,
  sessionMessages,
  sourceIndex,
  type CheckResult,
  type SourceIndex,
} from '../../api/checks'
import { RequirementTree, buildItems, type ReportItem } from './RequirementTree'
import { FindingDetail, type SourceState } from './FindingDetail'
import { SourceViewer } from './SourceViewer'
import { ReportLayout } from './ReportLayout'
import { StatCards } from './StatCards'
import { VerdictBanner } from './VerdictBanner'

export default function ReportPage() {
  const { id = '' } = useParams()
  const navigate = useNavigate()
  const toast = useToast()

  const [result, setResult] = useState<CheckResult | null>(null)
  const [zipName, setZipName] = useState('')
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [downloading, setDownloading] = useState(false)

  const [source, setSource] = useState<SourceIndex | null>(null)
  const [sourceLoading, setSourceLoading] = useState(false)
  const [selected, setSelected] = useState<ReportItem | null>(null)

  useEffect(() => {
    let alive = true
    setLoading(true)
    setError('')
    setSource(null)
    sessionMessages(id)
      .then((data) => {
        if (!alive) return
        setZipName(data.zip_name)
        const found = lastResult(data.messages)
        if (!found) {
          setError('这条记录还没有检查结果')
          return
        }
        setResult(found)
        const reportId = reportIdOf(found)
        if (!reportId) return
        setSourceLoading(true)
        sourceIndex(reportId)
          .then((index) => {
            if (alive) setSource(index)
          })
          .catch(() => {
            // 老报告没有快照是正常情况，右侧会显示"没有原文快照"
            if (alive) setSource(null)
          })
          .finally(() => {
            if (alive) setSourceLoading(false)
          })
      })
      .catch((err: unknown) => {
        if (alive) setError(err instanceof Error ? err.message : '报告加载失败')
      })
      .finally(() => {
        if (alive) setLoading(false)
      })
    return () => {
      alive = false
    }
  }, [id])

  const items = useMemo(
    () => buildItems(result?.findings ?? [], result?.verdicts ?? []),
    [result],
  )

  useEffect(() => {
    setSelected(items[0] ?? null)
  }, [items])

  const finding = selected && result ? result.findings.find((item) => item.rule_id === selected.id) : undefined
  const verdict = selected && result ? result.verdicts.find((item) => item.rule === selected.id) : undefined

  const sourceState: SourceState = sourceLoading
    ? 'loading'
    : !source || !selected
      ? 'none'
      : source.spans[selected.id]
        ? 'span'
        : source.hints[selected.id] !== undefined
          ? 'hint'
          : 'none'

  async function download() {
    if (!result) return
    const reportId = reportIdOf(result)
    if (!reportId) {
      toast({ title: '这条记录没有报告文件', tone: 'info' })
      return
    }
    setDownloading(true)
    try {
      const markdown = await reportMarkdown(reportId)
      const blob = new Blob([markdown], { type: 'text/markdown;charset=utf-8' })
      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = `${reportId}.md`
      link.click()
      URL.revokeObjectURL(url)
    } catch (err) {
      toast({
        title: '下载失败',
        desc: err instanceof Error ? err.message : '请稍后重试',
        tone: 'danger',
      })
    } finally {
      setDownloading(false)
    }
  }

  return (
    <div className="mx-auto flex w-full max-w-[1440px] flex-col gap-5">
      <PageHeader
        title={zipName || '检查报告'}
        desc={result ? `会话 ${id} · 路由 ${result.route}` : '加载中…'}
        actions={
          <>
            <Button variant="ghost" onClick={() => navigate('/app/checks')}>
              返回历史
            </Button>
            <Button variant="secondary" onClick={download} loading={downloading} disabled={!result}>
              下载 Markdown
            </Button>
          </>
        }
      />

      {loading && <SkeletonCard className="h-40" />}

      {!loading && error && (
        <Empty
          title="打不开这份报告"
          desc={error}
          action={
            <Button variant="secondary" onClick={() => navigate('/app/checks')}>
              回检查历史
            </Button>
          }
        />
      )}

      {!loading && result && (
        <>
          <VerdictBanner stats={result.stats} ranLlm={result.ran_llm} routeNote={result.route_note} />
          <StatCards stats={result.stats} />
          <ReportLayout
            left={
              <RequirementTree
                items={items}
                selectedId={selected?.id ?? null}
                onSelect={setSelected}
              />
            }
            middle={
              <FindingDetail
                item={selected}
                finding={finding}
                verdict={verdict}
                sourceState={sourceState}
              />
            }
            right={
              <SourceViewer
                reportId={reportIdOf(result)}
                ruleId={selected?.id ?? null}
                source={source}
                loading={sourceLoading}
              />
            }
          />
        </>
      )}
    </div>
  )
}
