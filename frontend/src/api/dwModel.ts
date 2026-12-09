// The Core and Mart model editor (spec stories 89-93a).
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";

import { ApiError } from "./client";
import { useApiClient } from "./context";
import type { components } from "./schema";

export type DwTable = components["schemas"]["DwTable"];
export type DwTableSummary = components["schemas"]["DwTableSummary"];
export type DwColumn = components["schemas"]["DwColumn"];
export type StagingResult = components["schemas"]["StagingResult"];
export type DwLayer = DwTable["layer"];
export type CreateDwTableRequest = components["schemas"]["CreateDwTableRequest"];
export type UpdateDwColumnRequest = components["schemas"]["UpdateDwColumnRequest"];
export type UpdateDwTableRequest = components["schemas"]["UpdateDwTableRequest"];
export type CreateDwColumnRequest = components["schemas"]["CreateDwColumnRequest"];
export type DwIndex = components["schemas"]["DwIndex"];
export type DownstreamItem = components["schemas"]["DownstreamItemOut"];

export const FACT_TYPE_LABELS: Record<NonNullable<DwTable["fact_type"]>, string> = {
  transactional: "Transactional",
  periodic_snapshot: "Periodic snapshot",
  accumulating_snapshot: "Accumulating snapshot",
  factless: "Factless",
};

export const ADDITIVITY_LABELS: Record<NonNullable<DwColumn["additivity"]>, string> = {
  additive: "Additive",
  semi_additive: "Semi-additive",
  non_additive: "Non-additive",
};

/** What a user may give a column; the SCD housekeeping roles belong to DAWAM. */
export const COLUMN_ROLE_LABELS = {
  sk: "Surrogate key",
  nk: "Natural key",
  fk: "Foreign key",
  measure: "Measure",
  attribute: "Attribute",
  degenerate_dimension: "Degenerate dimension",
  audit: "Audit column",
} as const;

export const NEUTRAL_TYPES = [
  "smallint",
  "integer",
  "bigint",
  "decimal",
  "float",
  "double",
  "boolean",
  "char",
  "string",
  "text",
  "binary",
  "date",
  "time",
  "timestamp",
  "timestamptz",
  "uuid",
  "json",
] as const;

const INDEX_PLATFORMS: ReadonlySet<string> = new Set(["postgresql", "sqlserver", "oracle"]);

/** Whether the platform has indexes; Snowflake and BigQuery have none, so DAWAM makes none. */
export function hasIndexes(platform: string | undefined): boolean {
  return platform !== undefined && INDEX_PLATFORMS.has(platform);
}

/** Each platform's longest identifier (bytes), as the backend's platform profiles. */
const IDENTIFIER_LIMITS: Readonly<Record<string, number>> = {
  postgresql: 63,
  sqlserver: 128,
  oracle: 128,
  snowflake: 255,
  bigquery: 300,
};

/**
 * DAWAM's name for an index, as the server gives it: `ix_<table>_<col>...`. A longer name is
 * shortened with a hash the server computes; then `null` (show the server's name after save).
 */
export function indexName(platform: string, table: string, columns: readonly string[]) {
  const name = ["ix", table, columns.join("_")].filter(Boolean).join("_");
  const limit = IDENTIFIER_LIMITS[platform] ?? 63;
  return new TextEncoder().encode(name).length <= limit ? name : null;
}

const root = (workspaceId: string) => ["workspace", workspaceId, "dw-model"] as const;
const listKey = (workspaceId: string, layer: DwLayer) =>
  [...root(workspaceId), "list", layer] as const;
const tableKey = (workspaceId: string, tableId: string) =>
  [...root(workspaceId), "table", tableId] as const;

