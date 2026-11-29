import { useEffect, useState } from 'react'

import type { TaggingJob } from '@/api/client'

const FINISHED = new Set(['completed', 'failed'])

export function isFinished(job: TaggingJob | undefined): boolean {
  return !!job && FINISHED.has(job.state)
}

/**
 * Follows a tagging job over its Server-Sent Events stream. Returns the job as it stands, with
 * progress messages as they arrive and the full result once it finishes.
 */
export function useJob(initial: TaggingJob | undefined): TaggingJob | undefined {
  // Live updates for the job being followed. They only apply while they belong to that job, so
  // switching to another job shows it straight away without resetting state in an effect.
  const [live, setLive] = useState<TaggingJob>()
  const current = live && initial && live.id === initial.id ? live : initial

  useEffect(() => {
    if (!initial || isFinished(initial)) return
    const base = (prev: TaggingJob | undefined) => (prev && prev.id === initial.id ? prev : initial)
    const source = new EventSource(`/api/tagging/jobs/${initial.id}/events`)
    source.addEventListener('progress', (event) => {
      const { message } = JSON.parse((event as MessageEvent).data) as { message: string }
      setLive((prev) => {
        const job = base(prev)
        const progress = job.progress ?? []
        return {
          ...job,
          state: 'running',
          progress: progress.includes(message) ? progress : [...progress, message],
        }
      })
    })
    for (const name of ['completed', 'failed']) {
      source.addEventListener(name, (event) => {
        setLive(JSON.parse((event as MessageEvent).data) as TaggingJob)
        source.close()
      })
    }
    // The stream ends when the job does, and the browser would otherwise reconnect.
    source.onerror = () => source.close()
    return () => source.close()
  }, [initial])

  return current
}
