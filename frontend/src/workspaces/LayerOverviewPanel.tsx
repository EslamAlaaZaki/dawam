"use client";

import { ArrowLeftRight, ArrowRight, Database } from "lucide-react";

import { useAiReviews } from "../api/aiReview";
import {
  FACT_TYPE_LABELS,
  useDwTables,
  type DwTableSummary,
} from "../api/dwModel";
import { useCoverage } from "../api/mappings";
import { useScore } from "../api/score";
import {
  type Workspace,
} from "../api/workspaces";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import {
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "../components/ui/table";
import { Loading } from "../shell/Loading";
import { plural } from "./checksParts";
import { EmptyState, ErrorText, monoClasses } from "./parts";
import {
  AREA_NAMES, Bar, Big, ChecksCard, NeedsAttention, NumberCard, Section, SummaryGrid,
  SummaryTable, SummaryTitle, countText, layerScore, summaryNoteClasses, warehouseAttention,
} from "./summaryParts";

type Layer = "core" | "mart";

const DESCRIPTIONS = {
  core: "Dimensions and facts modelled from Staging.",
  mart: "Facts and aggregates shaped for reporting, on top of Core.",
};

const KINDS = [
  { kind: "dimension", one: "dimension", many: "dimensions" },
  { kind: "fact", one: "fact", many: "facts" },
  { kind: "bridge", one: "bridge", many: "bridges" },
  { kind: "generated", one: "generated", many: "generated" },
] as const;

/**
 * A Core or Mart Layer's root page: what the Layer holds, in three cards that open its Model,
 * Mappings and Checks folders, and its tables. `onOpen` takes the folder's last path
 * segment.
 */
export function LayerOverviewPanel({
  workspace,
  layer,
  onOpen,
  onOpenAiReview,
}: {
  workspace: Workspace;
  layer: Layer;
  onOpen: (folder: string) => void;
  onOpenAiReview: () => void;
}) {
  const name = AREA_NAMES[layer];
  const tables = useDwTables(workspace.id, layer);
  const score = useScore(workspace.id);
  const coverage = useCoverage(workspace.id);

  const reviews = useAiReviews(workspace.id);
  const header = <SummaryTitle title={`${name} Layer`} description={DESCRIPTIONS[layer]} />;

  if (tables.isPending) {
    return <Loading />;
  }
  if (tables.isError && !tables.data) {
    return (
      <section aria-labelledby="folder-title" className="flex flex-col gap-5">
        {header}
        <ErrorText>
          Could not load the {name} Layer: {tables.error.message}
        </ErrorText>
      </section>
    );
  }
  const tableData = tables.data ?? [];

  if (tableData.length === 0) {
    return (
      <section aria-labelledby="folder-title" className="flex flex-col gap-5">
        {header}
        <EmptyState title={`No ${name} tables yet`}>
          Build the {name} Layer on the Model page. Its mappings and checks
          show here once it exists.
          <span className="mt-3 block">
            <Button type="button" onClick={() => onOpen("model")}>
              Open Model
              <ArrowRight aria-hidden />
            </Button>
          </span>
        </EmptyState>
      </section>
    );
  }

  const withIssues = tableData.filter(
    (t) => t.naming_violation_count > 0,
  ).length;
  const aggregates = tableData.filter(
    (t) => t.kind === "fact" && t.is_aggregate,
  ).length;


  const layerCoverage = coverage.data?.layers.find((l) => l.layer === layer);
  const mapped = layerCoverage?.coverage;
  const coverageByTable = new Map(
    (layerCoverage?.tables ?? []).map((t) => [t.table_id, t.coverage.percent]),
  );
  const scoreByTable = new Map(
    (score.data?.tables ?? []).map((t) => [t.table_id, t.score]),
  );

  const failed = (score.data?.failed_checks ?? []).filter((check) => check.layer === layer);
  const to = (child: string, label: string) => ({
    folder: `dw/${layer}/${child}`, label, onOpen: () => onOpen(child),
  });
  const checks = to("checks", "Checks");

  const dimensions = tableData.filter(
    (t) => t.kind === "dimension" || t.kind === "generated",
  );
  const facts = tableData.filter(
    (t) => t.kind !== "dimension" && t.kind !== "generated",
  );

  const mappedCell = (t: DwTableSummary) => {
    const percent = coverageByTable.get(t.id);
    return t.kind === "generated" || percent === undefined
      ? "-"
      : `${Math.round(percent)}%`;
  };

  const modelBreakdown = KINDS.flatMap(({ kind, one, many }) => {
    const count = tableData.filter((table) => table.kind === kind).length;
    return count > 0 ? [plural(count, one, many)] : [];
  });
  if (aggregates > 0) modelBreakdown.push(plural(aggregates, "aggregate", "aggregates"));

  return (
    <section aria-labelledby="folder-title" className="flex flex-col gap-6">
      {header}
      {tables.isError && (
        <ErrorText>
          Could not refresh the {name} Layer: {tables.error.message}
        </ErrorText>
      )}
      <SummaryGrid columns={3}>
        <NumberCard title="Model" icon={Database} to={to("model", "Model")}>
          <Big value={tableData.length} unit="tables" />
          <span className={summaryNoteClasses}>{modelBreakdown.join(" · ")}</span>
          {withIssues > 0 && <Badge variant="warning" dot className="self-start">{countText(withIssues)} with naming issues</Badge>}
        </NumberCard>
        <NumberCard title="Mappings" icon={ArrowLeftRight} to={to("mappings", "Mappings")}>
          {mapped ? (
            <>
              <Big value={`${Math.round(mapped.percent)}%`} unit="mapped" />
              <Bar percent={mapped.percent} />
              <span className={summaryNoteClasses}>
                {countText(mapped.covered)} of {countText(mapped.total)} columns · {countText(mapped.system)} system columns
              </span>
            </>
          ) : <span className="text-md font-medium text-muted-foreground">Not available</span>}
        </NumberCard>
        <ChecksCard to={checks} score={layerScore(score.data, layer)} failed={failed} />
      </SummaryGrid>
      {dimensions.length > 0 && (
        <Section id="dimensions-title" title="Dimensions">
          <SummaryTable labelledBy="dimensions-title">
            <TableHeader>
              <TableRow>
                <TableHead>Table</TableHead>
                <TableHead>SCD</TableHead>
                <TableHead>Conformed</TableHead>
                <TableHead className="text-end">Columns</TableHead>
                <TableHead className="text-end">Mapped</TableHead>
                <TableHead className="text-end">Naming issues</TableHead>
                <TableHead className="text-end">Checks score</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {dimensions.map((t) => {
                const tableScore = scoreByTable.get(t.id);
                return (
                  <TableRow key={t.id}>
                    <TableCell className={monoClasses}>
                      {t.name}
                      {t.kind === "generated" && (
                        <Badge className="ms-2">Generated</Badge>
                      )}
                    </TableCell>
                    <TableCell>
                      {t.scd_type != null ? (
                        <Badge variant={t.scd_type === 2 ? "info" : "neutral"}>
                          Type {t.scd_type}
                        </Badge>
                      ) : (
                        "-"
                      )}
                    </TableCell>
                    <TableCell>
                      {t.is_conformed ? (
                        <Badge variant="success">Conformed</Badge>
                      ) : (
                        "-"
                      )}
                    </TableCell>
                    <TableCell className="text-end tabular-nums">
                      {countText(t.column_count)}
                    </TableCell>
                    <TableCell className="text-end tabular-nums">
                      {mappedCell(t)}
                    </TableCell>
                    <TableCell className="text-end tabular-nums">
                      {countText(t.naming_violation_count)}
                    </TableCell>
                    <TableCell className="text-end tabular-nums">
                      {tableScore === undefined ? "-" : Math.floor(tableScore)}
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </SummaryTable>
        </Section>
      )}
      {facts.length > 0 && (
        <Section
          id="facts-title"
          title={layer === "core" ? "Facts and bridges" : "Facts"}
        >
          <SummaryTable labelledBy="facts-title">
            <TableHeader>
              <TableRow>
                <TableHead>Table</TableHead>
                <TableHead>Type</TableHead>
                <TableHead>Grain</TableHead>
                <TableHead className="text-end">Columns</TableHead>
                <TableHead className="text-end">Mapped</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {facts.map((t) => (
                <TableRow key={t.id}>
                  <TableCell className={monoClasses}>
                    {t.name}
                    {t.is_aggregate && <Badge className="ms-2">Aggregate</Badge>}
                  </TableCell>
                  <TableCell>
                    {t.kind === "bridge"
                      ? "Bridge"
                      : t.fact_type
                        ? FACT_TYPE_LABELS[t.fact_type]
                        : "-"}
                  </TableCell>
                  <TableCell className="text-muted-foreground">
                    {t.grain || "-"}
                  </TableCell>
                  <TableCell className="text-end tabular-nums">
                    {countText(t.column_count)}
                  </TableCell>
                  <TableCell className="text-end tabular-nums">
                    {mappedCell(t)}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </SummaryTable>
        </Section>
      )}
      <NeedsAttention
        items={warehouseAttention(failed, reviews.data?.items[0], (folder) => {
          if (folder === checks.folder) checks.onOpen();
          else onOpenAiReview();
        }, layer)}
        all={{ ...checks, label: `All ${name} checks` }}
        pending={score.isPending || reviews.isPending}
      />
    </section>
  );
}
