"use client";

import { ArrowRight, Table2, TriangleAlert } from "lucide-react";

import { useAiReviews } from "../api/aiReview";
import { useDwTables } from "../api/dwModel";
import { useStagingMappings } from "../api/mappings";
import { useScore } from "../api/score";
import { useSourceSystems } from "../api/systems";
import { type Workspace } from "../api/workspaces";
import { Button } from "../components/ui/button";
import {
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "../components/ui/table";
import { cn } from "../lib/utils";
import { Loading } from "../shell/Loading";
import { plural } from "./checksParts";
import { EmptyState, ErrorText, monoClasses } from "./parts";
import { groupTables } from "./stagingParts";
import {
  Big, ChecksCard, NeedsAttention, NumberCard, Section, SummaryGrid, SummaryTable,
  SummaryTitle, countText, layerScore, summaryNoteClasses, warehouseAttention,
} from "./summaryParts";

/**
 * The Staging Layer's root page: Tables and Naming issues open Mappings, and Checks score
 * opens Checks. The table counts are grouped by
 * Source System. `onOpen` takes the folder's last path segment.
 */
export function StagingOverviewPanel({
  workspace,
  onOpen,
  onOpenAiReview,
}: {
  workspace: Workspace;
  onOpen: (folder: string) => void;
  onOpenAiReview: () => void;
}) {
  const tables = useDwTables(workspace.id, "staging");
  const mappings = useStagingMappings(workspace.id);
  const systems = useSourceSystems(workspace.id);
  const score = useScore(workspace.id);

  const reviews = useAiReviews(workspace.id);
  const header = (
    <SummaryTitle
      title="Staging Layer"
      description="One Staging Table per source table, generated 1:1 from the Source Systems."
    />
  );

  if (tables.isPending) {
    return <Loading />;
  }
  if (tables.isError && !tables.data) {
    return (
      <section aria-labelledby="folder-title" className="flex flex-col gap-5">
        {header}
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
        {header}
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
        {header}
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

  const failed = (score.data?.failed_checks ?? []).filter((check) => check.layer === "staging");
  const checks = { folder: "dw/staging/checks", label: "Checks", onOpen: () => onOpen("checks") };
  const mappingsLink = { folder: "dw/staging/mappings", label: "Mappings", onOpen: () => onOpen("mappings") };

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
      {header}
      {tables.isError && (
        <ErrorText>
          Could not refresh the Staging Layer: {tables.error.message}
        </ErrorText>
      )}
      <SummaryGrid columns={3}>
        <NumberCard title="Staging Tables" icon={Table2} to={mappingsLink}>
          <Big value={tableData.length} unit="Staging Tables" />
          <span className={summaryNoteClasses}>{plural(columns, "column", "columns")}, generated 1:1 from the source</span>
        </NumberCard>
        <NumberCard title="Naming issues" icon={TriangleAlert} to={mappingsLink}>
          <Big value={mappings.data ? withIssues : "—"} unit="tables" />
          <span className={summaryNoteClasses}>Names that break the naming rules</span>
        </NumberCard>
        <ChecksCard to={checks} score={layerScore(score.data, "staging")} failed={failed} />
      </SummaryGrid>
      <Section id="by-system-title" title="By Source System">
        <SummaryTable labelledBy="by-system-title">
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
                  {countText(row.items.length)}
                </TableCell>
                <TableCell className="text-end tabular-nums">
                  {countText(row.items.reduce((n, t) => n + t.column_count, 0))}
                </TableCell>
                <TableCell className="text-end tabular-nums">
                  {mappings.data ? countText(row.items.filter((t) => misnamed.has(t.id)).length) : "—"}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </SummaryTable>
      </Section>
      <NeedsAttention
        items={warehouseAttention(failed, reviews.data?.items[0], (folder) => {
          if (folder === checks.folder) checks.onOpen();
          else onOpenAiReview();
        }, "staging")}
        all={{ ...checks, label: "All Staging checks" }}
        pending={score.isPending || reviews.isPending}
      />
    </section>
  );
}
