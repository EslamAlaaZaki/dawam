// The DDL page (spec §6.10): one rerunnable file per table in the target platform's dialect, and
// `run-all.sql`. Any member reads and downloads them; only owners reset them.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError } from "./client";
import { useApiClient } from "./context";
import { jobsKey } from "./jobs";
import type { components } from "./schema";

export type DdlFileList = components["schemas"]["DdlFileList"];
export type DdlFile = components["schemas"]["DdlFileOut"];

const base = (workspaceId: string) =>
  `/api/v1/workspaces/${workspaceId}/data-warehouse/ddl`;

const listKey = (workspaceId: string) =>
  ["workspace", workspaceId, "ddl-files"] as const;

/** Where a member downloads one file (an attachment). */
export function ddlFileUrl(workspaceId: string, path: string): string {
  return `${base(workspaceId)}/files/${path}`;
}

/** Where a member downloads every file as a zip. */
export function ddlZipUrl(workspaceId: string): string {
  return `${base(workspaceId)}/zip`;
}

/** The files in run order: `run-all.sql` first, then each table's file. */
export function useDdlFiles(workspaceId: string, enabled = true) {
  const client = useApiClient();
  return useQuery({
    queryKey: listKey(workspaceId),
    enabled,
    queryFn: async (): Promise<DdlFileList> => {
      const { data, error, response } = await client.GET(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/ddl/files",
        { params: { path: { workspace_id: workspaceId } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
  });
}

/** One file's SQL text. */
export function useDdlFileText(workspaceId: string, path: string | null) {
  const client = useApiClient();
  return useQuery({
    queryKey: [...listKey(workspaceId), "text", path],
    enabled: path !== null,
    queryFn: async (): Promise<string> => {
      // The URL is given whole, so the slash of `staging/stg_x.sql` stays literal, as in the
      // download link (a path parameter would be sent as `%2F`).
      const { data, response } = await client.GET(
        ddlFileUrl(
          workspaceId,
          path ?? "",
        ) as "/api/v1/workspaces/{workspace_id}/data-warehouse/ddl/files/{path}",
        {
          params: { path: { workspace_id: workspaceId, path: path ?? "" } },
          parseAs: "text",
        },
      );
      if (!response.ok) {
        throw new ApiError(response.status, {
          code: "ddl_file_unavailable",
          message: "The file could not be loaded.",
          details: {},
        });
      }
      return data as unknown as string;
    },
  });
}

/** Rebuild every file from the current design as a job (owners only); 409 `ddl_reset_running`
 * while one runs. */
export function useResetDdlFiles(workspaceId: string) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      const { data, error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/ddl/reset",
        { params: { path: { workspace_id: workspaceId } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    // Files and their text refresh when the reset is started and when the call settles.
    onSettled: () =>
      Promise.all([
        queryClient.invalidateQueries({ queryKey: jobsKey(workspaceId) }),
        queryClient.invalidateQueries({ queryKey: listKey(workspaceId) }),
      ]),
  });
}
