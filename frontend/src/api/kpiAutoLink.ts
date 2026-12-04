// Auto-link: the AI suggests what KPIs link to, as a background job, and its suggestions wait
// for a decision in the Link suggestions tab (spec §6.13).
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError } from "./client";
import { useApiClient } from "./context";
import type { components } from "./schema";

export type AutoLinkJob = components["schemas"]["AutoLinkJob"];
export type LinkSuggestion = components["schemas"]["LinkSuggestion"];

const ACTIVE: ReadonlySet<AutoLinkJob["status"]> = new Set([
  "queued",
  "running",
  "paused",
]);
const REFRESH_MS = 3_000;

/** Whether the job has not ended yet. */
export function isAutoLinkRunning(
  job: AutoLinkJob | null | undefined,
): boolean {
  return job != null && ACTIVE.has(job.status);
}

const kpisKey = (workspaceId: string) =>
  ["workspace", workspaceId, "kpis"] as const;
const jobKey = (workspaceId: string) =>
  [...kpisKey(workspaceId), "auto-link"] as const;
const suggestionsKey = (workspaceId: string) =>
  [...kpisKey(workspaceId), "link-suggestions"] as const;

/** The Workspace's newest Auto-link job (owners and editors); refreshed while it runs. */
export function useAutoLinkJob(workspaceId: string, enabled: boolean) {
  const client = useApiClient();
  return useQuery({
    queryKey: jobKey(workspaceId),
    enabled,
    retry: false,
    refetchInterval: (query) =>
      isAutoLinkRunning(query.state.data) ? REFRESH_MS : false,
    queryFn: async (): Promise<AutoLinkJob | null> => {
      const { data, error, response } = await client.GET(
        "/api/v1/workspaces/{workspace_id}/kpi-auto-link",
        { params: { path: { workspace_id: workspaceId } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data.job ?? null;
    },
  });
}

/**
 * Start the job for every KPI without links (`kpiId` null) or for one KPI. Fails with
 * `kpi_auto_link_running` (409) while one runs, and `kpi_auto_link_unavailable` (409) before
 * Core or Mart has tables.
 */
export function useStartAutoLink(workspaceId: string) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (kpiId: string | null) => {
      const { data, error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/kpi-auto-link",
        {
          params: { path: { workspace_id: workspaceId } },
          body: kpiId === null ? { scope: "all" } : { kpi_id: kpiId },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: (job) =>
      queryClient.setQueryData<AutoLinkJob | null>(jobKey(workspaceId), job),
    onSettled: () =>
      queryClient.invalidateQueries({ queryKey: jobKey(workspaceId) }),
  });
}

/** The waiting link suggestions (owners and editors), stale ones flagged. */
export function useLinkSuggestions(workspaceId: string, enabled: boolean) {
  const client = useApiClient();
  return useQuery({
    queryKey: suggestionsKey(workspaceId),
    enabled,
    queryFn: async (): Promise<LinkSuggestion[]> => {
      const { data, error, response } = await client.GET(
        "/api/v1/workspaces/{workspace_id}/kpi-link-suggestions",
        { params: { path: { workspace_id: workspaceId } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data.items;
    },
  });
}

function useAfterDecision(workspaceId: string) {
  const queryClient = useQueryClient();
  return () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: kpisKey(workspaceId) }),
      queryClient.invalidateQueries({
        queryKey: ["workspace", workspaceId, "score"],
      }),
    ]);
}

/** Accept one suggestion: it saves the links or the mark. Fails with `version_conflict` (409)
 * or `stale_suggestion` (409). */
export function useAcceptLinkSuggestion(workspaceId: string) {
  const client = useApiClient();
  const settled = useAfterDecision(workspaceId);
  return useMutation({
    mutationFn: async (
      suggestion: Pick<LinkSuggestion, "kpi_id" | "version">,
    ) => {
      const { error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/kpi-link-suggestions/{kpi_id}/accept",
        {
          params: {
            path: { workspace_id: workspaceId, kpi_id: suggestion.kpi_id },
          },
          body: { version: suggestion.version },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
    },
    onSuccess: settled,
  });
}

/** Accept every suggestion that can be, or only one Source System's; stale ones stay. */
export function useAcceptAllLinkSuggestions(workspaceId: string) {
  const client = useApiClient();
  const settled = useAfterDecision(workspaceId);
  return useMutation({
    mutationFn: async (systemId: string | null) => {
      const { data, error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/kpi-link-suggestions/accept-all",
        {
          params: {
            path: { workspace_id: workspaceId },
            query: systemId ? { source_system_id: systemId } : {},
          },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: settled,
  });
}

/** Reject one suggestion (a stale one too). */
export function useRejectLinkSuggestion(workspaceId: string) {
  const client = useApiClient();
  const settled = useAfterDecision(workspaceId);
  return useMutation({
    mutationFn: async (kpiId: string) => {
      const { error, response } = await client.DELETE(
        "/api/v1/workspaces/{workspace_id}/kpi-link-suggestions/{kpi_id}",
        { params: { path: { workspace_id: workspaceId, kpi_id: kpiId } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
    },
    onSuccess: settled,
  });
}
