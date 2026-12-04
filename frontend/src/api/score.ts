// The Data Warehouse score's failed checks, gates and Layer approvals (spec §6.11, story 123).
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError } from "./client";
import { useApiClient } from "./context";
import type { components } from "./schema";

export type FailedCheck = components["schemas"]["FailedCheck"];

export type Score = components["schemas"]["Score"];

function useScoreQuery<T>(workspaceId: string, select: (score: Score) => T) {
  const client = useApiClient();
  return useQuery({
    queryKey: ["workspace", workspaceId, "score"],
    queryFn: async () => {
      const { data, error, response } = await client.GET(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/score",
        { params: { path: { workspace_id: workspaceId } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    select,
  });
}

const failedChecksOf = (score: Score) => score.failed_checks;
const wholeScore = (score: Score) => score;

export function useFailedChecks(workspaceId: string) {
  return useScoreQuery(workspaceId, failedChecksOf);
}

/** The latest Data Warehouse score: overall, per Layer (staging is scored apart), per table. */
export function useScore(workspaceId: string) {
  return useScoreQuery(workspaceId, wholeScore);
}

export type ScoreHistory = components["schemas"]["ScoreHistory"];
export type ScoreRun = components["schemas"]["ScoreRun"];

/** The score trend: one summary per run, oldest first (each carries the score per Layer). */
export function useScoreHistory(workspaceId: string) {
  const client = useApiClient();
  return useQuery({
    queryKey: ["workspace", workspaceId, "score-history"] as const,
    queryFn: async () => {
      const { data, error, response } = await client.GET(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/score/history",
        { params: { path: { workspace_id: workspaceId } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data.items;
    },
  });
}

/** Score the Data Warehouse now (owners and editors): the retry after a failed run. */
export function useRecalculateScore(workspaceId: string) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      const { data, error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/score/recalculate",
        { params: { path: { workspace_id: workspaceId } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: (score) =>
      queryClient.setQueryData(["workspace", workspaceId, "score"], score),
    // A retry that fails again changes the failure time: reload either way.
    onSettled: () =>
      Promise.all([
        queryClient.invalidateQueries({
          queryKey: ["workspace", workspaceId, "score"],
        }),
        queryClient.invalidateQueries({
          queryKey: ["workspace", workspaceId, "score-history"],
        }),
      ]),
  });
}

export type ScoreGate = components["schemas"]["ScoreGate"];

/** The approval gate of Core and Mart: the minimum score and whether one is set. */
export function useScoreGates(workspaceId: string) {
  const client = useApiClient();
  return useQuery({
    queryKey: ["workspace", workspaceId, "score-gates"] as const,
    queryFn: async () => {
      const { data, error, response } = await client.GET(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/score/gates",
        { params: { path: { workspace_id: workspaceId } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data.items;
    },
  });
}

export type LayerApproval = components["schemas"]["LayerApproval"];

/** The approval state of Core and Mart (Staging has none). */
export function useLayerApprovals(workspaceId: string) {
  const client = useApiClient();
  return useQuery({
    queryKey: ["workspace", workspaceId, "layer-approvals"] as const,
    queryFn: async () => {
      const { data, error, response } = await client.GET(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/approvals",
        { params: { path: { workspace_id: workspaceId } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data.items;
    },
  });
}
