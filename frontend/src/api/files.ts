// File areas of Source Systems and the Data Warehouse: files, documents, in-browser
// editing and zips (spec stories 64, 67, 163-165).
import {
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
} from "@tanstack/react-query";

import { ApiError } from "./client";
import { useApiClient } from "./context";
import type { components } from "./schema";

export type WorkspaceFile = components["schemas"]["WorkspaceFile"];
/** A file with the file area it is in (the Data Warehouse's Documents list every area's). */
export type SourcedFile = components["schemas"]["SourcedFile"];
export type SuggestedFile = components["schemas"]["SuggestedFile"];

/** The file area a file is in, as the hooks take it. */
export function areaOf(file: WorkspaceFile): FileArea {
  return file.owner_kind === "data_warehouse"
    ? "data-warehouse"
    : { systemId: file.owner_id };
}

/** A file area: a Source System's (by id) or the Data Warehouse's. */
export type FileArea = { systemId: string } | "data-warehouse";

const filesKey = (workspaceId: string, area: FileArea) =>
  area === "data-warehouse"
    ? (["workspace", workspaceId, "data-warehouse", "files"] as const)
    : (["workspace", workspaceId, "systems", area.systemId, "files"] as const);

const allFilesKey = (workspaceId: string) =>
  ["workspace", workspaceId, "all-files"] as const;

const suggestedKey = (workspaceId: string, systemId: string | null) =>
  ["workspace", workspaceId, "suggested-files", systemId ?? "all"] as const;

/** A file changed: its area's list, the Workspace-wide list and the indexing status are stale. */
function invalidateFiles(
  queryClient: QueryClient,
  workspaceId: string,
  area: FileArea,
) {
  return Promise.all([
    queryClient.invalidateQueries({ queryKey: filesKey(workspaceId, area) }),
    queryClient.invalidateQueries({ queryKey: allFilesKey(workspaceId) }),
  ]);
}

function areaPath(workspaceId: string, area: FileArea): string {
  const base = `/api/v1/workspaces/${workspaceId}`;
  return area === "data-warehouse"
    ? `${base}/data-warehouse`
    : `${base}/systems/${area.systemId}`;
}

/** Where a member downloads the whole file area as a zip. */
export function areaZipUrl(workspaceId: string, area: FileArea): string {
  return `${areaPath(workspaceId, area)}/files/download`;
}

/** Types the browser edits as text (the rest are downloaded and replaced). */
const TEXT_MIMES = new Set([
  "text/markdown",
  "text/plain",
  "application/sql",
  "application/yaml",
  "text/csv",
  "application/json",
]);

export function isEditable(file: WorkspaceFile): boolean {
  return TEXT_MIMES.has(file.mime);
}

/** A Markdown file downloads as a PDF by default (and as Markdown from the `⋯` menu). */
export function isMarkdown(file: { mime: string }): boolean {
  return file.mime === "text/markdown";
}

/** Where a member downloads a file: the API serves it as an attachment, or a Markdown
 * file rendered as a PDF with `format: "pdf"`. */
export function fileDownloadUrl(
  workspaceId: string,
  fileId: string,
  format?: "pdf",
): string {
  const url = `/api/v1/workspaces/${workspaceId}/files/${fileId}/download`;
  return format ? `${url}?format=${format}` : url;
}

/** The name a Markdown file's PDF downloads as: `.pdf` in place of `.md`. */
export function pdfName(name: string): string {
  return `${name.replace(/\.[^./]+$/, "")}.pdf`;
}

/** Whether a file's indexing job is still to finish (it ends as `indexed` or `failed`). */
export function isIndexing(file: WorkspaceFile): boolean {
  return file.index_status !== "indexed" && file.index_status !== "failed";
}

/** How often the file list is fetched again while a file is still being indexed. */
const INDEXING_POLL_MS = 2000;

/** Every file of the file area, ordered by name (all pages). Refreshes while any file is
 * still being indexed. */
export function useAreaFiles(
  workspaceId: string,
  area: FileArea,
  enabled = true,
) {
  const client = useApiClient();
  return useQuery({
    queryKey: filesKey(workspaceId, area),
    enabled,
    refetchInterval: (query) =>
      query.state.status !== "error" && query.state.data?.some(isIndexing)
        ? INDEXING_POLL_MS
        : false,
    queryFn: async () => {
      const files: WorkspaceFile[] = [];
      let cursor: string | undefined;
      do {
        const query = { limit: 100, ...(cursor ? { cursor } : {}) };
        const { data, error, response } =
          area === "data-warehouse"
            ? await client.GET(
                "/api/v1/workspaces/{workspace_id}/data-warehouse/files",
                {
                  params: { path: { workspace_id: workspaceId }, query },
                },
              )
            : await client.GET(
                "/api/v1/workspaces/{workspace_id}/systems/{system_id}/files",
                {
                  params: {
                    path: {
                      workspace_id: workspaceId,
                      system_id: area.systemId,
                    },
                    query,
                  },
                },
              );
        if (error) {
          throw new ApiError(response.status, error.error);
        }
        files.push(...data.items);
        cursor = data.next_cursor ?? undefined;
      } while (cursor);
      return files;
    },
  });
}

