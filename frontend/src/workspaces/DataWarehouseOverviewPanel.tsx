"use client";

import { FileCode, Folder, Gauge, GitBranch, Settings } from "lucide-react";
import { Fragment } from "react";

import { PLATFORM_LABELS, useDataWarehouse } from "../api/dataWarehouse";
import { useDdlFiles } from "../api/ddl";
import { useWorkspaceFiles } from "../api/files";
import { useKpiList } from "../api/kpis";
import { allows, type Workspace } from "../api/workspaces";
import { Button, buttonVariants } from "../components/ui/button";
import { TableBody, TableCell, TableHead, TableHeader, TableRow } from "../components/ui/table";
import { Loading } from "../shell/Loading";
import { DwDownloadMenu } from "./DwDownloadMenu";
import { plural } from "./checksParts";
import { ErrorText, monoClasses } from "./parts";
import {
  AREA_NAMES, AiReviewCard, Bar, Big, CHECK_AREAS, Grade, KpiCard, NeedsAttention,
  NumberCard, ScoreValue, Section, SummaryGrid, SummaryLink, SummaryTable,
  SummaryTitle, countText, layerScore, summaryNoteClasses, warehouseAttention,
} from "./summaryParts";
import { useWarehouseSummary } from "./warehouseSummaryData";

const WEEKDAY_LABELS: Record<string, string> = {
  monday: "Mon",
  tuesday: "Tue",
  wednesday: "Wed",
  thursday: "Thu",
  friday: "Fri",
  saturday: "Sat",
  sunday: "Sun",
};

/** "Sat and Sun", "Fri, Sat and Sun". */
function listDays(days: string[]): string {
  const labels = Object.keys(WEEKDAY_LABELS)
    .filter((d) => days.includes(d))
    .map((d) => WEEKDAY_LABELS[d]!);
  if (labels.length <= 1) {
    return labels[0] ?? "none";
  }
  return `${labels.slice(0, -1).join(", ")} and ${labels[labels.length - 1]}`;
}

/** Setup values, each in the mono font, between " · ". */
function Mono({ values }: { values: string[] }) {
  return (
    <>
      {values.map((v, i) => (
        <Fragment key={i}>
          {i > 0 && " · "}
          <span className={monoClasses}>{v}</span>
        </Fragment>
      ))}
    </>
  );
}

/**
 * The Data Warehouse's root page once it is set up: the setup at a glance, the score, one row
 * per Layer and links to the rest of the folder. `onOpen` takes a folder id below `dw`
 * (`core`, `kpis`, ...); `onEdit` opens the setup dialog.
 */
