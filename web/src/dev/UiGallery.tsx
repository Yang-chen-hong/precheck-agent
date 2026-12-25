import { useState, type ReactNode } from 'react'
import {
  Badge,
  Button,
  Card,
  CardBody,
  CardDesc,
  CardFooter,
  CardHeader,
  CardTitle,
  Dialog,
  Empty,
  Input,
  Sheet,
  SkeletonCard,
  SkeletonText,
  Tabs,
  TBody,
  TD,
  TH,
  THead,
  TR,
  Table,
  Textarea,
  useToast,
} from '../components/ui'
import { cn } from '../lib/cn'

const swatches = [
  { name: '背景', token: '--bg', cls: 'bg-bg' },
  { name: '面板', token: '--panel', cls: 'bg-panel' },
  { name: '面板 2', token: '--panel2', cls: 'bg-panel2' },
  { name: '正文', token: '--fg', cls: 'bg-fg' },
  { name: '次要', token: '--dim', cls: 'bg-dim' },
  { name: '弱', token: '--weak', cls: 'bg-weak' },
  { name: '强调（唯一）', token: '--accent', cls: 'bg-accent' },
  { name: '危险', token: '--danger', cls: 'bg-danger' },
  { name: '成功', token: '--success', cls: 'bg-success' },
  { name: '提示', token: '--info', cls: 'bg-info' },
]

const typeScale = [
  { cls: 'text-h1 font-semibold', label: 'h1 · 28 / 1.3', sample: '检查报告' },
  { cls: 'text-h2 font-semibold', label: 'h2 · 20 / 1.45', sample: '最近检查任务' },
  { cls: 'text-h3 font-medium', label: 'h3 · 16 / 1.5', sample: '课程设计提交包预检' },
  { cls: 'text-body', label: 'body · 14 / 1.6', sample: '共 19 条确定性规则，其中 5 条未通过。' },
  { cls: 'text-sm text-dim', label: 'sm · 13 / 1.6', sample: '证据引用来自原文第 116–124 字。' },
  { cls: 'text-xs text-dim', label: 'xs · 12 / 1.5', sample: '更新时间 2026-12-25 14:20' },
  { cls: 'text-xxs text-weak uppercase tracking-wider', label: 'xxs · 11 / 1.45', sample: '状态' },
]

const tasks = [
  { name: '202530233001_张伟_实验报告.zip', state: '已完成', tone: 'success' as const, time: '38s' },
  { name: '202530233002_李娜_课程设计.zip', state: '分析中', tone: 'accent' as const, time: '12s' },
  { name: '202530233003_王强_实验报告.zip', state: '失败', tone: 'danger' as const, time: '—' },
]

function Section({ title, desc, children }: { title: string; desc?: string; children: ReactNode }) {
  return (
    <section className="flex flex-col gap-4 border-t border-line pt-8">
      <div>
        <h2 className="text-h2 font-semibold text-fg">{title}</h2>
        {desc && <p className="mt-1 text-sm text-dim">{desc}</p>}
      </div>
      {children}
    </section>
  )
}

