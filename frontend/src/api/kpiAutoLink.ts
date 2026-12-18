// Auto-link: the AI suggests what KPIs link to, as a background job, and its suggestions wait
// for a decision in the Link suggestions tab (spec §6.13).
import {
  keepPreviousData,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useEffect, useRef } from "react";

import { ApiError } from "./client";
import { useApiClient } from "./context";
import type { components } from "./schema";

export type AutoLinkJob = components["schemas"]["AutoLinkJob"];
export type LinkSuggestion = components["schemas"]["LinkSuggestion"];
export type SkippedLink = components["schemas"]["SkippedActionOut"];
/** Which KPIs a run reads: every live or accepted one, those with no links and no mark, or
 * linked ones without Formula SQL. */
export type AutoLinkScope = "all" | "unlinked" | "without_sql";
/** What to Auto-link: a scope, or one KPI. */
export type AutoLinkTarget = { scope: AutoLinkScope } | { kpiId: string };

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
const skippedKey = (workspaceId: string) =>
  ["workspace", workspaceId, "skipped-actions", "auto_link", "kpi"] as const;
const SKIPPED_SCOPE = { source: "auto_link", layer: "kpi" } as const;

/** The Workspace's newest Auto-link job (owners and editors); refreshed while it runs. */
export function useAutoLinkJob(workspaceId: string, enabled: boolean) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  const job = useQuery({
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
  // When a run ends, its suggestions, skipped list and the KPIs load again.
  const running = isAutoLinkRunning(job.data);
  const wasRunning = useRef(running);
  useEffect(() => {
    if (wasRunning.current && !running) {
      void queryClient.invalidateQueries({
        queryKey: kpisKey(workspaceId),
        predicate: (query) => query.queryKey.at(-1) !== "auto-link",
      });
      void queryClient.invalidateQueries({ queryKey: skippedKey(workspaceId) });
    }
    wasRunning.current = running;
  }, [running, queryClient, workspaceId]);
  return job;
}

/**
 * Start the job for a scope or for one KPI. Fails with
 * `kpi_auto_link_running` (409) while one runs, and `kpi_auto_link_unavailable` (409) before
 * Core or Mart has tables.
 */
export function useStartAutoLink(workspaceId: string) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (target: AutoLinkTarget) => {
      const { data, error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/kpi-auto-link",
        {
          params: { path: { workspace_id: workspaceId } },
          body:
            "kpiId" in target
              ? { kpi_id: target.kpiId }
              : { scope: target.scope },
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

/** The waiting link suggestions (owners and editors), out of date ones with the reason. */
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

/** Accept one suggestion: it saves the links with its Formula SQL, or the mark. Fails with `version_conflict` (409)
 * or `suggestion_stale` (409). */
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

/** Accept every suggestion that can be, or only one Source System's; out of date ones and
 * ones that need an SQL fix stay. */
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

/** Reject one suggestion (an out of date one too). */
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

/** What the latest Auto-link run skipped, with the reasons; empty once a member dismissed it
 * (members who edit KPIs). `run` is the latest job's id and end, so a new run refetches it. */
export function useAutoLinkSkipped(
  workspaceId: string,
  run: string | null,
  enabled: boolean,
) {
  const client = useApiClient();
  return useQuery({
    queryKey: [...skippedKey(workspaceId), run],
    enabled,
    placeholderData: keepPreviousData, // no flicker when a new run refetches it
    queryFn: async (): Promise<SkippedLink[]> => {
      const { data, error, response } = await client.GET(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/skipped-actions",
        {
          params: { path: { workspace_id: workspaceId }, query: SKIPPED_SCOPE },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data.items;
    },
  });
}

/** Hide the Auto-link Skipped list for every member, until a later run skips something. */
export function useDismissAutoLinkSkipped(workspaceId: string) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  const key = skippedKey(workspaceId);
  return useMutation({
    mutationFn: async () => {
      const { error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/skipped-actions/dismiss",
        {
          params: { path: { workspace_id: workspaceId }, query: SKIPPED_SCOPE },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
    },
    onSuccess: () =>
      queryClient.setQueriesData<SkippedLink[]>({ queryKey: key }, []),
    onSettled: () => queryClient.invalidateQueries({ queryKey: key }),
  });
}
