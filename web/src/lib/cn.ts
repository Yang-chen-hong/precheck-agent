/** 拼接 className：只过滤假值，不做条件对象语法，保持调用处一眼可读。 */
export function cn(...parts: Array<string | false | null | undefined>): string {
  return parts.filter(Boolean).join(' ')
}