export default function UiGallery() {
  const [theme, setTheme] = useState<'dark' | 'light'>('dark')
  const [tab, setTab] = useState('all')
  const [dialogOpen, setDialogOpen] = useState(false)
  const [sheetOpen, setSheetOpen] = useState(false)
  const toast = useToast()

  function switchTheme(next: 'dark' | 'light') {
    setTheme(next)
    document.documentElement.dataset.theme = next
  }

  return (
    <main className="mx-auto flex max-w-[1200px] flex-col gap-8 px-6 py-10">
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <p className="text-xxs font-semibold uppercase tracking-[0.16em] text-accent">Design tokens · T2</p>
          <h1 className="mt-2 text-h1 font-semibold text-fg">设计令牌与基础组件</h1>
          <p className="mt-2 max-w-[62ch] text-sm text-dim">
            单一强调色、两套主题（暗色默认 / 浅色）、语义状态色。所有组件只通过 variant / size 变体与语义类名组合，
            页面内不出现内联 style。
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button
            size="sm"
            variant={theme === 'dark' ? 'primary' : 'secondary'}
            onClick={() => switchTheme('dark')}
          >
            暗色
          </Button>
          <Button
            size="sm"
            variant={theme === 'light' ? 'primary' : 'secondary'}
            onClick={() => switchTheme('light')}
          >
            浅色
          </Button>
        </div>
      </header>

      <Section title="令牌 · 颜色" desc="强调色只有一个；危险 / 成功 / 提示只用于表达状态。">
        <div className="grid grid-cols-2 gap-2 md:grid-cols-3 xl:grid-cols-5">
          {swatches.map((item) => (
            <div
              key={item.token}
              className="flex items-center gap-2.5 rounded-card border border-line bg-panel px-3 py-2"
            >
              <span className={cn('size-6 shrink-0 rounded-ctl border border-line2', item.cls)} />
              <span className="min-w-0 flex-1">
                <span className="block text-xs text-fg">{item.name}</span>
                <code className="block truncate font-mono text-xxs text-weak">{item.token}</code>
              </span>
            </div>
          ))}
        </div>
      </Section>

      <Section title="令牌 · 字阶" desc="28 / 20 / 16 / 14 / 13 / 12 / 11，行高三档。">
        <div className="flex flex-col gap-3 rounded-card border border-line bg-panel px-5 py-4">
          {typeScale.map((row) => (
            <div key={row.label} className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
              <span className="w-[132px] shrink-0 font-mono text-xxs text-weak">{row.label}</span>
              <span className={cn('min-w-0', row.cls)}>{row.sample}</span>
            </div>
          ))}
        </div>
      </Section>

      <Section title="Button" desc="4 个 variant × 2 个 size；进行中只加 loading，不改变尺寸。">
        <div className="flex flex-col gap-4 rounded-card border border-line bg-panel p-5">
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="primary">新建检查</Button>
            <Button variant="secondary">查看报告</Button>
            <Button variant="ghost">取消</Button>
            <Button variant="danger">删除任务</Button>
            <Button variant="primary" loading>
              检查中
            </Button>
            <Button variant="secondary" disabled>
              不可用
            </Button>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Button size="sm" variant="primary">
              小号主操作
            </Button>
            <Button size="sm">小号次操作</Button>
            <Button size="sm" variant="ghost">
              小号幽灵
            </Button>
          </div>
          <div className="max-w-[360px]">
            <Button variant="primary" block>
              撑满父容器
            </Button>
          </div>
        </div>
      </Section>

      <Section title="Input / Textarea" desc="默认、说明、错误、禁用四种状态；错误只用危险色标注该控件。">
        <div className="grid gap-4 md:grid-cols-2">
          <Input label="用户名" placeholder="输入用户名" hint="仅用于登录，不公开显示。" />
          <Input label="密码" type="password" placeholder="至少 6 位" error="密码长度不足 6 位。" />
          <Input label="只读字段" defaultValue="uicheck" disabled />
          <Textarea label="老师要求原文" placeholder="粘贴课程设计要求…" hint="支持多段文本。" />
        </div>
      </Section>

      <Section title="Card" desc="卡片圆角 12，面板 16，边框统一 1px --line。">
        <Card>
          <CardHeader>
            <div>
              <CardTitle>实验报告提交包预检</CardTitle>
              <CardDesc className="mt-1">19 条规则 · 5 条未通过 · 用时 38s</CardDesc>
            </div>
            <Badge tone="success" dot>
              已完成
            </Badge>
          </CardHeader>
          <CardBody>
            <p className="text-sm text-dim">
              缺少 README.md 与实验数据表；引用格式未统一为 GB/T 7714。建议先补根目录说明文件，再处理引用格式。
            </p>
          </CardBody>
          <CardFooter>
            <Button size="sm" variant="ghost">
              重新检查
            </Button>
            <Button size="sm" variant="primary">
              查看报告
            </Button>
          </CardFooter>
        </Card>
      </Section>

      <Section title="Badge" desc="状态徽标：文字 + 同色点，不使用装饰性色彩。">
        <div className="flex flex-wrap items-center gap-2">
          <Badge>草稿</Badge>
          <Badge tone="accent" dot>
            分析中
          </Badge>
          <Badge tone="success" dot>
            已完成
          </Badge>
          <Badge tone="danger" dot>
            失败
          </Badge>
          <Badge tone="info">仅规则层</Badge>
        </div>
      </Section>

      <Section title="Tabs" desc="下划线式页签，键盘左右方向键可切换。">
        <Tabs
          value={tab}
          onChange={setTab}
          items={[
            { value: 'all', label: '全部', count: 12 },
            { value: 'open', label: '进行中', count: 2 },
            { value: 'done', label: '已完成', count: 9 },
          ]}
        />
        <p className="text-sm text-dim">当前页签：{tab}</p>
      </Section>

      <Section title="Table" desc="任务列表用表格语义，状态列放徽标。">
        <Table>
          <THead>
            <TR>
              <TH>文档</TH>
              <TH>状态</TH>
              <TH>耗时</TH>
              <TH>操作</TH>
            </TR>
          </THead>
          <TBody>
            {tasks.map((task) => (
              <TR key={task.name}>
                <TD className="text-fg">{task.name}</TD>
                <TD>
                  <Badge tone={task.tone} dot>
                    {task.state}
                  </Badge>
                </TD>
                <TD className="tabular-nums">{task.time}</TD>
                <TD>
                  <Button size="sm" variant="ghost">
                    查看报告
                  </Button>
                </TD>
              </TR>
            ))}
          </TBody>
        </Table>
      </Section>

      <Section title="Empty" desc="空态必须带一句解释和一个主动作。">
        <Empty
          title="还没有检查记录"
          desc="上传一个 .zip 提交包，30 秒内得到确定性规则层的结论。"
          action={
            <Button variant="primary">
              新建检查
            </Button>
          }
        />
      </Section>

      <Section title="Skeleton" desc="加载态用骨架屏，不用「正在加载…」四个字。">
        <div className="grid gap-4 md:grid-cols-2">
          <Card>
            <CardBody>
              <SkeletonText lines={4} />
            </CardBody>
          </Card>
          <SkeletonCard />
        </div>
      </Section>

      <Section title="Dialog" desc="居中浮层，Esc 与点击遮罩关闭。">
        <div className="flex flex-wrap gap-2">
          <Button onClick={() => setDialogOpen(true)}>打开浮层</Button>
        </div>
        <Dialog
          open={dialogOpen}
          onClose={() => setDialogOpen(false)}
          title="只跑规则层？"
          description="跳过语义层（R07–R10），仅用确定性规则给出结论，通常在 5 秒内完成。"
          footer={
            <>
              <Button variant="ghost" onClick={() => setDialogOpen(false)}>
                取消
              </Button>
              <Button variant="primary" onClick={() => setDialogOpen(false)}>
                开始检查
              </Button>
            </>
          }
        >
          <p className="text-sm text-dim">语义层需要配置模型 Key；未配置时只能跑规则层。</p>
        </Dialog>
      </Section>

      <Section title="Sheet" desc="移动端导航与筛选面板，左右两侧均可。">
        <div className="flex flex-wrap gap-2">
          <Button onClick={() => setSheetOpen(true)}>打开抽屉</Button>
        </div>
        <Sheet open={sheetOpen} onClose={() => setSheetOpen(false)} title="筛选" footer={<Button block variant="primary" onClick={() => setSheetOpen(false)}>应用</Button>}>
          <div className="flex flex-col gap-3">
            <Input label="课程" placeholder="全部课程" />
            <Input label="时间范围" placeholder="最近 30 天" />
          </div>
        </Sheet>
      </Section>

      <Section title="Toast" desc="操作反馈浮在右下角，3.2 秒自动消失。">
        <div className="flex flex-wrap gap-2">
          <Button onClick={() => toast({ title: '已保存', tone: 'success' })}>成功</Button>
          <Button onClick={() => toast({ title: '上传失败', desc: '文件不是 .zip 格式', tone: 'danger' })}>
            失败
          </Button>
          <Button onClick={() => toast({ title: '已切换到规则层', tone: 'info' })}>提示</Button>
          <Button onClick={() => toast({ title: '已复制报告链接' })}>中性</Button>
        </div>
      </Section>
    </main>
  )
}
