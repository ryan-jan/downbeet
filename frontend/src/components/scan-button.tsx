import { useMutation, useQuery, useQueryClient, type QueryKey } from '@tanstack/react-query'
import { Loader2Icon, RefreshCwIcon } from 'lucide-react'
import { useEffect, useRef } from 'react'
import { toast } from 'sonner'

import { ApiError } from '@/api/client'
import { Button } from '@/components/ui/button'

type Report = { state: string; error?: string | null }

/**
 * Starts one of the server's background scans and follows it, polling only while it runs. When a
 * scan this page watched finishes, it says how it went and refreshes `refreshes`.
 */
export function ScanButton<R extends Report>({
  queryKey,
  status,
  start,
  label,
  progress,
  finished,
  refreshes,
  unavailable,
}: {
  queryKey: QueryKey
  status: () => Promise<R>
  start: () => Promise<R>
  label: string
  progress: (report: R) => string
  finished: (report: R) => string
  refreshes: QueryKey[]
  /** Shown instead of the button when the server says the scan isn't available (503). */
  unavailable: string
}) {
  const queryClient = useQueryClient()
  const report = useQuery({
    queryKey,
    queryFn: status,
    retry: false,
    refetchInterval: (query) => (query.state.data?.state === 'running' ? 1000 : false),
  })
  const running = report.data?.state === 'running'

  const wasRunning = useRef(false)
  useEffect(() => {
    if (running) {
      wasRunning.current = true
      return
    }
    if (!wasRunning.current || !report.data) return
    wasRunning.current = false
    for (const key of refreshes) queryClient.invalidateQueries({ queryKey: key })
    if (report.data.state === 'failed') toast.error(report.data.error ?? `${label} failed`)
    else toast.success(finished(report.data))
    // refreshes, label and finished are fixed for a page.
    // oxlint-disable-next-line react-hooks/exhaustive-deps
  }, [running, report.data, queryClient])

  const begin = useMutation({
    mutationFn: start,
    onSuccess: (started) => queryClient.setQueryData(queryKey, started),
    onError: (error) => toast.error(error.message),
  })

  if (report.error instanceof ApiError && report.error.status === 503) {
    return <p className="text-sm text-muted-foreground">{unavailable}</p>
  }
  return (
    <Button variant="outline" onClick={() => begin.mutate()} disabled={running || begin.isPending}>
      {running ? <Loader2Icon className="animate-spin" /> : <RefreshCwIcon />}
      {running && report.data ? progress(report.data) : label}
    </Button>
  )
}
