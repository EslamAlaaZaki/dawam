// Admin: web search and web fetch for the assistant (ADR 0008).
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError } from "./client";
import { useApiClient } from "./context";
import type { components } from "./schema";

export type WebSettings = components["schemas"]["WebSettingsOut"];
export type WebSettingsInput = components["schemas"]["WebSettingsIn"];
export type WebReader = components["schemas"]["WebReaderOut"];
export type WebProvider = components["schemas"]["WebProviderOut"] | WebReader;
export type ReaderConfig = components["schemas"]["ReaderConfig"];
export type WebProviderInput = components["schemas"]["WebProviderIn"] | components["schemas"]["WebReaderIn"];
export type WebDraft = components["schemas"]["WebDraftIn"] | components["schemas"]["WebReaderDraftIn"];
export type SearchConfig = components["schemas"]["SearchConfig"];
export type DraftResult = components["schemas"]["DraftResult"];

const webKey = ["admin", "web"] as const;

export function useWebSettings() {
  const client = useApiClient();
  return useQuery({
    queryKey: webKey,
    queryFn: async ({ signal }) => {
      const { data, error, response } = await client.GET("/api/v1/admin/web", { signal });
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
  });
}

export function useSaveWebSettings() {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    scope: {id: "admin-web-settings"},
    mutationFn: async (body: WebSettingsInput) => {
      const { data, error, response } = await client.PUT("/api/v1/admin/web", {
        body,
      });
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: async (settings) => {
      await queryClient.cancelQueries({ queryKey: webKey, exact: true });
      queryClient.setQueryData(webKey, settings);
    },
  });
}

export function useSaveWebProvider(reading: boolean) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async ({
      kind,
      body,
    }: {
      kind: string;
      body: WebProviderInput;
    }) => {
      const { data, error, response } = kind === "custom"
        ? await client.POST(reading ? "/api/v1/admin/web/readers" : "/api/v1/admin/web/providers", { body })
        : await client.PUT(
        reading ? "/api/v1/admin/web/readers/{kind}" : "/api/v1/admin/web/providers/{kind}",
        { params: { path: { kind } }, body },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: async (settings) => {
      await queryClient.cancelQueries({ queryKey: webKey, exact: true });
      queryClient.setQueryData(webKey, settings);
    },
  });
}

export function useTestWebDraft(reading: boolean) {
  const client = useApiClient();
  return useMutation({
    mutationFn: async (body: WebDraft) => {
      const { data, error, response } = await client.POST(reading ? "/api/v1/admin/web/readers/test" : "/api/v1/admin/web/providers/test", { body });
      if (error) throw new ApiError(response.status, error.error);
      return data;
    },
  });
}

export function useDeleteWebProvider(reading: boolean) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (kind: string) => {
      const { error, response } = await client.DELETE(
        reading ? "/api/v1/admin/web/readers/{kind}" : "/api/v1/admin/web/providers/{kind}",
        { params: { path: { kind } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: webKey }),
  });
}

export function useTestWebProvider(reading: boolean) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (kind: string) => {
      const { data, error, response } = await client.POST(
        reading ? "/api/v1/admin/web/readers/{kind}/test" : "/api/v1/admin/web/providers/{kind}/test",
        { params: { path: { kind } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: () => queryClient.invalidateQueries({ queryKey: webKey }),
  });
}
