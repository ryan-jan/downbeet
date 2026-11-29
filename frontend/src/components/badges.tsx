import type { InboxSource, InboxState } from '@/api/client'
import { Badge } from '@/components/ui/badge'
import { cn } from '@/lib/utils'

const SOURCE_LABELS: Record<InboxSource, string> = {
  'lidarr-unmatched': 'Lidarr unmatched',
  proposal: 'Rejected proposal',
  folder: 'Watched folder',
  webhook: 'Lidarr webhook',
  manual: 'Added by hand',
  library: 'From the library',
}

export function SourceBadge({ source }: { source: InboxSource }) {
  return <Badge variant="outline">{SOURCE_LABELS[source] ?? source}</Badge>
}

const STATE_STYLES: Record<InboxState, string> = {
  new: 'bg-sky-100 text-sky-900 dark:bg-sky-950 dark:text-sky-200',
  in_progress: 'bg-amber-100 text-amber-900 dark:bg-amber-950 dark:text-amber-200',
  tagged: 'bg-emerald-100 text-emerald-900 dark:bg-emerald-950 dark:text-emerald-200',
  skipped: 'bg-muted text-muted-foreground',
  matched: 'bg-violet-100 text-violet-900 dark:bg-violet-950 dark:text-violet-200',
}

export function StateBadge({ state }: { state: InboxState }) {
  return (
    <Badge className={cn('border-transparent', STATE_STYLES[state])}>
      {state.replace('_', ' ')}
    </Badge>
  )
}

export function CandidateSourceBadge({ source }: { source: string }) {
  const style =
    source === 'MusicBrainz'
      ? 'bg-orange-100 text-orange-900 dark:bg-orange-950 dark:text-orange-200'
      : source === 'Discogs'
        ? 'bg-zinc-200 text-zinc-900 dark:bg-zinc-800 dark:text-zinc-100'
        : 'bg-muted text-foreground'
  return <Badge className={cn('border-transparent', style)}>{source}</Badge>
}
