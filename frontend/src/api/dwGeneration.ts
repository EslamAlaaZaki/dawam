// DW generation (spec §6.9 "AI generation"): Generate Core layer and Generate Mart layer run as background jobs; their output lands in Model > Suggested, where
// owners and editors accept or reject each suggestion.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError } from "./client";
import { useApiClient } from "./context";
import type { components } from "./schema";

export type ModelLayer = "core" | "mart";
export type DwGenerationJob = components["schemas"]["DwGenerationJob"];
export type DwGenerationState = components["schemas"]["DwGenerationState"];
export type DwSuggestion = components["schemas"]["DwSuggestionOut"];
export type SuggestedColumn = components["schemas"]["SuggestedColumn"];

const ACTIVE: ReadonlySet<DwGenerationJob["status"]> = new Set([
  "queued",
  "running",
  "paused",
]);
const REFRESH_MS = 3_000;

/** Whether the run has not ended yet. */
export function isGenerating(job: DwGenerationJob | null | undefined): boolean {
  return job != null && ACTIVE.has(job.status);
}

const jobKey = (workspaceId: string, layer: ModelLayer) =>
  ["workspace", workspaceId, "dw-generation", layer] as const;
const suggestionsKey = (workspaceId: string, layer: ModelLayer) =>
  ["workspace", workspaceId, "dw-suggestions", layer] as const;

/** The Layer's newest run and why one may not start (owners and editors); refreshed while it
 * runs. */
export function useDwGeneration(
  workspaceId: string,
  layer: ModelLayer,
  enabled: boolean,
) {
  const client = useApiClient();
  return useQuery({
    queryKey: jobKey(workspaceId, layer),
    enabled,
    retry: false,
    refetchInterval: (query) =>
      isGenerating(query.state.data?.job) ? REFRESH_MS : false,
    queryFn: async (): Promise<DwGenerationState> => {
      const { data, error, response } = await client.GET(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/generation/{layer}",
        { params: { path: { workspace_id: workspaceId, layer } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
  });
}

/** Start a run of the Layer; fails with `dw_generation_running`
 * (409) while the Layer runs, or `dw_generation_unavailable` (409). */
export function useStartDwGeneration(workspaceId: string, layer: ModelLayer) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  const key = jobKey(workspaceId, layer);
  return useMutation({
    mutationFn: async () => {
      const { data, error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/generation/{layer}",
        { params: { path: { workspace_id: workspaceId, layer } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: (job) =>
      queryClient.setQueryData<DwGenerationState>(key, (old) => ({
        blocked: null,
        ...old,
        job,
      })),
    onSettled: () => queryClient.invalidateQueries({ queryKey: key }),
  });
}

/** The Layer's pending suggestions, in the order they were suggested (owners and editors). */
export function useDwSuggestions(
  workspaceId: string,
  layer: ModelLayer,
  enabled: boolean,
) {
  const client = useApiClient();
  return useQuery({
    queryKey: suggestionsKey(workspaceId, layer),
    enabled,
    queryFn: async () => {
      const { data, error, response } = await client.GET(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/suggestions",
        { params: { path: { workspace_id: workspaceId }, query: { layer } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data.items;
    },
  });
}

export type SkippedAction = components["schemas"]["SkippedActionOut"];
/** The run whose skips are listed: a DW generation or a mapping job of the Layer. */
export type SkipSource = "dw_generation" | "mapping";

const skippedKey = (
  workspaceId: string,
  layer: ModelLayer,
  source: SkipSource,
) => ["workspace", workspaceId, "skipped-actions", source, layer] as const;

/** What the Layer's latest run skipped; empty once a member dismissed it (owners and
 * editors). `run` is the latest run's id or end, so a new run refetches it. */
export function useSkippedActions(
  workspaceId: string,
  layer: ModelLayer,
  run: string | null,
  enabled = true,
  source: SkipSource = "dw_generation",
) {
  const client = useApiClient();
  return useQuery({
    queryKey: [...skippedKey(workspaceId, layer, source), run],
    enabled,
    queryFn: async (): Promise<SkippedAction[]> => {
      const { data, error, response } = await client.GET(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/skipped-actions",
        {
          params: {
            path: { workspace_id: workspaceId },
            query: { source, layer },
          },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data.items;
    },
  });
}

/** Hide the Layer's Skipped list for every member, until a later run skips something. */
export function useDismissSkippedActions(
  workspaceId: string,
  layer: ModelLayer,
  source: SkipSource = "dw_generation",
) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  const key = skippedKey(workspaceId, layer, source);
  return useMutation({
    mutationFn: async () => {
      const { error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/skipped-actions/dismiss",
        {
          params: {
            path: { workspace_id: workspaceId },
            query: { source, layer },
          },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
    },
    onSuccess: () =>
      queryClient.setQueriesData<SkippedAction[]>({ queryKey: key }, []),
    onSettled: () => queryClient.invalidateQueries({ queryKey: key }),
  });
}

/** Anything accepted changes the model too: refetch the suggestions and the model. */
function useRefresh(workspaceId: string) {
  const queryClient = useQueryClient();
  return () =>
    Promise.all([
      queryClient.invalidateQueries({
        queryKey: ["workspace", workspaceId, "dw-suggestions"],
      }),
      queryClient.invalidateQueries({
        queryKey: ["workspace", workspaceId, "dw-model"],
      }),
      queryClient.invalidateQueries({
        queryKey: ["workspace", workspaceId, "dw-generation"],
      }),
    ]);
}

/** Accept one suggestion; fails with `suggestion_blocked` (409) while one it needs waits. */
export function useAcceptDwSuggestion(workspaceId: string) {
  const client = useApiClient();
  const refresh = useRefresh(workspaceId);
  return useMutation({
    mutationFn: async (suggestionId: string) => {
      const { error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/suggestions/{suggestion_id}/accept",
        {
          params: {
            path: { workspace_id: workspaceId, suggestion_id: suggestionId },
          },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
    },
    onSettled: refresh,
  });
}

/** Reject one suggestion and every one that needs it; the ids removed. */
export function useRejectDwSuggestion(workspaceId: string) {
  const client = useApiClient();
  const refresh = useRefresh(workspaceId);
  return useMutation({
    mutationFn: async (suggestionId: string) => {
      const { data, error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/suggestions/{suggestion_id}/reject",
        {
          params: {
            path: { workspace_id: workspaceId, suggestion_id: suggestionId },
          },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data.removed;
    },
    onSettled: refresh,
  });
}
