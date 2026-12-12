// The AI review (spec §6.11): a background job where the AI scores each area of the Data
// Warehouse out of 100 and lists findings. Advice only, separate from the Checks score. A
// finding of the latest review can be dismissed (it leaves the score) and restored.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError } from "./client";
import { jobsKey } from "./jobs";
import { useApiClient } from "./context";
import type { components } from "./schema";

export type AiReviewList = components["schemas"]["AiReviewList"];
export type AiReview = components["schemas"]["AiReview"];
export type AiReviewFinding = components["schemas"]["AiReviewFinding"];
export type AiReviewArea = AiReviewFinding["area"];
export type AiReviewDismissal = components["schemas"]["AiReviewDismissal"];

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

/** The review in the list replaced by its new version, after a dismiss or a restore. */
function replaced(queryClient: ReturnType<typeof useQueryClient>, workspaceId: string) {
  return (review: AiReview) =>
    queryClient.setQueryData<AiReviewList>(reviewsKey(workspaceId), (old) =>
      old
        ? { ...old, items: old.items.map((r) => (r.id === review.id ? review : r)) }
        : old,
    );
}

/** Dismiss a finding of the latest review, with an optional reason (owners and editors): it
 * leaves the score, which the server recalculates. Fails with `not_latest_review` (409). */
export function useDismissAiFinding(workspaceId: string) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: { reviewId: string; findingId: string; reason: string }) => {
      const { data, error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/evaluations/{review_id}/findings/{finding_id}/dismiss",
        {
          params: {
            path: {
              workspace_id: workspaceId,
              review_id: input.reviewId,
              finding_id: input.findingId,
            },
          },
          body: { reason: input.reason.trim() || null },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: replaced(queryClient, workspaceId),
  });
}

/** Count a dismissed finding of the latest review again (owners and editors). */
export function useRestoreAiFinding(workspaceId: string) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: { reviewId: string; findingId: string }) => {
      const { data, error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/evaluations/{review_id}/findings/{finding_id}/restore",
        {
          params: {
            path: {
              workspace_id: workspaceId,
              review_id: input.reviewId,
              finding_id: input.findingId,
            },
          },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: replaced(queryClient, workspaceId),
  });
}
