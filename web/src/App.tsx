import { lazy, Suspense, type ReactNode } from 'react'
import { BrowserRouter, Navigate, Route, Routes } from 'react-router-dom'
import AppShell from './components/layout/AppShell'
import { PageHeader } from './components/layout/PageHeader'
import { Button, Empty, SkeletonCard } from './components/ui'
import { readSession } from './lib/auth'

const PortalPage = lazy(() => import('./features/portal/PortalPage'))
const LoginPage = lazy(() => import('./features/auth/LoginPage'))
const WorkbenchPage = lazy(() => import('./features/checks/WorkbenchPage'))
const UiGallery = lazy(() => import('./dev/UiGallery'))

function RequireAuth({ children }: { children: ReactNode }) {
  return readSession() ? <>{children}</> : <Navigate to="/login" replace />
}

/** 占位页：本批次不实现，但路由先立住，避免导航点了 404。 */
function Soon({ title, desc }: { title: string; desc: string }) {
  return (
    <div className="mx-auto flex w-full max-w-[1200px] flex-col gap-6">
      <PageHeader title={title} desc={desc} />
      <Empty
        title="这一页还没排到"
        desc="按报告的执行顺序，它在后续批次里落地；入口先占位，点开不会 404。"
        action={
          <Button variant="secondary" disabled>
            建设中
          </Button>
        }
      />
    </div>
  )
}

function Loading() {
  return (
    <div className="flex min-h-full items-center justify-center px-6">
      <SkeletonCard className="w-full max-w-[420px]" />
    </div>
  )
}

export default function App() {
  return (
    <BrowserRouter>
      <Suspense fallback={<Loading />}>
        <Routes>
          <Route path="/" element={<PortalPage />} />
          <Route path="/login" element={<LoginPage />} />
          <Route path="/dev/ui" element={<UiGallery />} />

          <Route
            path="/app"
            element={
              <RequireAuth>
                <AppShell />
              </RequireAuth>
            }
          >
            <Route index element={<WorkbenchPage />} />
            <Route path="new" element={<Soon title="新建检查" desc="上传提交包、选择模式并开始检查。" />} />
            <Route path="checks" element={<Soon title="检查历史" desc="所有检查任务与状态。" />} />
            <Route path="checks/:id" element={<Soon title="检查报告" desc="要求导航、判定理由与原文三栏。" />} />
            <Route path="materials" element={<Soon title="资料库" desc="按课程聚合的学习资料与笔记。" />} />
            <Route path="schedule" element={<Soon title="课表" desc="本周课程安排。" />} />
            <Route path="mistakes" element={<Soon title="错题复盘" desc="从报告里沉淀下来的问题清单。" />} />
          </Route>

          <Route
            path="/settings"
            element={
              <RequireAuth>
                <div className="mx-auto flex w-full max-w-[720px] flex-col gap-6 px-6 py-10">
                  <PageHeader title="设置" desc="个人资料、AI 模型、通知与安全。" />
                  <Empty title="设置中心待接入" desc="模型配置会在 T7 从工作台收进这里。" />
                </div>
              </RequireAuth>
            }
          />

          <Route path="*" element={<Navigate to="/" replace />} />
        </Routes>
      </Suspense>
    </BrowserRouter>
  )
}
