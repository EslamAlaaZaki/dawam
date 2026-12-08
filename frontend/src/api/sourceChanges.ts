// Staging > Mappings > Source changes (spec §6.7, stories 52a, 86, 86a; #724).
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError } from "./client";
import { useApiClient } from "./context";
import type { components } from "./schema";

export type SourceChange = components["schemas"]["SourceChange"];
export type SourceChangeKind = SourceChange["kind"];

const PATH =
  "/api/v1/workspaces/{workspace_id}/data-warehouse/staging/source-changes";

function root(workspaceId: string) {
  return ["workspace", workspaceId, "dw-source-changes"] as const;
}

/** What each Source System's latest Snapshot changed for Staging, waiting for a decision. */
export function useSourceChanges(workspaceId: string) {
  const client = useApiClient();
  return useQuery({
    queryKey: root(workspaceId),
    queryFn: async () => {
      const { data, error, response } = await client.GET(PATH, {
        params: { path: { workspace_id: workspaceId } },
      });
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data.items;
    },
  });
}

/**
 * What accepting `ids` does at once in Staging, Core, Mart and the KPIs, as the Data
 * Warehouse stands now (Accept works it out again, so it is never stale when applied).
 * Fetched only while `enabled`: a row is open, or the removal confirm is.
 */
export function useSourceChangesImpact(
  workspaceId: string,
  ids: string[],
  enabled: boolean,
) {
  const client = useApiClient();
  const sorted = [...ids].sort();
  return useQuery({
    queryKey: [...root(workspaceId), "impact", ...sorted] as const,
    enabled: enabled && sorted.length > 0,
    staleTime: 0,
    queryFn: async () => {
      // A POST so that a large selection fits (no query-string limit).
      const { data, error, response } = await client.POST(`${PATH}/impact`, {
        params: { path: { workspace_id: workspaceId } },
        body: { change_ids: sorted },
      });
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data.items;
    },
  });
}

/** Accept or reject rows (owners and editors). Accept changes every Layer and the KPIs. */
export function useDecideSourceChanges(
  workspaceId: string,
  decision: "accept" | "reject",
) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (changeIds: string[]) => {
      const { data, error, response } = await client.POST(
        `${PATH}/${decision}`,
        {
          params: { path: { workspace_id: workspaceId } },
          body: { change_ids: changeIds },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data.decided;
    },
    // Accept reaches the model, the mappings, the KPIs and the score: refresh the Workspace.
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: ["workspace", workspaceId] }),
  });
}

/**
 * Mark a Removed column row as renamed to a New column of the same table: the rename is
 * confirmed on the Source schema too, and the two rows become one Renamed row.
 */
export function useMarkSourceChangeRename(workspaceId: string) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({
      changeId,
      newChangeId,
    }: {
      changeId: string;
      newChangeId: string;
    }) => {
      const { error, response } = await client.POST(
        `${PATH}/{change_id}/rename`,
        {
          params: { path: { workspace_id: workspaceId, change_id: changeId } },
          body: { new_change_id: newChangeId },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
    },
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: ["workspace", workspaceId] }),
  });
}
