// Mapping drafts (spec §6.9 "AI generation", story 101): Draft Core mappings, Draft Mart
// mappings and Redraft mappings of a table run as background jobs; their output lands in
// Mappings > Suggested, where owners and editors accept or reject each suggestion.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError } from "./client";
import { useApiClient } from "./context";
import type { ModelLayer } from "./dwGeneration";
import type { components } from "./schema";

export type MappingDraftJob = components["schemas"]["MappingDraftJob"];
export type MappingDraftState = components["schemas"]["MappingDraftState"];
export type MappingSuggestion = components["schemas"]["MappingSuggestionOut"];
export type SuggestedMapping = components["schemas"]["SuggestedMapping"];
export type SuggestedRule = components["schemas"]["SuggestedRule"];

const ACTIVE: ReadonlySet<MappingDraftJob["status"]> = new Set([
  "queued",
  "running",
  "paused",
]);
const REFRESH_MS = 3_000;

/** Whether the run has not ended yet. */
export function isDrafting(job: MappingDraftJob | null | undefined): boolean {
  return job != null && ACTIVE.has(job.status);
}

const jobKey = (workspaceId: string, layer: ModelLayer) =>
  ["workspace", workspaceId, "mapping-draft", layer] as const;
const suggestionsKey = (workspaceId: string, layer: ModelLayer) =>
  ["workspace", workspaceId, "mapping-suggestions", layer] as const;

/** The Layer's newest run and why one may not start (owners and editors); refreshed while it
 * runs. */
export function useMappingDraft(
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
      isDrafting(query.state.data?.job) ? REFRESH_MS : false,
    queryFn: async (): Promise<MappingDraftState> => {
      const { data, error, response } = await client.GET(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/mapping-drafts/{layer}",
        { params: { path: { workspace_id: workspaceId, layer } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
  });
}

/** Start a run of the Layer (`tableIds`: only those tables; none: the whole Layer); fails with `mapping_draft_running`
 * (409) while the Layer runs, or `mapping_draft_unavailable` (409). */
export function useStartMappingDraft(workspaceId: string, layer: ModelLayer) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  const key = jobKey(workspaceId, layer);
  return useMutation({
    mutationFn: async (tableIds?: readonly string[]) => {
      const { data, error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/mapping-drafts/{layer}",
        {
          params: { path: { workspace_id: workspaceId, layer } },
          body: tableIds?.length ? { tables: [...tableIds] } : {},
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: (job) =>
      queryClient.setQueryData<MappingDraftState>(key, (old) => ({
        blocked: null,
        ...old,
        job,
      })),
    onSettled: () => queryClient.invalidateQueries({ queryKey: key }),
  });
}

/** The Layer's waiting suggestions, in the order they were suggested (owners and editors). */
export function useMappingSuggestions(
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
        "/api/v1/workspaces/{workspace_id}/data-warehouse/mapping-suggestions",
        { params: { path: { workspace_id: workspaceId }, query: { layer } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data.items;
    },
  });
}

/** Anything accepted changes the mappings too: refetch the suggestions, mappings and coverage. */
function useRefresh(workspaceId: string) {
  const queryClient = useQueryClient();
  return () =>
    Promise.all(
      [
        "mapping-suggestions",
        "mapping-draft",
        "dw-mapping",
        "dw-coverage",
        "dw-validation",
      ].map((part) =>
        queryClient.invalidateQueries({
          queryKey: ["workspace", workspaceId, part],
        }),
      ),
    );
}

/** Accept one suggestion; fails with `suggestion_blocked` (409) while a branch it needs waits,
 * or `suggestion_stale` (409) when what it changes changed since. */
export function useAcceptMappingSuggestion(workspaceId: string) {
  const client = useApiClient();
  const refresh = useRefresh(workspaceId);
  return useMutation({
    mutationFn: async (suggestionId: string) => {
      const { error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/mapping-suggestions/{suggestion_id}/accept",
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
export function useRejectMappingSuggestion(workspaceId: string) {
  const client = useApiClient();
  const refresh = useRefresh(workspaceId);
  return useMutation({
    mutationFn: async (suggestionId: string) => {
      const { data, error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/mapping-suggestions/{suggestion_id}/reject",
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
