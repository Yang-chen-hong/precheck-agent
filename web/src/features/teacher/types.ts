/** 教师端数据结构：字段与 `docs/frontend-api.md` §5、`assignment/batch.py::summarize` 对齐。 */

export type CheckModule = 'completeness' | 'answer' | 'similarity' | 'hygiene'

/** 四个检查模块的文案与后端 `_TEACHER_CHECK_IDS` 一一对应。 */
export const MODULE_LABELS: Record<CheckModule, string> = {
  completeness: '完整性',
  answer: '对错',
  similarity: '班级相似度',
  hygiene: '写作规范',
}

export const MODULES: Array<{ id: CheckModule; label: string; desc: string }> = [
  { id: 'completeness', label: '完整性', desc: '按要求条目逐条核对，缺哪项、写在哪一段' },
  { id: 'answer', label: '对错', desc: '对照参考答案要点判对错，需要先填参考答案' },
  { id: 'similarity', label: '班级相似度', desc: '班级内互查雷同，只作线索，需人工复核' },
  { id: 'hygiene', label: '写作规范', desc: '占位符、标点混用等确定性规则' },
]

export type PluginInfo = {
  id: string
  name: string
  description?: string
  majors?: string[]
  default_checks?: CheckModule[]
}

export type ProjectBrief = {
  id: string
  name: string
  created_at: string
  updated_at: string
  plugin: string
  /** 检查次数（简版），与 Project.runs 的数组不同 */
  runs: number
  latest: {
    at: string
    students: number
    avg_pass_rate: number
    high_risk: number
  } | null
}

export type ItemSlot = {
  id: string
  desc: string
  mandatory: boolean
  weight: number
  type: string
  missing: number
  partial: number
  missing_rate: number
  partial_rate: number
  error_rate: number
  advice: string
}

export type TypeRow = {
  type: string
  count: number
  avg_error_rate: number
}

export type StudentRow = {
  name: string
  pass_rate: number
  missing: number
  hard_missing: number
  review: number
  risk: string
  top_issues: string[]
  rank?: number
}

export type QuestionRow = {
  label: string
  wrong: number
  total: number
  missing: number
  partial: number
  error_rate: number
}

export type SimilarityPair = { a: string; b: string; similarity: number }

export type Similarity = {
  note?: string
  engine?: string
  threshold?: number
  pairs?: SimilarityPair[]
}

export type Hygiene = {
  with_issues?: Array<{ name: string; findings: Array<{ kind: string; detail: string }> }>
}

export type ClassSummary = {
  students: number
  failed: number
  requirement_count: number
  avg_pass_rate: number
  risk_counts: Record<string, number>
  items: ItemSlot[]
  type_rows: TypeRow[]
  rows: StudentRow[]
  ranking: StudentRow[]
  answer_points: number
  questions: QuestionRow[]
  checks?: CheckModule[]
  similarity?: Similarity
  hygiene?: Hygiene
}

export type Run = {
  id: string
  at: string
  students: number
  failed: number
  avg_pass_rate: number
  high_risk: number
  requirement_count: number
  answer_points: number
  summary: ClassSummary
  report_md: string
}

export type Project = {
  id: string
  name: string
  created_at: string
  updated_at: string
  requirement_text: string
  answer_key: string
  checks: CheckModule[]
  plugin: string
  runs: Run[]
}

export type Failure = { name: string; error: string }

export type BatchResult = {
  ok: boolean
  summary: ClassSummary
  report: string
  failures: Failure[]
}

/** 本地记录"上次提交"的规模，与服务端返回的分项结果一起显示"已处理 n/N"。 */
export type BatchRecord = {
  submitted: number
  result: BatchResult
}
