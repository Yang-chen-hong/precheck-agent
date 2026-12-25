import { useNavigate } from 'react-router-dom'
import { Badge, Button, Card, CardBody, CardDesc, CardFooter, CardHeader, CardTitle } from '../../components/ui'
import { readSession } from '../../lib/auth'

const capabilities = [
  {
    index: '01',
    title: '提交包预检',
    desc: '19 条确定性规则覆盖目录结构、文件命名、依赖与文档卫生。不调用模型也能给结论，规则命中与否都是可复核的。',
  },
  {
    index: '02',
    title: '要求对照检查',
    desc: '把老师的要求拆成原子条目，逐条比对稿件：缺哪一项、写在哪一段，都能指出来。',
  },
  {
    index: '03',
    title: '结论带证据',
    desc: '每条判定都附原文偏移，点一下跳到那一句话。没有原文依据的判定会明确标注为结构判定。',
  },
]

const steps = [
  { label: '上传', desc: '提交包或稿件' },
  { label: '解析', desc: '结构、要求与原文' },
  { label: '判定', desc: '规则层 + 语义层' },
  { label: '报告', desc: '结论与原文互跳' },
]

const previewRows = [
  { title: '根目录缺少 README.md', level: '严重', tone: 'danger' as const },
  { title: '实验数据表未随包提交', level: '严重', tone: 'danger' as const },
  { title: '引用格式未统一为 GB/T 7714', level: '提醒', tone: 'accent' as const },
]

export default function PortalPage() {
  const navigate = useNavigate()
  const session = readSession()

  return (
    <div className="min-h-full bg-bg">
      <header className="mx-auto flex h-16 w-full max-w-[1200px] items-center justify-between gap-4 px-6">
        <div className="flex items-center gap-2.5">
          <span className="grid size-7 place-items-center rounded-ctl bg-accent text-xs font-bold text-accent-fg">
            P
          </span>
          <span className="text-sm font-semibold tracking-tight">Precheck Agent</span>
          <span className="hidden text-xxs text-weak sm:block">学术质量检查</span>
        </div>
        <div className="flex items-center gap-2">
          {session ? (
            <Button size="sm" variant="primary" onClick={() => navigate('/app')}>
              进入工作台
            </Button>
          ) : (
            <>
              <Button size="sm" variant="ghost" onClick={() => navigate('/login')}>
                登录
              </Button>
              <Button size="sm" onClick={() => navigate('/login?role=teacher')}>
                教师入口
              </Button>
            </>
          )}
        </div>
      </header>

      <section className="mx-auto grid w-full max-w-[1200px] items-center gap-12 px-6 pb-16 pt-10 lg:grid-cols-[1.05fr_0.95fr] lg:pb-24 lg:pt-16">
        <div>
          <p className="text-xxs font-semibold uppercase tracking-[0.18em] text-accent">
            Academic Quality Assurance
          </p>
          <h1 className="mt-4 text-display font-semibold tracking-tight text-fg">
            提交之前，
            <br />
            先把问题查出来
          </h1>
          <p className="mt-5 max-w-[52ch] text-body text-dim">
            Precheck Agent
            把提交包、稿件和老师的要求放在一起比对，给出可复核的判定与原文证据。它不猜分数，只把结构性问题提前暴露。
          </p>
          <div className="mt-8 flex flex-wrap items-center gap-3">
            <Button size="md" variant="primary" onClick={() => navigate('/login?role=student')}>
              我是学生
            </Button>
            <Button size="md" onClick={() => navigate('/login?role=teacher')}>
              我是教师
            </Button>
            <span className="text-xs text-weak">已有账号可直接登录</span>
          </div>
          <dl className="mt-10 grid max-w-[420px] grid-cols-3 gap-4 border-t border-line pt-5">
            <div>
              <dt className="text-xxs uppercase tracking-wider text-weak">规则</dt>
              <dd className="mt-1 text-h2 font-semibold tabular-nums text-fg">19</dd>
            </div>
            <div>
              <dt className="text-xxs uppercase tracking-wider text-weak">判定层</dt>
              <dd className="mt-1 text-h2 font-semibold text-fg">2 路</dd>
            </div>
            <div>
              <dt className="text-xxs uppercase tracking-wider text-weak">证据</dt>
              <dd className="mt-1 text-h2 font-semibold text-fg">定位到句</dd>
            </div>
          </dl>
        </div>

        <Card className="lg:translate-y-2">
          <CardHeader>
            <div className="min-w-0">
              <CardTitle className="truncate">实验报告提交包</CardTitle>
              <CardDesc className="mt-1">19 条规则 · 5 条未通过 · 2 严重</CardDesc>
            </div>
            <Badge tone="success" dot>
              已完成
            </Badge>
          </CardHeader>
          <CardBody className="flex flex-col gap-0 p-0">
            {previewRows.map((row) => (
              <div
                key={row.title}
                className="flex items-center justify-between gap-3 border-b border-line px-5 py-3 last:border-0"
              >
                <span className="min-w-0 truncate text-sm text-fg">{row.title}</span>
                <Badge tone={row.tone}>{row.level}</Badge>
              </div>
            ))}
          </CardBody>
          <CardFooter className="justify-between">
            <span className="text-xxs text-weak">报告示意</span>
            <span className="text-xs text-accent">点判定可跳原文 →</span>
          </CardFooter>
        </Card>
      </section>

      <section className="border-t border-line bg-bg2">
        <div className="mx-auto grid w-full max-w-[1200px] gap-6 px-6 py-14 md:grid-cols-3">
          {capabilities.map((item) => (
            <div key={item.index}>
              <p className="font-mono text-xs text-accent">{item.index}</p>
              <h2 className="mt-2 text-h3 font-semibold text-fg">{item.title}</h2>
              <p className="mt-2 text-sm text-dim">{item.desc}</p>
            </div>
          ))}
        </div>
      </section>

      <section className="mx-auto w-full max-w-[1200px] px-6 py-14">
        <div className="flex flex-wrap items-end justify-between gap-2">
          <h2 className="text-h2 font-semibold text-fg">怎么用</h2>
          <p className="text-sm text-dim">一次检查四步，过程中不打断你写作业。</p>
        </div>
        <ol className="mt-6 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {steps.map((step, index) => (
            <li key={step.label} className="rounded-card border border-line bg-panel px-5 py-4">
              <span className="font-mono text-xxs text-weak">STEP {index + 1}</span>
              <p className="mt-1.5 text-h3 font-medium text-fg">{step.label}</p>
              <p className="mt-1 text-xs text-dim">{step.desc}</p>
            </li>
          ))}
        </ol>
      </section>

      <footer className="border-t border-line">
        <div className="mx-auto flex w-full max-w-[1200px] flex-wrap items-center justify-between gap-3 px-6 py-6 text-xs text-weak">
          <p className="max-w-[62ch]">
            提交内容仅用于生成你账号下的检查报告；报告与原文快照按账号隔离，只有你本人可以打开。
          </p>
          <button
            type="button"
            onClick={() => navigate('/login')}
            className="text-accent underline underline-offset-4"
          >
            登录
          </button>
        </div>
      </footer>
    </div>
  )
}
