"use client";

import { Layers, Plug } from "lucide-react";
import { Fragment } from "react";

import { useDataWarehouse } from "../api/dataWarehouse";
import { useKpiList } from "../api/kpis";
import { useSourceSystems } from "../api/systems";
import { allows, type Workspace } from "../api/workspaces";
import { TableBody, TableCell, TableHead, TableHeader, TableRow } from "../components/ui/table";
import { ErrorText, monoClasses } from "./parts";
import { ReviewCount, SourceSummaries, sourceAttention, toReview } from "./sourceSummaryParts";
import {
  AREA_NAMES, AiReviewCard, Big, ChecksCard, Grade, LAYERS, NeedsAttention, NumberCard,
  Section, SummaryGrid, SummaryLink, SummaryTable, SummaryTitle, acceptedKpis,
  checksFolder, countText, layerScore, summaryNoteClasses, warehouseAttention,
} from "./summaryParts";
import { useWarehouseSummary } from "./warehouseSummaryData";

interface OverviewProps {
  workspace: Workspace;
  onOpen: (folder: string, tab?: string) => void;
}

export function WorkspaceOverviewPanel(props: OverviewProps) {
  const warehouse = useDataWarehouse(props.workspace.id);
  return warehouse.data?.set_up
    ? <ConfiguredOverview {...props} />
    : <Overview {...props} warehousePending={warehouse.isPending} warehouseError={warehouse.error} />;
}

function ConfiguredOverview(props: OverviewProps) {
  // Scores, coverage and reviews become available when the warehouse is set up.
  const data = useWarehouseSummary(props.workspace.id);
  return <Overview {...props} data={data} />;
}

