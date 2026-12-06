"use client";

import { ArrowRight } from "lucide-react";

import { useDwTables } from "../api/dwModel";
import { useStagingMappings } from "../api/mappings";
import { useScore } from "../api/score";
import { useSourceSystems } from "../api/systems";
import {
  useStageProgress,
  type StageStatus,
  type Workspace,
} from "../api/workspaces";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "../components/ui/table";
import { cn } from "../lib/utils";
import { Loading } from "../shell/Loading";
import { TopFailedChecks } from "./checksParts";
import { Big, Card } from "./overviewParts";
import { EmptyState, ErrorText, h3Classes, monoClasses } from "./parts";
import { groupTables } from "./stagingParts";

const STATUS_LABELS: Record<StageStatus, string> = {
  not_started: "Not started",
  in_progress: "In progress",
  complete: "Complete",
};

const STATUS_VARIANTS = {
  not_started: "neutral",
  in_progress: "accent",
  complete: "success",
} as const;

const GRADE_VARIANTS = {
  A: "success",
  B: "success",
  C: "warning",
  D: "danger",
  F: "danger",
} as const;

const SEVERITIES = [
  { severity: "error", one: "error", many: "errors", variant: "danger" },
  { severity: "warning", one: "warning", many: "warnings", variant: "warning" },
  { severity: "info", one: "info", many: "info", variant: "neutral" },
] as const;

const plural = (n: number, one: string, many: string) =>
  `${n} ${n === 1 ? one : many}`;

/**
 * The Staging Layer's root page: what the Layer holds, in three cards (Tables and Mappings
 * both open its Mappings folder, the third its Checks), and the Staging Tables per
 * Source System. `onOpen` takes the folder's last path segment.
 */
