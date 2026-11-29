import { useQuery } from '@tanstack/react-query'
import { createFileRoute } from '@tanstack/react-router'
import { ExternalLinkIcon, LinkIcon } from 'lucide-react'
import { useMemo, useState } from 'react'

import { api, unwrap } from '@/api/client'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table'
import { filterMappings, ORIGIN_LABELS } from '@/lib/mappings'
import { plural } from '@/lib/utils'

const SHOWN = 200

export const Route = createFileRoute('/mappings')({
  component: MappingsPage,
})

function MappingsPage() {
  const mappings = useQuery({
    queryKey: ['mappings'],
    queryFn: () => unwrap(api.GET('/api/mappings')),
  })
  const [text, setText] = useState('')
  const [origin, setOrigin] = useState('any')
  const [limit, setLimit] = useState(SHOWN)
  const found = useMemo(
    () => filterMappings(mappings.data ?? [], text, origin === 'any' ? undefined : origin),
    [mappings.data, text, origin],
  )

  return (
    <div className="space-y-4">
      <div className="max-w-2xl">
        <h1 className="text-xl font-semibold">Mappings</h1>
        <p className="text-sm text-muted-foreground">
          The IDs Downbeet tells Lidarr about. Each one is a release ID from another source, such as
          Discogs, that Lidarr should match to one of its MusicBrainz releases. Change them with{' '}
          <code className="text-xs">downbeet mappings</code> or the API.
        </p>
      </div>

      <div className="flex flex-wrap items-center gap-2">
        <Input
          value={text}
          onChange={(e) => {
            setText(e.target.value)
            setLimit(SHOWN)
          }}
          placeholder="Source ID or MusicBrainz ID"
          aria-label="Filter"
          className="w-64"
        />
        <Select
          items={[
            { value: 'any', label: 'Any origin' },
            ...Object.entries(ORIGIN_LABELS).map(([value, label]) => ({ value, label })),
          ]}
          value={origin}
          onValueChange={(value) => {
            setOrigin(value as string)
            setLimit(SHOWN)
          }}
        >
          <SelectTrigger className="w-48" aria-label="Origin">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value="any">Any origin</SelectItem>
            {Object.entries(ORIGIN_LABELS).map(([value, label]) => (
              <SelectItem key={value} value={value}>
                {label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        {mappings.data && (
          <span className="text-sm text-muted-foreground sm:ml-auto">
            {found.length === mappings.data.length
              ? plural(found.length, 'mapping')
              : `${found.length} of ${mappings.data.length}`}
          </span>
        )}
      </div>

      {mappings.error ? (
        <p className="text-destructive">{mappings.error.message}</p>
      ) : !mappings.data ? (
        <Skeleton className="h-40 w-full" />
      ) : !found.length ? (
        <div className="flex flex-col items-center gap-2 rounded-xl border border-dashed py-16 text-center text-muted-foreground">
          <LinkIcon className="size-8" />
          <p>
            {mappings.data.length
              ? 'No mappings match.'
              : 'No mappings yet. The backfill, accepted proposals and the bridge record them.'}
          </p>
        </div>
      ) : (
        <>
          <div className="overflow-hidden rounded-xl border">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Source ID</TableHead>
                  <TableHead>Lidarr release</TableHead>
                  <TableHead className="hidden md:table-cell">Origin</TableHead>
                  <TableHead className="hidden lg:table-cell">Updated</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {found.slice(0, limit).map((m) => (
                  <TableRow key={m.source_id}>
                    <TableCell>
                      <span className="font-medium">{m.source_id}</span>
                      <span className="block text-xs text-muted-foreground">{m.source}</span>
                    </TableCell>
                    <TableCell className="max-w-0 w-full">
                      <span className="flex items-center gap-2">
                        <a
                          href={`https://musicbrainz.org/release/${m.release_id}`}
                          target="_blank"
                          rel="noreferrer"
                          className="truncate font-mono text-xs hover:underline"
                          title="The release on MusicBrainz"
                        >
                          {m.release_id}
                        </a>
                        {m.lidarr_album_url && (
                          <a
                            href={m.lidarr_album_url}
                            target="_blank"
                            rel="noreferrer"
                            className="inline-flex shrink-0 items-center gap-0.5 text-xs text-muted-foreground hover:text-foreground"
                          >
                            Lidarr <ExternalLinkIcon className="size-3" />
                          </a>
                        )}
                      </span>
                    </TableCell>
                    <TableCell className="hidden md:table-cell">
                      <Badge variant="outline">{ORIGIN_LABELS[m.origin] ?? m.origin}</Badge>
                    </TableCell>
                    <TableCell className="hidden whitespace-nowrap text-sm text-muted-foreground lg:table-cell">
                      {new Date(m.updated_at).toLocaleDateString()}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
          {found.length > limit && (
            <Button variant="outline" size="sm" onClick={() => setLimit((n) => n + SHOWN)}>
              Show {Math.min(SHOWN, found.length - limit)} more
            </Button>
          )}
        </>
      )}
    </div>
  )
}
