import {
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query";

import { ApiError } from "./client";
import { useApiClient } from "./context";
import type { components } from "./schema";

export type Me = components["schemas"]["Me"];
export type SignInRequest = components["schemas"]["SignInRequest"];

export type UpdateInfo = components["schemas"]["UpdateInfo"];
const updatesQueryKey = ["updates"] as const;

async function fetchUpdates(
  client: ReturnType<typeof useApiClient>,
  refresh: boolean,
): Promise<UpdateInfo> {
  const { data, error, response } = await client.GET(
    "/api/v1/version/updates",
    {
      params: { query: { refresh } },
    },
  );
  if (error) {
    throw new ApiError(response.status, error.error);
  }
  return data;
}

/** Whether a newer DAWAM is out: asked once when the app shell loads, not on focus or retry. */
export function useUpdates(enabled: boolean) {
  const client = useApiClient();
  return useQuery({
    queryKey: updatesQueryKey,
    queryFn: () => fetchUpdates(client, false),
    enabled,
    staleTime: Infinity,
    retry: false,
    refetchOnWindowFocus: false,
  });
}

/** The user menu's refresh button: asks again with `refresh=true` and replaces the answer. */
export function useCheckUpdates() {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: () => fetchUpdates(client, true),
    onSuccess: (data) => queryClient.setQueryData(updatesQueryKey, data),
  });
}

export function useApiVersion() {
  const client = useApiClient();
  return useQuery({
    queryKey: ["version"],
    queryFn: async () => {
      const { data, error, response } = await client.GET("/api/v1/version");
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
  });
}

export const meQueryKey = ["me"] as const;

// Queries that hold nothing about the signed-in user and survive signing out.
const PUBLIC_QUERIES = new Set(["me", "version"]);

/** The signed-in user, or `null` when nobody is signed in (the API answers 401). */
export function useMe() {
  const client = useApiClient();
  return useQuery({
    queryKey: meQueryKey,
    queryFn: async (): Promise<Me | null> => {
      const { data, error, response } = await client.GET("/api/v1/me");
      if (response.status === 401) {
        return null;
      }
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
  });
}

export function useSignIn() {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (credentials: SignInRequest) => {
      const { data, error, response } = await client.POST(
        "/api/v1/auth/login",
        {
          body: credentials,
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: (me) => {
      queryClient.setQueryData(meQueryKey, me);
    },
  });
}

export function useSignOut() {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      const { error, response } = await client.POST("/api/v1/auth/logout");
      if (error) {
        throw new ApiError(response.status, error.error);
      }
    },
    onSuccess: () => forgetSignedInUser(queryClient),
  });
}

/** Drop everything the previous user loaded, then show the signed-out state. */
export function forgetSignedInUser(queryClient: QueryClient): void {
  queryClient.removeQueries({
    predicate: (query) => !PUBLIC_QUERIES.has(String(query.queryKey[0])),
  });
  queryClient.setQueryData(meQueryKey, null);
}
