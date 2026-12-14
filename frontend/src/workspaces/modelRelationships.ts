import type { DwTable } from "../api/dwModel";

/** The column-level links drawn in the Model diagram and listed on a Model table. */
export function tableRelationships(table: DwTable, tables: Iterable<DwTable>) {
  return {
    out: table.columns.filter((c) => c.role === "fk" && c.references_table_id),
    incoming: [...tables].flatMap((from) =>
      from.id === table.id
        ? []
        : from.columns
            .filter((c) => c.role === "fk" && c.references_table_id === table.id)
            .map((column) => ({ from, column })),
    ),
  };
}