/** Every file of the Workspace, each with its file area, ordered by name (all pages). */
export function useWorkspaceFiles(workspaceId: string, enabled = true) {
  const client = useApiClient();
  return useQuery({
    queryKey: allFilesKey(workspaceId),
    enabled,
    refetchInterval: (query) =>
      query.state.status !== "error" && query.state.data?.some(isIndexing)
        ? INDEXING_POLL_MS
        : false,
    queryFn: async () => {
      const files: SourcedFile[] = [];
      let cursor: string | undefined;
      do {
        const { data, error, response } = await client.GET(
          "/api/v1/workspaces/{workspace_id}/files",
          {
            params: {
              path: { workspace_id: workspaceId },
              query: { limit: 100, ...(cursor ? { cursor } : {}) },
            },
          },
        );
        if (error) {
          throw new ApiError(response.status, error.error);
        }
        files.push(...data.items);
        cursor = data.next_cursor ?? undefined;
      } while (cursor);
      return files;
    },
  });
}

/**
 * The files the Assistant wrote that wait to be accepted, newest first: a Source System's
 * own (`systemId`), or every area's (`null`, the Data Warehouse's Documents).
 */
export function useSuggestedFiles(
  workspaceId: string,
  systemId: string | null,
) {
  const client = useApiClient();
  return useQuery({
    queryKey: suggestedKey(workspaceId, systemId),
    queryFn: async () => {
      const { data, error, response } =
        systemId === null
          ? await client.GET(
              "/api/v1/workspaces/{workspace_id}/files/suggestions",
              {
                params: { path: { workspace_id: workspaceId } },
              },
            )
          : await client.GET(
              "/api/v1/workspaces/{workspace_id}/systems/{system_id}/files/suggestions",
              {
                params: {
                  path: { workspace_id: workspaceId, system_id: systemId },
                },
              },
            );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data.items;
    },
  });
}

/** Where a member downloads a suggested file to check it. */
export function suggestedFileDownloadUrl(
  workspaceId: string,
  suggestionId: string,
  format?: "pdf",
): string {
  const url = `/api/v1/workspaces/${workspaceId}/files/suggestions/${suggestionId}/download`;
  return format ? `${url}?format=${format}` : url;
}

/** What follows a decision on a suggested file: every list of suggestions and of files. */
function invalidateAfterDecision(
  queryClient: QueryClient,
  workspaceId: string,
) {
  return queryClient.invalidateQueries({
    queryKey: ["workspace", workspaceId],
    predicate: (query) =>
      query.queryKey.some(
        (part) =>
          part === "files" ||
          part === "all-files" ||
          part === "suggested-files",
      ),
  });
}

/** Accept a suggested file (owners and editors): it is saved, overwriting the file of that name. */
export function useAcceptSuggestedFile(workspaceId: string) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (suggestionId: string) => {
      const { data, error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/files/suggestions/{suggestion_id}/accept",
        {
          params: {
            path: { workspace_id: workspaceId, suggestion_id: suggestionId },
          },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSettled: () => invalidateAfterDecision(queryClient, workspaceId),
  });
}

/** Reject a suggested file (owners and editors): the row is deleted, nothing is remembered. */
export function useRejectSuggestedFile(workspaceId: string) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (suggestionId: string) => {
      const { error, response } = await client.DELETE(
        "/api/v1/workspaces/{workspace_id}/files/suggestions/{suggestion_id}",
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
    onSettled: () => invalidateAfterDecision(queryClient, workspaceId),
  });
}

function multipart(file: File) {
  return {
    // The generated type names the field `string`; it is sent as multipart form data.
    body: { file: file as unknown as string },
    bodySerializer: () => {
      const form = new FormData();
      form.append("file", file);
      return form;
    },
  };
}

/**
 * Upload a document; fails with `file_too_large` (413), `unsupported_file_type` (415)
 * or `invalid_file_name` (422). A file with the same name is replaced.
 */
export function useUploadFile(workspaceId: string, area: FileArea) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (file: File) => {
      const { data, error, response } =
        area === "data-warehouse"
          ? await client.POST(
              "/api/v1/workspaces/{workspace_id}/data-warehouse/files",
              {
                params: { path: { workspace_id: workspaceId } },
                ...multipart(file),
              },
            )
          : await client.POST(
              "/api/v1/workspaces/{workspace_id}/systems/{system_id}/files",
              {
                params: {
                  path: { workspace_id: workspaceId, system_id: area.systemId },
                },
                ...multipart(file),
              },
            );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: () => invalidateFiles(queryClient, workspaceId, area),
  });
}

