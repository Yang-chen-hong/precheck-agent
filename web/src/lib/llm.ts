/** 用户自己的模型配置：只存浏览器，key 名与旧前端一致（pk_llm_key/base/model）。 */
export type LlmConfig = {
  key: string
  base: string
  model: string
}

export const DEFAULT_BASE = 'https://api.deepseek.com/v1'
export const DEFAULT_MODEL = 'deepseek-chat'

const KEYS = { key: 'pk_llm_key', base: 'pk_llm_base', model: 'pk_llm_model' } as const

export const providers = [
  { id: 'deepseek', label: 'DeepSeek', base: DEFAULT_BASE, model: DEFAULT_MODEL },
  { id: 'openai', label: 'OpenAI', base: 'https://api.openai.com/v1', model: 'gpt-4o-mini' },
  { id: 'custom', label: '自定义', base: '', model: '' },
] as const

export type ProviderId = (typeof providers)[number]['id']

export function readLlm(): LlmConfig {
  return {
    key: localStorage.getItem(KEYS.key) ?? '',
    base: localStorage.getItem(KEYS.base) || DEFAULT_BASE,
    model: localStorage.getItem(KEYS.model) || DEFAULT_MODEL,
  }
}

export function writeLlm(config: LlmConfig): void {
  const key = config.key.trim()
  if (key) localStorage.setItem(KEYS.key, key)
  else localStorage.removeItem(KEYS.key)
  localStorage.setItem(KEYS.base, config.base.trim() || DEFAULT_BASE)
  localStorage.setItem(KEYS.model, config.model.trim() || DEFAULT_MODEL)
}

export function clearLlm(): void {
  for (const name of Object.values(KEYS)) localStorage.removeItem(name)
}

/** 以 Base URL 推断服务商，用于顶栏状态行，不做网络探测。 */
export function providerLabel(base: string): string {
  if (base.includes('deepseek')) return 'DeepSeek'
  if (base.includes('openai')) return 'OpenAI'
  return '自定义'
}

export function providerOfBase(base: string): ProviderId {
  if (base.includes('deepseek')) return 'deepseek'
  if (base.includes('openai')) return 'openai'
  return 'custom'
}

/** 请求头与旧版一致：Base/Model 总是带，Key 只在配置后带。 */
export function llmHeaders(config: LlmConfig = readLlm()): Record<string, string> {
  const headers: Record<string, string> = {
    'X-LLM-Base': config.base.trim() || DEFAULT_BASE,
    'X-LLM-Model': config.model.trim() || DEFAULT_MODEL,
  }
  const key = config.key.trim()
  if (key) headers['X-LLM-Key'] = key
  return headers
}
