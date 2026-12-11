// The Workspace's Audit page (owners only): design changes and jobs started or cancelled.
import {
  keepPreviousData,
  useInfiniteQuery,
  useQuery,
} from "@tanstack/react-query";

import { ApiError } from "./client";
import { useApiClient } from "./context";
import type { components } from "./schema";

export type AuditEntry = components["schemas"]["AuditEntry"];
export type AuditPage = components["schemas"]["AuditPage"];
export type AuditActor = components["schemas"]["AuditActor"];
export type AuditAction = AuditEntry["action"];

/** The page's filters: one kind of change, one actor (a user id, or `system`), a date range. */
export interface AuditFilters {
  action?: AuditAction;
  actor?: string;
  since?: string;
  until?: string;
}

const auditKey = (workspaceId: string) =>
  ["workspace", workspaceId, "audit"] as const;

/** The Workspace's entries, newest first, a page at a time. */
export function useAudit(workspaceId: string, filters: AuditFilters) {
  const client = useApiClient();
  return useInfiniteQuery({
    queryKey: [...auditKey(workspaceId), filters],
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last: AuditPage) => last.next_cursor ?? undefined,
    placeholderData: keepPreviousData,
    queryFn: async ({ pageParam }): Promise<AuditPage> => {
      const { data, error, response } = await client.GET(
        "/api/v1/workspaces/{workspace_id}/audit",
        {
          params: {
            path: { workspace_id: workspaceId },
            query: { ...filters, cursor: pageParam },
          },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
  });
}

/**
 * Who the entries name, for the Who filter: members, former members, then System. It
 * shares the audit's key prefix, so invalidating the audit refreshes it too, and it is
 * fetched again each time the page opens so new actors appear.
 */
export function useAuditActors(workspaceId: string) {
  const client = useApiClient();
  return useQuery({
    queryKey: [...auditKey(workspaceId), "actors"],
    staleTime: 0,
    refetchOnMount: "always",
    queryFn: async () => {
      const { data, error, response } = await client.GET(
        "/api/v1/workspaces/{workspace_id}/audit/actors",
        { params: { path: { workspace_id: workspaceId } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
  });
}
