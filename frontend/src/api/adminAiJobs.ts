// Admin: the background AI jobs and document searches (the "Jobs & search" tab).
import { keepPreviousData, useInfiniteQuery, useQuery } from "@tanstack/react-query";

import { ApiError } from "./client";
import { useApiClient } from "./context";
import type { components } from "./schema";

export type AiJob = components["schemas"]["AiJobOut"];
export type AiJobDetail = components["schemas"]["AiJobDetailOut"];
export type AiJobTotals = components["schemas"]["AiJobTotalsOut"];
type AiJobPage = components["schemas"]["AiJobListOut"];

export interface AiJobFilters {
  workspace_id?: string;
  feature?: string;
  status?: string;
  started_from?: string;
  started_to?: string;
}

const key = ["admin", "ai-jobs"] as const;
export const aiJobsKey = (filters: AiJobFilters) => [...key, filters] as const;

/** Model calls made outside the assistant, newest first. */
export function useAiJobs(filters: AiJobFilters) {
  const client = useApiClient();
  return useInfiniteQuery({
    queryKey: aiJobsKey(filters),
    placeholderData: keepPreviousData,
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (last: AiJobPage) => last.next_cursor ?? undefined,
    retry: false,
    queryFn: async ({ pageParam, signal }): Promise<AiJobPage> => {
      const { data, error, response } = await client.GET("/api/v1/admin/ai/jobs", {
        params: { query: { ...filters, cursor: pageParam } },
        signal,
      });
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
  });
}

/** One job (or one Workspace's searches of a day) with its calls per model and failed calls. */
export function useAiJob(jobKey: string | null) {
  const client = useApiClient();
  return useQuery({
    queryKey: [...key, jobKey],
    enabled: jobKey !== null,
    queryFn: async (): Promise<AiJobDetail> => {
      const { data, error, response } = await client.GET("/api/v1/admin/ai/jobs/{key}", {
        params: { path: { key: jobKey! } },
      });
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
  });
}