/** The tables of one Layer, by name. */
export function useDwTables(workspaceId: string, layer: DwLayer) {
  const client = useApiClient();
  return useQuery({
    queryKey: listKey(workspaceId, layer),
    queryFn: async () => {
      const { data, error, response } = await client.GET(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables",
        { params: { path: { workspace_id: workspaceId }, query: { layer } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data.items;
    },
  });
}

/** One table with its columns. */
export function useDwTable(workspaceId: string, tableId: string | null) {
  const client = useApiClient();
  return useQuery({
    queryKey: tableKey(workspaceId, tableId ?? ""),
    enabled: tableId !== null,
    queryFn: async () => {
      const { data, error, response } = await client.GET(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}",
        { params: { path: { workspace_id: workspaceId, dw_table_id: tableId as string } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
  });
}

/**
 * What deleting a table (`columnId` null) or one of its columns does at once in the Layers
 * above and the KPIs, for the delete confirm. Fetched while `enabled` (the confirm is open).
 */
export function useDwDeleteImpact(
  workspaceId: string,
  tableId: string,
  columnId: string | null,
  enabled: boolean,
) {
  const client = useApiClient();
  return useQuery({
    queryKey: [...root(workspaceId), "delete-impact", tableId, columnId ?? ""] as const,
    enabled,
    staleTime: 0,
    queryFn: async () => {
      const { data, error, response } = columnId
        ? await client.GET(
            "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/columns/{dw_column_id}/delete-impact",
            {
              params: {
                path: { workspace_id: workspaceId, dw_table_id: tableId, dw_column_id: columnId },
              },
            },
          )
        : await client.GET(
            "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/delete-impact",
            { params: { path: { workspace_id: workspaceId, dw_table_id: tableId } } },
          );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data.items;
    },
  });
}

/** Anything in the model may change what a table or the lists show: refetch them all. */
function useRefreshModel(workspaceId: string) {
  const queryClient = useQueryClient();
  return () =>
    Promise.all([
      queryClient.invalidateQueries({ queryKey: root(workspaceId) }),
      // The Staging Mappings page lists the same tables and columns.
      queryClient.invalidateQueries({
        queryKey: ["workspace", workspaceId, "dw-staging-mappings"],
      }),
    ]);
}

/** Create a Core or Mart table; fails with `invalid_model` (422) or `name_taken` (409). */
export function useCreateDwTable(workspaceId: string) {
  const client = useApiClient();
  const refresh = useRefreshModel(workspaceId);
  return useMutation({
    mutationFn: async (body: CreateDwTableRequest) => {
      const { data, error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables",
        { params: { path: { workspace_id: workspaceId } }, body },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: refresh,
  });
}

/** Generate the Staging Layer from the Source Schema; running it again adds only what is new. */
export function useGenerateStaging(workspaceId: string) {
  const client = useApiClient();
  const refresh = useRefreshModel(workspaceId);
  return useMutation({
    mutationFn: async () => {
      const { data, error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/staging/generate",
        { params: { path: { workspace_id: workspaceId } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: refresh,
  });
}

/** Edit a table; a stale `version` fails with `ApiError` 409. */
export function useUpdateDwTable(workspaceId: string, tableId: string) {
  const client = useApiClient();
  const refresh = useRefreshModel(workspaceId);
  return useMutation({
    mutationFn: async (body: UpdateDwTableRequest) => {
      const { data, error, response } = await client.PATCH(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}",
        { params: { path: { workspace_id: workspaceId, dw_table_id: tableId } }, body },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: refresh,
  });
}

/** Edit a column; a stale `version` fails with `ApiError` 409 `version_conflict`. */
export function useUpdateDwColumn(workspaceId: string, tableId: string) {
  const client = useApiClient();
  const refresh = useRefreshModel(workspaceId);
  return useMutation({
    mutationFn: async ({
      columnId,
      body,
    }: {
      columnId: string;
      body: UpdateDwColumnRequest;
    }) => {
      const { data, error, response } = await client.PATCH(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/columns/{dw_column_id}",
        {
          params: {
            path: { workspace_id: workspaceId, dw_table_id: tableId, dw_column_id: columnId },
          },
          body,
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: refresh,
  });
}

/** A proposed table edit that may reach downstream: only its name does. */
export type TableEditPreview = components["schemas"]["TableEditImpactRequest"];
/** A proposed column edit that may reach downstream: its name, type or nullability. */
export type ColumnEditPreview = components["schemas"]["ColumnEditImpactRequest"];

/**
 * What saving a proposed table rename would do at once downstream (read-only; the edit
 * confirm calls it on Save, and saves only after the member agrees to what it lists).
 */
export function usePreviewDwTableEdit(workspaceId: string, tableId: string) {
  const client = useApiClient();
  return useMutation({
    mutationFn: async (body: TableEditPreview) => {
      const { data, error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/edit-impact",
        {
          params: { path: { workspace_id: workspaceId, dw_table_id: tableId } },
          body,
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data.items;
    },
  });
}

/** What saving a proposed column name, type or nullability would do downstream (read-only). */
export function usePreviewDwColumnEdit(workspaceId: string, tableId: string) {
  const client = useApiClient();
  return useMutation({
    mutationFn: async ({ columnId, body }: { columnId: string; body: ColumnEditPreview }) => {
      const { data, error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/columns/{dw_column_id}/edit-impact",
        {
          params: {
            path: {
              workspace_id: workspaceId,
              dw_table_id: tableId,
              dw_column_id: columnId,
            },
          },
          body,
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data.items;
    },
  });
}

/** Delete a table; fails with `table_referenced` (409) while another table points at it. */
export function useDeleteDwTable(workspaceId: string, tableId: string) {
  const client = useApiClient();
  const refresh = useRefreshModel(workspaceId);
  return useMutation({
    mutationFn: async () => {
      const { error, response } = await client.DELETE(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}",
        { params: { path: { workspace_id: workspaceId, dw_table_id: tableId } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
    },
    onSuccess: refresh,
  });
}

/** Add a column to a table. */
export function useCreateDwColumn(workspaceId: string, tableId: string) {
  const client = useApiClient();
  const refresh = useRefreshModel(workspaceId);
  return useMutation({
    mutationFn: async (body: CreateDwColumnRequest) => {
      const { data, error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/columns",
        { params: { path: { workspace_id: workspaceId, dw_table_id: tableId } }, body },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: refresh,
  });
}

/** Delete a column (not an SCD2 housekeeping one). */
export function useDeleteDwColumn(workspaceId: string, tableId: string) {
  const client = useApiClient();
  const refresh = useRefreshModel(workspaceId);
  return useMutation({
    mutationFn: async (columnId: string) => {
      const { error, response } = await client.DELETE(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/columns/{dw_column_id}",
        {
          params: {
            path: { workspace_id: workspaceId, dw_table_id: tableId, dw_column_id: columnId },
          },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
    },
    onSuccess: refresh,
  });
}

/** Add an index (columns in order); fails with `index_exists` or `indexes_unsupported` (409). */
export function useCreateDwIndex(workspaceId: string, tableId: string) {
  const client = useApiClient();
  const refresh = useRefreshModel(workspaceId);
  return useMutation({
    mutationFn: async (columns: string[]) => {
      const { data, error, response } = await client.POST(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/indexes",
        {
          params: { path: { workspace_id: workspaceId, dw_table_id: tableId } },
          body: { columns },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: refresh,
  });
}

/** Change an index's columns or order; fails with `version_conflict` or `index_exists` (409). */
export function useUpdateDwIndex(workspaceId: string, tableId: string) {
  const client = useApiClient();
  const refresh = useRefreshModel(workspaceId);
  return useMutation({
    mutationFn: async ({
      indexId,
      version,
      columns,
    }: {
      indexId: string;
      version: number;
      columns: string[];
    }) => {
      const { data, error, response } = await client.PATCH(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/indexes/{dw_index_id}",
        {
          params: {
            path: { workspace_id: workspaceId, dw_table_id: tableId, dw_index_id: indexId },
          },
          body: { version, columns },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: refresh,
  });
}

/** Delete an index; a later run may suggest it again. */
export function useDeleteDwIndex(workspaceId: string, tableId: string) {
  const client = useApiClient();
  const refresh = useRefreshModel(workspaceId);
  return useMutation({
    mutationFn: async (indexId: string) => {
      const { error, response } = await client.DELETE(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}/indexes/{dw_index_id}",
        {
          params: {
            path: { workspace_id: workspaceId, dw_table_id: tableId, dw_index_id: indexId },
          },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
    },
    onSuccess: refresh,
  });
}
