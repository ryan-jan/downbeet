import { useQuery } from '@tanstack/react-query'
import { CircleAlertIcon, CircleCheckIcon } from 'lucide-react'

import { api, unwrap } from '@/api/client'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'

/** A small status light for /healthz, with its warnings on hover. */
export function HealthIndicator() {
  const { data, isError } = useQuery({
    queryKey: ['health'],
    queryFn: () => unwrap(api.GET('/healthz')),
    refetchInterval: 60_000,
  })

  const warnings = isError ? ["Can't reach Downbeet"] : (data?.warnings ?? [])
  const ok = !!data && warnings.length === 0

  return (
    <Tooltip>
      <TooltipTrigger
        render={
          <span
            className="inline-flex items-center gap-1.5 text-sm text-muted-foreground"
            aria-label={ok ? 'Healthy' : `${warnings.length} warnings`}
          />
        }
      >
        {ok ? (
          <CircleCheckIcon className="size-4 text-emerald-600 dark:text-emerald-400" />
        ) : (
          <CircleAlertIcon className="size-4 text-amber-600 dark:text-amber-400" />
        )}
        <span className="hidden sm:inline">v{data?.version ?? '…'}</span>
      </TooltipTrigger>
      <TooltipContent className="max-w-sm">
        {warnings.length === 0 ? (
          'Everything looks fine.'
        ) : (
          <ul className="list-disc space-y-1 pl-4">
            {warnings.map((w) => (
              <li key={w}>{w}</li>
            ))}
          </ul>
        )}
      </TooltipContent>
    </Tooltip>
  )
}
