// DW generation (spec §6.9 "AI generation"): Generate Core layer, Generate Mart layer and
// Regenerate this table run as background jobs; their output lands in Model > Suggested, where
// owners and editors accept or reject each suggestion. No Change Set.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError } from "./client";
import { useApiClient } from "./context";
import type { components } from "./schema";

export type ModelLayer = "core" | "mart";
export type DwGenerationJob = components["schemas"]["DwGenerationJob"];
export type DwGenerationState = components["schemas"]["DwGenerationState"];
export type DwSuggestion = components["schemas"]["DwSuggestionOut"];
export type SuggestedColumn = components["schemas"]["SuggestedColumn"];

const ACTIVE: ReadonlySet<DwGenerationJob["status"]> = new Set(["queued", "running", "paused"]);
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
export function useDwGeneration(workspaceId: string, layer: ModelLayer, enabled: boolean) {
  const client = useApiClient();
  return useQuery({
    queryKey: jobKey(workspaceId, layer),
    enabled,
    retry: false,
    refetchInterval: (query) => (isGenerating(query.state.data?.job) ? REFRESH_MS : false),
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

/** Start a run of the Layer (`tableId`: of that one table); fails with `dw_generation_running`
 * (409) while the Layer runs, or `dw_generation_unavailable` (409). */
export function useStartDwGeneration(workspaceId: string, layer: ModelLayer) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  const key = jobKey(workspaceId, layer);
  return useMutation({
    mutationFn: async (tableId?: string) => {
      const { data, error, response } = tableId
        ? await client.POST(
            "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/regenerate",
            { params: { path: { workspace_id: workspaceId, dw_table_id: tableId } } },
          )
        : await client.POST(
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
export function useDwSuggestions(workspaceId: string, layer: ModelLayer, enabled: boolean) {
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

/** Anything accepted changes the model too: refetch the suggestions and the model. */
function useRefresh(workspaceId: string) {
  const queryClient = useQueryClient();
  return () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: ["workspace", workspaceId, "dw-suggestions"] }),
      queryClient.invalidateQueries({ queryKey: ["workspace", workspaceId, "dw-model"] }),
      queryClient.invalidateQueries({ queryKey: ["workspace", workspaceId, "dw-generation"] }),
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
        { params: { path: { workspace_id: workspaceId, suggestion_id: suggestionId } } },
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
        { params: { path: { workspace_id: workspaceId, suggestion_id: suggestionId } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data.removed;
    },
    onSettled: refresh,
  });
}
