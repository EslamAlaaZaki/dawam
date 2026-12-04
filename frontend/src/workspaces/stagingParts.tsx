import { X } from "lucide-react";

import type { DwTableSummary, StagingResult } from "../api/dwModel";
import type { SourceSystem } from "../api/systems";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { monoClasses } from "./parts";

export type Group = {
  system: SourceSystem;
  schemas: { name: string; tables: DwTableSummary[] }[];
};

/** Where a Staging Table comes from, as its mapping says (a rename does not change it). */
export interface TableSource {
  systemId: string | null;
  systemCode: string | null;
  schema: string | null;
}

/**
 * Groups Staging Tables by Source System and database schema. The source is the table's
 * mapping (`sources`, by table id); a table with none (or while mappings load) falls back to
 * its name, `stg_<system code>_<database schema>_<table>`, with the Workspace's codes.
 */
export function groupTables(
  tables: DwTableSummary[],
  systems: SourceSystem[],
  sources: Map<string, TableSource> = new Map(),
): { groups: Group[]; other: DwTableSummary[] } {
  // The longest code first, so `erp_eu` wins over `erp` for `stg_erp_eu_dbo_orders`.
  const known = [...systems].sort((a, b) => b.code.length - a.code.length);
  const bySystem = new Map<string, Map<string, DwTableSummary[]>>();
  const other: DwTableSummary[] = [];
  for (const table of tables) {
    const name = table.name.toLowerCase();
    // The longest matching code first; the next one if it leaves no schema and table.
    let placed: { system: SourceSystem; schema: string } | null = null;
    const source = sources.get(table.id);
    const mapped = source
      ? systems.find(
          (s) =>
            (source.systemId !== null && s.id === source.systemId) ||
            (source.systemCode !== null &&
              s.code.toLowerCase() === source.systemCode.toLowerCase()),
        )
      : undefined;
    if (mapped) {
      placed = { system: mapped, schema: source?.schema ?? "" };
    }
    for (const system of placed ? [] : known) {
      const prefix = `stg_${system.code.toLowerCase()}_`;
      if (!name.startsWith(prefix)) {
        continue;
      }
      const rest = name.slice(prefix.length);
      const cut = rest.indexOf("_");
      if (cut >= 1 && cut < rest.length - 1) {
        placed = { system, schema: rest.slice(0, cut) };
        break;
      }
    }
    if (!placed) {
      other.push(table);
      continue;
    }
    const { system, schema } = placed;
    const schemas =
      bySystem.get(system.code) ?? new Map<string, DwTableSummary[]>();
    schemas.set(schema, [...(schemas.get(schema) ?? []), table]);
    bySystem.set(system.code, schemas);
  }
  const groups = known
    .filter((s) => bySystem.has(s.code))
    .sort((a, b) => a.code.localeCompare(b.code))
    .map((system) => ({
      system,
      schemas: [...(bySystem.get(system.code) ?? [])]
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([name, items]) => ({ name, tables: items })),
    }));
  return { groups, other };
}

/** The "Generated" strip after a run: what was created, and what to review. */
export function ResultStrip({
  result,
  onDismiss,
}: {
  result: StagingResult;
  onDismiss: () => void;
}) {
  return (
    <div
      role="status"
      aria-label="Generation result"
      className="flex flex-col gap-3 rounded-pill border border-border bg-surface-raised p-4 text-sm"
    >
      <div className="flex flex-wrap items-center gap-2">
        <Badge variant="success">Generated</Badge>
        <span>
          {result.tables_created}{" "}
          {result.tables_created === 1 ? "Staging Table" : "Staging Tables"} and{" "}
          {result.columns_created}{" "}
          {result.columns_created === 1 ? "column" : "columns"} created.{" "}
          {result.tables_existing}{" "}
          {result.tables_existing === 1 ? "source table" : "source tables"}{" "}
          already had one and were left as they are.
        </span>
        {result.flags.length > 0 && (
          <Badge variant="warning">{result.flags.length} to review</Badge>
        )}
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className="ms-auto"
          aria-label="Dismiss"
          onClick={onDismiss}
        >
          <X aria-hidden />
        </Button>
      </div>
      {result.flags.length > 0 && (
        <ul aria-label="To review" className="flex flex-col gap-1.5">
          {result.flags.map((flag, i) => (
            <li key={i} className="flex flex-wrap items-center gap-2">
              <span className={monoClasses}>
                {flag.column_name
                  ? `${flag.table_name}.${flag.column_name}`
                  : flag.table_name}
              </span>
              <Badge variant="warning" className="font-mono">
                {flag.code}
              </Badge>
              <span className="text-muted-foreground">{flag.message}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
