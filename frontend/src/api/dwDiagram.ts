// The star/snowflake diagram reads the whole model of a Layer (story 94).
import { useQueries } from "@tanstack/react-query";

import { ApiError } from "./client";
import { useApiClient } from "./context";
import { useDwTables, type DwLayer, type DwTable } from "./dwModel";

/**
 * The tables of a Layer with their columns. A Mart fact points at Core conformed
 * dimensions, so a Mart's model includes those too.
 */
export function useLayerModel(workspaceId: string, layer: DwLayer) {
  const client = useApiClient();
  const own = useDwTables(workspaceId, layer);
  const core = useDwTables(workspaceId, "core");
  const wanted = [
    ...(own.data ?? []),
    ...(layer === "mart"
      ? (core.data ?? []).filter((t) => t.kind === "dimension" || t.kind === "generated")
      : []),
  ];
  const details = useQueries({
    queries: wanted.map((t) => tableQuery(client, workspaceId, t.id)),
  });
  const failed = own.error ?? details.find((d) => d.error)?.error ?? null;
  const pending =
    own.isPending || (layer === "mart" && core.isPending) || details.some((d) => d.isPending);
  return {
    tables: details.flatMap((d) => (d.data ? [d.data] : [])),
    isPending: pending && !failed,
    error: failed,
  };
}

/**
 * The ids of the tables with a column whose name contains `needle` (already lowercased).
 * The tables' columns are read only once a search starts, and shared with the diagram.
 */
export function useTablesWithColumn(
  workspaceId: string,
  tables: readonly { id: string }[],
  needle: string,
): ReadonlySet<string> {
  const client = useApiClient();
  const details = useQueries({
    queries: tables.map((t) => ({
      ...tableQuery(client, workspaceId, t.id),
      enabled: needle !== "",
    })),
  });
  if (needle === "") {
    return new Set();
  }
  return new Set(
    details.flatMap((d) =>
      d.data && d.data.columns.some((c) => c.name.toLowerCase().includes(needle))
        ? [d.data.id]
        : [],
    ),
  );
}

function tableQuery(client: ReturnType<typeof useApiClient>, workspaceId: string, id: string) {
  return {
    queryKey: ["workspace", workspaceId, "dw-model", "table", id],
    queryFn: async (): Promise<DwTable> => {
      const { data, error, response } = await client.GET(
        "/api/v1/workspaces/{workspace_id}/data-warehouse/tables/{dw_table_id}",
        { params: { path: { workspace_id: workspaceId, dw_table_id: id } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
  };
}
