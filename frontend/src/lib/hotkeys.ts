import { useEffect, useLayoutEffect, useRef } from 'react'

type Handlers = Record<string, (event: KeyboardEvent) => void>

/**
 * Single-key shortcuts, like beets' prompts. They're ignored while typing in a field, and with a
 * modifier held, so they never get in the way of normal keyboard use.
 */
export function useHotkeys(handlers: Handlers): void {
  const current = useRef(handlers)
  useLayoutEffect(() => {
    current.current = handlers
  })

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (event.metaKey || event.ctrlKey || event.altKey) return
      const target = event.target as HTMLElement | null
      if (target && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName))) {
        return
      }
      const handler = current.current[event.key]
      if (handler) {
        event.preventDefault()
        handler(event)
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])
}
