export { cn } from "cn"

/** "1 album", "2 albums". */
export function plural(n: number, one: string, many = `${one}s`): string {
  return `${n} ${n === 1 ? one : many}`
}
