// The AI review (spec §6.11): a background job where the AI scores each area of the Data
// Warehouse out of 100 and lists findings. Advice only, separate from the Checks score.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError } from "./client";
import { jobsKey } from "./jobs";
import { useApiClient } from "./context";
import type { components } from "./schema";

export type AiReviewList = components["schemas"]["AiReviewList"];
export type AiReview = components["schemas"]["AiReview"];
export type AiReviewFinding = components["schemas"]["AiReviewFinding"];
export type AiReviewArea = AiReviewFinding["area"];

const REFRESH_MS = 3_000;

const reviewsKey = (workspaceId: string) =>
  ["workspace", workspaceId, "ai-reviews"] as const;

/** The reviews, newest first, with the job running now and the last failure; read again
 * every few seconds while a review runs, so the new one shows when it finishes. */
export function useAiReviews(workspaceId: string) {
  const client = useApiClient();
  return useQuery({
    queryKey: reviewsKey(workspaceId),
    retry: false,
    refetchInterval: (query) =>
      query.state.data?.running_job_id ? REFRESH_MS : false,
    queryFn: async (): Promise<AiReviewList> => {
      const { data, error, response } = await client.GET(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/evaluations",
        {
          params: { path: { workspace_id: workspaceId }, query: { limit: 50 } },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
  });
}

/** Run AI review (owners and editors); fails with `ai_review_running`, `no_agent_model` or
 * `workspace_archived` (409). */
export function useStartAiReview(workspaceId: string) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      const { data, error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/evaluations",
        { params: { path: { workspace_id: workspaceId } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: (job) =>
      queryClient.setQueryData<AiReviewList>(reviewsKey(workspaceId), (old) =>
        old ? { ...old, running_job_id: job.job_id } : old,
      ),
    onSettled: () =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: reviewsKey(workspaceId) }),
        queryClient.invalidateQueries({ queryKey: jobsKey(workspaceId) }),
      ]),
  });
}