export function DataWarehouseOverviewPanel({
  workspace,
  onOpen,
  onEdit,
}: {
  workspace: Workspace;
  onOpen: (folder: string) => void;
  onEdit: () => void;
}) {
  const warehouse = useDataWarehouse(workspace.id);
  const { layers, tablesPending, tablesError, score, reviews } = useWarehouseSummary(workspace.id);
  const kpis = useKpiList(
    workspace.id,
    { systemId: null, workspaceWide: true },
    allows(workspace, "kpi.view_review") ? "all" : "catalog",
  );
  const files = useWorkspaceFiles(workspace.id);
  const ddl = useDdlFiles(workspace.id);

  if (warehouse.isPending || tablesPending) return <Loading />;

  const dw = warehouse.data;
  const naming = dw?.naming_rules;
  const schemas = dw?.layer_schemas;
  const dates = dw?.date_dimension;
  const to = (child: string, label: string) => ({
    folder: `dw/${child}`, label, onOpen: () => onOpen(child),
  });
  const latestReview = reviews.data?.items[0];
  const failed = score.data?.failed_checks ?? [];
  const fileCount = files.data?.length;

  return (
    <section aria-labelledby="folder-title" className="flex flex-col gap-6">
      <SummaryTitle
        title="Data Warehouse"
        description="Three Layers, built from the Source Systems: Staging, Core and Mart."
        actions={
          <>
            <SummaryLink to={to("lineage", "Lineage")} className={buttonVariants()}>
              <GitBranch aria-hidden /> Lineage
            </SummaryLink>
            <SummaryLink
              to={to("ddl", "DDL")}
              className={buttonVariants()}
              title={ddl.data && `${plural(ddl.data.items.length, "file", "files")} for ${PLATFORM_LABELS[ddl.data.platform]}`}
            >
              <FileCode aria-hidden /> DDL
            </SummaryLink>
            <DwDownloadMenu workspaceId={workspace.id} />
            <Button type="button" onClick={onEdit}><Settings aria-hidden /> Edit setup</Button>
          </>
        }
      />
      {tablesError && <ErrorText>Could not load the Layers: {tablesError.message}</ErrorText>}
      <SummaryGrid>
        <NumberCard title="Checks score" icon={Gauge}>
          <ScoreValue score={score.data} />
          <span className="flex flex-col gap-1">
            {CHECK_AREAS.map((area) => {
              const item = layerScore(score.data, area);
              const value = item?.score == null ? null : Math.floor(item.score);
              const result = value == null ? "Not scored" : `${value}${item?.grade ? ` · ${item.grade}` : ""}`;
              return (
                <SummaryLink
                  key={area}
                  to={to(`${area}/checks`, "Checks")}
                  aria-label={`${AREA_NAMES[area]} checks, ${result}`}
                  className="grid grid-cols-[3.5rem_minmax(0,1fr)_auto] items-center gap-2 rounded-md text-xs leading-5 hover:bg-surface"
                >
                  <span>{AREA_NAMES[area]}</span>
                  <Bar percent={value ?? 0} />
                  <span className="min-w-11 text-end text-muted-foreground tabular-nums">{result}</span>
                </SummaryLink>
              );
            })}
          </span>
        </NumberCard>
        <AiReviewCard to={to("ai-review", "AI review")} review={latestReview} pending={reviews.isPending} error={reviews.isError} />
        <KpiCard to={to("kpis", "KPIs")} data={kpis.data} />
        <NumberCard title="Documents" icon={Folder} to={to("files", "Documents")}>
          <Big value={fileCount ?? "—"} unit={fileCount === 1 ? "file" : "files"} />
          <span className={summaryNoteClasses}>Requirements and mapping sheets</span>
        </NumberCard>
      </SummaryGrid>
      <Section id="layers-title" title="Layers">
        <SummaryTable labelledBy="layers-title">
          <TableHeader>
            <TableRow>
              <TableHead>Layer</TableHead>
              <TableHead>Schema</TableHead>
              <TableHead className="text-end">Tables</TableHead>
              <TableHead className="text-end">Columns</TableHead>
              <TableHead className="text-end">Mapped</TableHead>
              <TableHead className="text-end">Naming issues</TableHead>
              <TableHead className="text-end">Checks score</TableHead>
              <TableHead><span className="sr-only">Open</span></TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {layers.map(({ layer, tables, mapped }) => {
              const name = AREA_NAMES[layer];
              const item = layerScore(score.data, layer);
              return (
                <TableRow key={layer} onClick={() => onOpen(layer)} className="cursor-pointer">
                  <TableCell>{name}</TableCell>
                  <TableCell className={monoClasses}>{schemas?.[layer] ?? "-"}</TableCell>
                  <TableCell className="text-end">{tables ? countText(tables.length) : "-"}</TableCell>
                  <TableCell className="text-end">{tables ? countText(tables.reduce((sum, table) => sum + table.column_count, 0)) : "-"}</TableCell>
                  <TableCell className="text-end">
                    {layer === "staging" ? <span className="text-muted-foreground">1:1</span> : mapped ? `${Math.round(mapped.percent)}%` : "-"}
                  </TableCell>
                  <TableCell className="text-end">{tables ? countText(tables.filter((table) => table.naming_violation_count > 0).length) : "-"}</TableCell>
                  <TableCell className="text-end">
                    <SummaryLink
                      to={to(`${layer}/checks`, `${name} Checks`)}
                      aria-label={`Open ${name} Checks`}
                      className="inline-flex items-center gap-1.5 hover:text-primary hover:underline"
                    >
                      {item?.score == null ? "-" : <>{Math.floor(item.score)} <Grade grade={item.grade} /></>}
                    </SummaryLink>
                  </TableCell>
                  <TableCell className="text-end">
                    <SummaryLink to={to(layer, "Open")} aria-label={`Open ${name}`} />
                  </TableCell>
                </TableRow>
              );
            })}
          </TableBody>
        </SummaryTable>
      </Section>
      <NeedsAttention
        items={warehouseAttention(failed, latestReview, (folder) => onOpen(folder.slice(3)))}
        pending={score.isPending || reviews.isPending}
      />
      <Section id="setup-title" title="Setup">
        <dl className="grid grid-cols-3 gap-x-6 gap-y-3 rounded-pill border border-border p-4 text-sm [&>div]:flex [&>div]:min-w-0 [&>div]:flex-col [&>div]:gap-0.5 [&_dd]:break-words [&_dt]:text-muted-foreground">
          <div><dt>Platform</dt><dd>{dw?.target_platform ? PLATFORM_LABELS[dw.target_platform] : "-"}</dd></div>
          <div><dt>Schemas</dt><dd>{schemas ? <Mono values={[schemas.staging, schemas.core, schemas.mart]} /> : "-"}</dd></div>
          <div>
            <dt>Prefixes</dt>
            <dd>{naming ? <Mono values={[naming.dimension_prefix, naming.fact_prefix, naming.bridge_prefix]} /> : "-"}</dd>
          </div>
          <div>
            <dt>Audit columns</dt>
            <dd>{naming ? <Mono values={[naming.load_ts_column, naming.source_system_column, naming.created_ts_column]} /> : "-"}</dd>
          </div>
          <div><dt>Case</dt><dd>{naming?.case_style ?? "-"}</dd></div>
          <div>
            <dt>Date dimension</dt>
            <dd className="tabular-nums">{dates ? `${dates.start_year} to ${dates.end_year}, weekend ${listDays(dates.weekend_days)}` : "-"}</dd>
          </div>
        </dl>
      </Section>
    </section>
  );
}