function Overview({ workspace, onOpen, data, warehousePending, warehouseError }: OverviewProps & {
  data?: ReturnType<typeof useWarehouseSummary>;
  warehousePending?: boolean;
  warehouseError?: Error | null;
}) {
  const systems = useSourceSystems(workspace.id);
  const kpis = useKpiList(
    workspace.id,
    { systemId: null, workspaceWide: true },
    allows(workspace, "kpi.view_review") ? "all" : "catalog",
  );
  const list = systems.data ?? [];
  const score = data?.score.data;
  const failed = score?.failed_checks ?? [];
  const review = data?.reviews.data?.items[0];
  const to = (folder: string, label: string) => ({ folder, label, onOpen: () => onOpen(folder) });
  const layers = LAYERS.map((layer) => ({
    layer,
    result: data?.layers.find((item) => item.layer === layer),
    score: layerScore(score, layer),
  }));
  const total = layers.every(({ result }) => result?.tables)
    ? layers.reduce((sum, { result }) => sum + (result?.tables?.length ?? 0), 0)
    : undefined;

  return (
    <section aria-labelledby="folder-title" className="flex flex-col gap-6">
      <SummaryTitle
        title="Overview"
        description="Where this Workspace stands: its Source Systems, its Data Warehouse and what needs attention."
      />
      <SummaryGrid>
        <NumberCard title="Source Systems" icon={Plug} to={to("systems", "Systems")}>
          <Big value={systems.data ? list.length : "—"} unit="Source Systems" />
          {list.length > 0 && (
            <span className={summaryNoteClasses}>
              {list.map((system, index) => (
                <Fragment key={system.id}>
                  {index > 0 && " · "}<span className={monoClasses}>{system.code}</span>
                </Fragment>
              ))}
            </span>
          )}
        </NumberCard>
        <NumberCard title="Data Warehouse" icon={Layers} to={to("dw", "Data Warehouse")}>
          {data ? (
            <>
              <Big value={total ?? "—"} unit="tables" />
              <span className={summaryNoteClasses}>
                {layers.map(({ layer, result }) =>
                  `${result?.tables ? countText(result.tables.length) : "—"} ${AREA_NAMES[layer]}`,
                ).join(" · ")}
                {" · "}{kpis.data ? countText(acceptedKpis(kpis.data)) : "—"} KPIs
              </span>
            </>
          ) : <span className={summaryNoteClasses}>{warehousePending || warehouseError ? "—" : "Not set up"}</span>}
        </NumberCard>
        <ChecksCard to={to("dw", "Checks")} score={score} failed={failed} />
        <AiReviewCard
          to={to(data ? "dw/ai-review" : "dw", "AI review")}
          review={review}
          pending={warehousePending || data?.reviews.isPending}
          error={Boolean(warehouseError) || data?.reviews.isError}
        />
      </SummaryGrid>
      {warehouseError && <ErrorText>Could not load the Data Warehouse: {warehouseError.message}</ErrorText>}
      {data?.tablesError && <ErrorText>Could not load the Layers: {data.tablesError.message}</ErrorText>}
      <SourceSummaries workspaceId={workspace.id} systems={list}>
        {(summaries) => (
          <>
            <div className="grid grid-cols-2 gap-4">
              <Section id="overview-systems" title="Source Systems" action={<SummaryLink to={to("systems", "All Systems")} />}>
                {systems.isError && !systems.data ? (
                  <ErrorText>Could not load the Source Systems: {systems.error.message}</ErrorText>
                ) : (
                  <SummaryTable labelledBy="overview-systems">
                    <TableHeader>
                      <TableRow>
                        <TableHead>Source System</TableHead>
                        <TableHead className="text-end">Tables</TableHead>
                        <TableHead className="text-end">Profiled</TableHead>
                        <TableHead className="text-end">To review</TableHead>
                        <TableHead><span className="sr-only">Open</span></TableHead>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {list.map((system, index) => {
                        const summary = summaries[index]?.summary;
                        const snapshot = summary?.has_snapshot ? summary : undefined;
                        return (
                          <TableRow key={system.id}>
                            <TableCell>
                              {system.name} <span className={`${monoClasses} text-muted-foreground`}>{system.code}</span>
                            </TableCell>
                            <TableCell className="text-end">{snapshot ? countText(snapshot.table_count) : "—"}</TableCell>
                            <TableCell className="text-end">{snapshot ? `${snapshot.profiled_pct}%` : "—"}</TableCell>
                            <TableCell className="text-end">{snapshot ? <ReviewCount count={toReview(snapshot)} /> : "—"}</TableCell>
                            <TableCell className="text-end">
                              <SummaryLink to={to(`systems/${system.id}`, "Open")} aria-label={`Open ${system.name}`} />
                            </TableCell>
                          </TableRow>
                        );
                      })}
                      {list.length === 0 && (
                        <TableRow><TableCell colSpan={5} className="text-muted-foreground">
                          {systems.isPending ? "Loading…" : "No Source Systems yet."}
                        </TableCell></TableRow>
                      )}
                    </TableBody>
                  </SummaryTable>
                )}
              </Section>
              <Section id="overview-layers" title="Layers" action={<SummaryLink to={to("dw", "Data Warehouse")} />}>
                <SummaryTable labelledBy="overview-layers">
                  <TableHeader>
                    <TableRow>
                      <TableHead>Layer</TableHead>
                      <TableHead className="text-end">Tables</TableHead>
                      <TableHead className="text-end">Mapped</TableHead>
                      <TableHead className="text-end">Checks score</TableHead>
                      <TableHead><span className="sr-only">Open</span></TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {layers.map(({ layer, result, score }) => {
                      const name = AREA_NAMES[layer];
                      return (
                        <TableRow key={layer}>
                          <TableCell>{name}</TableCell>
                          <TableCell className="text-end">{result?.tables ? countText(result.tables.length) : "—"}</TableCell>
                          <TableCell className="text-end">
                            {layer === "staging" ? <span className="text-muted-foreground">1:1</span> : result?.mapped ? `${Math.round(result.mapped.percent)}%` : "—"}
                          </TableCell>
                          <TableCell className="text-end">
                            {score?.score == null ? "—" : (
                              <SummaryLink
                                to={to(checksFolder(layer), "Checks")}
                                aria-label={`Open ${name} Checks`}
                                className="inline-flex items-center gap-1.5 hover:text-primary hover:underline"
                              >
                                {Math.floor(score.score)} <Grade grade={score.grade} />
                              </SummaryLink>
                            )}
                          </TableCell>
                          <TableCell className="text-end">
                            <SummaryLink to={to(data ? `dw/${layer}` : "dw", "Open")} aria-label={`Open ${name}`} />
                          </TableCell>
                        </TableRow>
                      );
                    })}
                  </TableBody>
                </SummaryTable>
              </Section>
            </div>
            <NeedsAttention
              items={[
                ...warehouseAttention(failed, review, onOpen),
                ...list.flatMap((system, index) => sourceAttention(system, summaries[index]?.summary, onOpen, "workspace")),
              ]}
              all={failed.length ? to("dw", "All failed checks") : undefined}
              pending={systems.isPending || summaries.some(({ summary, error }) => !summary && !error) || data?.score.isPending || data?.reviews.isPending}
            />
          </>
        )}
      </SourceSummaries>
    </section>
  );
}