export function StagingOverviewPanel({
  workspace,
  onOpen,
}: {
  workspace: Workspace;
  onOpen: (folder: string) => void;
}) {
  const tables = useDwTables(workspace.id, "staging");
  const mappings = useStagingMappings(workspace.id);
  const systems = useSourceSystems(workspace.id);
  const progress = useStageProgress(workspace.id);
  const score = useScore(workspace.id);

  const status = progress.data?.dw_modeling.find(
    (l) => l.layer === "staging",
  )?.status;

  const header = () => (
    <header className="flex flex-col gap-2 border-b border-border pb-5 sm:flex-row sm:items-start">
      <div className="flex min-w-0 flex-1 flex-col gap-2">
        <h3
          id="folder-title"
          className={cn(
            h3Classes,
            "flex flex-wrap items-center gap-x-2 gap-y-1",
          )}
        >
          Staging Layer
          {status && (
            <Badge variant={STATUS_VARIANTS[status]} dot>
              {STATUS_LABELS[status]}
            </Badge>
          )}
        </h3>
      </div>
    </header>
  );

  if (tables.isPending) {
    return <Loading />;
  }
  if (tables.isError && !tables.data) {
    return (
      <section aria-labelledby="folder-title" className="flex flex-col gap-5">
        {header()}
        <ErrorText>
          Could not load the Staging Layer: {tables.error.message}
        </ErrorText>
      </section>
    );
  }
  const tableData = tables.data ?? [];

  if (tableData.length === 0) {
    return (
      <section aria-labelledby="folder-title" className="flex flex-col gap-5">
        {header()}
        <EmptyState title="No Staging Tables yet">
          Generate the Staging Layer on the Mappings page. Its tables and
          checks show here once it exists.
          <span className="mt-3 block">
            <Button type="button" onClick={() => onOpen("mappings")}>
              Open Mappings
              <ArrowRight aria-hidden />
            </Button>
          </span>
        </EmptyState>
      </section>
    );
  }

  if (systems.isPending) {
    return <Loading />;
  }
  if (systems.isError) {
    return (
      <section aria-labelledby="folder-title" className="flex flex-col gap-5">
        {header()}
        <ErrorText>
          Could not load the Source Systems: {systems.error.message}
        </ErrorText>
      </section>
    );
  }

  const sources = new Map(
    (mappings.data?.tables ?? []).map((t) => [
      t.table_id,
      {
        systemId: t.system_id,
        systemCode: t.system_code,
        schema: t.source_db_schema,
      },
    ]),
  );
  const { groups, other } = groupTables(tableData, systems.data, sources);
  const columns = tableData.reduce((sum, t) => sum + t.column_count, 0);
  // The table list does not carry Staging naming issues; the mappings do.
  const misnamed = new Set(
    (mappings.data?.tables ?? [])
      .filter(
        (t) =>
          t.naming_violations.length > 0 ||
          t.columns.some((c) => c.naming_violations.length > 0),
      )
      .map((t) => t.table_id),
  );
  const withIssues = tableData.filter((t) => misnamed.has(t.id)).length;

  const layer = score.data?.layers.find((l) => l.layer === "staging");
  const scored = layer?.scored && layer.score != null ? layer : null;
  const failed = (score.data?.failed_checks ?? []).filter(
    (c) => c.layer === "staging",
  );

  const rows = [
    ...groups.map(({ system, schemas }) => {
      const items = schemas.flatMap((s) => s.tables);
      return {
        key: system.code,
        name: system.name,
        code: system.code,
        schemas: schemas
          .map((s) => s.name)
          .filter(Boolean)
          .join(", "),
        items,
      };
    }),
    ...(other.length > 0
      ? [{ key: "other", name: "Other", code: "", schemas: "", items: other }]
      : []),
  ];

  return (
    <section aria-labelledby="folder-title" className="flex flex-col gap-6">
      {header()}
      {tables.isError && (
        <ErrorText>
          Could not refresh the Staging Layer: {tables.error.message}
        </ErrorText>
      )}
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        <Card
          name="Mappings"
          label={`Mappings: ${tableData.length} Staging Tables, ${columns} columns`}
          folder="dw/staging/mappings"
          onOpen={() => onOpen("mappings")}
        >
          <Big value={tableData.length} unit="Staging Tables" />
          <span className="text-sm text-muted-foreground tabular-nums">
            {plural(columns, "column", "columns")}, generated 1:1 from the
            source
          </span>
          {withIssues > 0 && (
            <Badge variant="warning" dot className="self-start">
              {withIssues} with naming issues
            </Badge>
          )}
        </Card>
        <Card
          name="Checks"
          label={
            scored
              ? `Checks score ${Math.floor(scored.score ?? 0)}`
              : "Checks: not scored"
          }
          folder="dw/staging/checks"
          onOpen={() => onOpen("checks")}
        >
          {scored ? (
            <span className="flex items-baseline gap-2">
              <Big value={Math.floor(scored.score ?? 0)} unit="/ 100" />
              {scored.grade && (
                <Badge variant={GRADE_VARIANTS[scored.grade]}>
                  Grade {scored.grade}
                </Badge>
              )}
            </span>
          ) : (
            <span className="text-md font-medium text-muted-foreground">
              Not scored
            </span>
          )}
          <span className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
            {SEVERITIES.map(({ severity, one, many, variant }) => {
              const n = failed.filter((c) => c.severity === severity).length;
              return n > 0 ? (
                <Badge key={severity} variant={variant} dot>
                  {plural(n, one, many)}
                </Badge>
              ) : null;
            })}
          </span>
        </Card>
      </div>
      <section
        aria-labelledby="by-system-title"
        className="flex flex-col gap-3"
      >
        <h4
          id="by-system-title"
          className="text-xs font-medium tracking-wide text-subtle-foreground uppercase"
        >
          By Source System
        </h4>
        <div className="overflow-hidden rounded-pill border border-border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Source System</TableHead>
                <TableHead>Database Schemas</TableHead>
                <TableHead className="text-end">Tables</TableHead>
                <TableHead className="text-end">Columns</TableHead>
                <TableHead className="text-end">Naming issues</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {rows.map((row) => (
                <TableRow key={row.key}>
                  <TableCell>
                    {row.name}
                    {row.code && (
                      <span
                        className={cn(
                          monoClasses,
                          "ms-2 text-muted-foreground",
                        )}
                      >
                        {row.code}
                      </span>
                    )}
                  </TableCell>
                  <TableCell className={monoClasses}>
                    {row.schemas || "-"}
                  </TableCell>
                  <TableCell className="text-end tabular-nums">
                    {row.items.length}
                  </TableCell>
                  <TableCell className="text-end tabular-nums">
                    {row.items.reduce((n, t) => n + t.column_count, 0)}
                  </TableCell>
                  <TableCell className="text-end tabular-nums">
                    {row.items.filter((t) => misnamed.has(t.id)).length}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      </section>
      {failed.length > 0 && (
        <TopFailedChecks
          layer="staging"
          failed={failed}
          onOpen={() => onOpen("checks")}
        />
      )}
    </section>
  );
}