/** Where a member downloads a Source System's data dictionary (XLSX). */
export function dataDictionaryUrl(
  workspaceId: string,
  systemId: string,
): string {
  return `/api/v1/workspaces/${workspaceId}/systems/${systemId}/data-dictionary`;
}

/**
 * Save a Source System's data dictionary into its file area (owners and editors). Fails
 * with 404 before the first Snapshot; a dictionary saved earlier is replaced.
 */
export function useSaveDataDictionary(workspaceId: string, systemId: string) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  const area: FileArea = { systemId };
  return useMutation({
    mutationFn: async () => {
      const { data, error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}/files/data-dictionary",
        {
          params: { path: { workspace_id: workspaceId, system_id: systemId } },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: () => invalidateFiles(queryClient, workspaceId, area),
  });
}

/** The text of a file, for the editor. */
export function useFileText(workspaceId: string, fileId: string) {
  const client = useApiClient();
  return useQuery({
    queryKey: ["workspace", workspaceId, "file-text", fileId],
    gcTime: 0,
    queryFn: async () => {
      const { data, error, response } = await client.GET(
        "/api/v1/workspaces/{workspace_id}/files/{file_id}/content",
        { params: { path: { workspace_id: workspaceId, file_id: fileId } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data.content;
    },
  });
}

/** Overwrite a text file in place (no history); fails with `file_too_large` or `not_editable`. */
export function useSaveFileText(
  workspaceId: string,
  area: FileArea,
  fileId: string,
) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (content: string) => {
      const { data, error, response } = await client.PUT(
        "/api/v1/workspaces/{workspace_id}/files/{file_id}/content",
        {
          params: { path: { workspace_id: workspaceId, file_id: fileId } },
          body: { content },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: () => invalidateFiles(queryClient, workspaceId, area),
  });
}

export type FileIndexStatus = components["schemas"]["FileIndexStatus"];

const indexStatusKey = (workspaceId: string) =>
  ["workspace", workspaceId, "document-index-status"] as const;

/** Where indexing stands for each file of the Workspace; refreshes while any is unfinished. */
export function useIndexStatus(workspaceId: string) {
  const client = useApiClient();
  return useQuery({
    queryKey: indexStatusKey(workspaceId),
    refetchInterval: (query) =>
      query.state.status !== "error" &&
      query.state.data?.some(
        (row) =>
          row.index_status !== "indexed" && row.index_status !== "failed",
      )
        ? INDEXING_POLL_MS
        : false,
    queryFn: async () => {
      const { data, error, response } = await client.GET(
        "/api/v1/workspaces/{workspace_id}/documents/index-status",
        { params: { path: { workspace_id: workspaceId } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data.items;
    },
  });
}

/** Index one file again (owners and editors). */
export function useReindexDocument(workspaceId: string) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (fileId: string) => {
      const { error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/documents/{file_id}/reindex",
        { params: { path: { workspace_id: workspaceId, file_id: fileId } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
    },
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: indexStatusKey(workspaceId) }),
  });
}

/** Index every file of the Workspace again, as a background job (owners and editors). */
export function useReindexAllDocuments(workspaceId: string) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      const { error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/documents/reindex",
        { params: { path: { workspace_id: workspaceId } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
    },
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: indexStatusKey(workspaceId) }),
  });
}

/** Replace a file's content with an upload of the same type, keeping its name. */
export function useReplaceFile(
  workspaceId: string,
  area: FileArea,
  fileId: string,
) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (file: File) => {
      const { data, error, response } = await client.PUT(
        "/api/v1/workspaces/{workspace_id}/files/{file_id}/replace",
        {
          params: { path: { workspace_id: workspaceId, file_id: fileId } },
          ...multipart(file),
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: () => invalidateFiles(queryClient, workspaceId, area),
  });
}

/** Delete a file, with a document's search passages and their embeddings; no undo. */
export function useDeleteFile(
  workspaceId: string,
  area: FileArea,
  fileId: string,
) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      const { error, response } = await client.DELETE(
        "/api/v1/workspaces/{workspace_id}/files/{file_id}",
        { params: { path: { workspace_id: workspaceId, file_id: fileId } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
    },
    onSuccess: () => {
      void invalidateFiles(queryClient, workspaceId, area);
      void queryClient.invalidateQueries({
        queryKey: indexStatusKey(workspaceId),
      });
    },
  });
}

export type RetrievalTrace = components["schemas"]["RetrievalTrace"];
export type TraceEntry = components["schemas"]["TraceEntry"];

/** The retrieval playground: runs a search and returns each stage's ranking and scores. */
export function useExplainSearch(workspaceId: string) {
  const client = useApiClient();
  return useMutation({
    mutationFn: async (q: string) => {
      const { data, error, response } = await client.GET(
        "/api/v1/workspaces/{workspace_id}/documents/search/explain",
        { params: { path: { workspace_id: workspaceId }, query: { q } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
  });
}
