// Admin: the ordered fallback models of the agent and light roles.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError } from "./client";
import { useApiClient } from "./context";
import type { components } from "./schema";

export type LlmFallbackRole = components["schemas"]["LlmRoleFallbacks"]["role"];
export type LlmFallbackList = components["schemas"]["LlmFallbackList"];

const fallbacksKey = ["admin", "llm", "fallbacks"] as const;

export function useLlmFallbacks() {
  const client = useApiClient();
  return useQuery({
    queryKey: fallbacksKey,
    queryFn: async ({ signal }) => {
      const { data, error, response } = await client.GET(
        "/api/v1/admin/llm/fallbacks",
        { signal },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
  });
}

/** Replaces a role's whole ordered list. */
export function useSetLlmFallbacks() {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: {
      role: LlmFallbackRole;
      modelIds: string[];
    }) => {
      const { data, error, response } = await client.PUT(
        "/api/v1/admin/llm/fallbacks/{role}",
        {
          params: { path: { role: input.role } },
          body: { model_ids: input.modelIds },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: async (data, { role }) => {
      if (!data) return;
      const updated = data.roles.find((entry) => entry.role === role);
      if (!updated) return;
      // Discard a refresh that may still have the orders from before this save.
      await queryClient.cancelQueries({ queryKey: fallbacksKey, exact: true });
      // A PUT returns both roles. Apply only the one this request saved.
      queryClient.setQueryData<LlmFallbackList>(fallbacksKey, (previous) => ({
        roles: previous
          ? [...previous.roles.filter((entry) => entry.role !== role), updated]
          : data.roles,
      }));
    },
  });
}
