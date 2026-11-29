import { useQuery } from '@tanstack/react-query'

import { api, unwrap } from '@/api/client'

export const AUTH_KEY = ['auth'] as const

/** Whether setup is needed and who's signed in. */
export function useAuth() {
  return useQuery({
    queryKey: AUTH_KEY,
    queryFn: () => unwrap(api.GET('/api/auth/status')),
    staleTime: 60_000,
  })
}
