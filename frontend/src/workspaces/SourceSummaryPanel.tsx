"use client";

import { ArrowRight, Database, FileText, Plug, Table2, Waves } from "lucide-react";
import { useRef, useState, type MouseEvent } from "react";

import { useConnection } from "../api/connections";
import { useAreaFiles } from "../api/files";
import { useKpiList } from "../api/kpis";
import { useImportStatus } from "../api/profiling";
import { useSourceSummary } from "../api/sourceSummary";
import type { SourceSystem } from "../api/systems";
import { allows, type Workspace } from "../api/workspaces";
import { Button, buttonVariants } from "../components/ui/button";
import { TableBody, TableCell, TableHead, TableHeader, TableRow } from "../components/ui/table";
import { Loading } from "../shell/Loading";
import { ConnectionPanel, ConnectionRow } from "./ConnectionPanel";
import { ErrorText, monoClasses } from "./parts";
import { SystemActions } from "./SourceSystemPanels";
import { CURRENT_RELATIONSHIPS, PII, PROFILING, ReviewCount, SOURCE_SCHEMA, sourceAttention, sourceDestination } from "./sourceSummaryParts";
import {
  Bar, Big, KpiCard, NeedsAttention, NumberCard, Section, SplitBar, SummaryGrid,
  SummaryLink, SummaryTable, SummaryTitle, countText, summaryNoteClasses,
} from "./summaryParts";

/** A Source System's details and analysis counts, with links to the folders that show the work. */
export function SourceSummaryPanel({
  workspace,
  system,
  connectionLinked,
  onCloseConnection,
  reload,
  onOpen,
}: {
  workspace: Workspace;
  system: SourceSystem;
  connectionLinked: boolean;
  onCloseConnection: () => void;
  reload: () => void;
  onOpen: (folder: string, tab?: string) => void;
}) {
  const summary = useSourceSummary(workspace.id, system.id);
  const files = useAreaFiles(workspace.id, { systemId: system.id });
  const data = summary.data;
  const to = (page: Parameters<typeof sourceDestination>[1]) => sourceDestination(system, page, onOpen);
  const count = files.data?.length;
  const canAct = allows(workspace, "source_system.edit") || allows(workspace, "objects.delete");
  const canViewConnection = allows(workspace, "connection.view");
  const canImport = allows(workspace, "source_system.extract");
  const canOpenConnection = canViewConnection || canImport;
  const connection = useConnection(workspace.id, system.id, canViewConnection);
  const importStatus = useImportStatus(workspace.id, system.id);
  const saved = canViewConnection ? connection.data : null;
  const method = saved || importStatus.data?.has_connection
    ? "connection"
    : importStatus.data?.imported
      ? "import"
      : null;
  const [connectionOpen, setConnectionOpen] = useState(false);
  const connectionOpener = useRef<HTMLButtonElement>(null);

  function openConnection(event: MouseEvent<HTMLButtonElement>) {
    connectionOpener.current = event.currentTarget;
    setConnectionOpen(true);
  }

  return (
    <section aria-labelledby="folder-title" className="flex flex-col gap-6">
      <SummaryTitle
        title={<><span>{system.name}</span><span className={`${monoClasses} font-normal text-muted-foreground`}>{system.code}</span></>}
        description={system.description}
        actions={canAct && <SystemActions workspace={workspace} system={system} reload={reload} />}
      />
      <dl className="-mt-2 flex flex-wrap gap-x-8 gap-y-1 text-sm [&>div]:flex [&>div]:gap-2 [&_dt]:text-muted-foreground">
        <div><dt>Business owner</dt><dd>{system.business_owner || "—"}</dd></div>
        <div><dt>Technical owner</dt><dd>{system.technical_owner || "—"}</dd></div>
      </dl>
      <ConnectionRow
        method={method}
        saved={saved}
        onOpen={canOpenConnection ? openConnection : undefined}
      />
      <ConnectionPanel
        workspace={workspace}
        system={system}
        connection={connection}
        hasConnection={importStatus.data?.has_connection}
        method={method}
        open={connectionOpen || connectionLinked}
        onClose={() => {
          setConnectionOpen(false);
          onCloseConnection();
        }}
        restoreFocus={() => {
          connectionOpener.current?.focus();
          connectionOpener.current = null;
        }}
      />
      <div role="region" aria-label="Source summary" className="flex flex-col gap-6">
        {summary.isPending && <Loading className="p-0" />}
        {summary.isError && <ErrorText>Could not load the source summary: {summary.error.message}</ErrorText>}
        {data?.has_snapshot ? (
          <>
            <SummaryGrid>
              <NumberCard title="Tables" icon={Table2} to={to(SOURCE_SCHEMA)}>
                <Big value={data.table_count} unit="tables and views" />
                <Bar percent={data.documented_pct} />
                <span className={summaryNoteClasses}>{countText(data.documented_tables)} of {countText(data.table_count)} documented</span>
              </NumberCard>
              <NumberCard title="Profiled" icon={Waves} to={to(PROFILING)}>
                <Big value={`${data.profiled_pct}%`} />
                <Bar percent={data.profiled_pct} />
                <span className={summaryNoteClasses}>{countText(data.profiled_tables)} of {countText(data.table_count)} tables</span>
              </NumberCard>
              <NumberCard title="Documents" icon={FileText} to={to({ slug: "documents", label: "Documents" })}>
                <Big value={count ?? "—"} unit={count === 1 ? "document" : "documents"} />
                <span className={summaryNoteClasses}>Specs and data dictionaries</span>
              </NumberCard>
              <SourceKpiCard workspace={workspace} systemId={system.id} to={to({ slug: "kpis", label: "KPIs" })} />
            </SummaryGrid>
            <Section
              id="findings-title"
              title="Findings"
              action={
                <span className="flex gap-3 text-xs text-subtle-foreground">
                  <span className="inline-flex items-center gap-1.5"><span aria-hidden className="size-2 rounded-sm bg-success" />Reviewed</span>
                  <span className="inline-flex items-center gap-1.5"><span aria-hidden className="size-2 rounded-sm bg-warning" />To review</span>
                </span>
              }
            >
              <SummaryTable labelledBy="findings-title">
                <TableHeader>
                  <TableRow>
                    <TableHead>Finding</TableHead>
                    <TableHead className="text-end">Found</TableHead>
                    <TableHead className="text-end">Reviewed</TableHead>
                    <TableHead className="text-end">To review</TableHead>
                    <TableHead className="w-1/3"><span className="sr-only">Review progress</span></TableHead>
                    <TableHead><span className="sr-only">Open</span></TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {[
                    { name: "Relationships", found: data.relationships_found, pending: data.relationships_to_review, to: to(CURRENT_RELATIONSHIPS) },
                    { name: "PII", found: data.pii_found, pending: data.pii_to_review, to: to(PII) },
                  ].map((row) => {
                    const reviewed = row.found - row.pending;
                    return (
                      <TableRow key={row.name}>
                        <TableCell>{row.name}</TableCell>
                        <TableCell className="text-end">{countText(row.found)}</TableCell>
                        <TableCell className="text-end">{countText(reviewed)}</TableCell>
                        <TableCell className="text-end"><ReviewCount count={row.pending} /></TableCell>
                        <TableCell><SplitBar reviewed={reviewed} toReview={row.pending} /></TableCell>
                        <TableCell className="text-end">
                          <SummaryLink to={row.to}>{row.to.label}</SummaryLink>
                        </TableCell>
                      </TableRow>
                    );
                  })}
                </TableBody>
              </SummaryTable>
            </Section>
            <NeedsAttention items={sourceAttention(system, data, onOpen, "system")} />
          </>
        ) : data && (
          <div className="flex flex-col items-center gap-3 rounded-pill border border-dashed border-border-strong px-6 py-10 text-center">
            <span className="grid size-10 place-items-center rounded-pill bg-muted text-muted-foreground">
              <Database className="size-5" aria-hidden />
            </span>
            <h3 className="text-base font-medium text-foreground">No snapshot yet</h3>
            <p className="max-w-prose text-sm text-muted-foreground">
              Extract the schema or import one to see this system&apos;s numbers.
            </p>
            <div className="flex flex-wrap justify-center gap-2">
              {canOpenConnection && (
                <Button type="button" aria-haspopup="dialog" onClick={openConnection}>
                  <Plug aria-hidden /> Set up connection
                </Button>
              )}
              {(!canOpenConnection || method) && (
                <SummaryLink to={to(SOURCE_SCHEMA)} className={buttonVariants()}>
                  Go to Source Schema <ArrowRight aria-hidden />
                </SummaryLink>
              )}
            </div>
          </div>
        )}
      </div>
    </section>
  );
}

function SourceKpiCard({ workspace, systemId, to }: {
  workspace: Workspace;
  systemId: string;
  to: ReturnType<typeof sourceDestination>;
}) {
  const { data } = useKpiList(
    workspace.id,
    { systemId },
    allows(workspace, "kpi.view_review") ? "all" : "catalog",
  );
  return <KpiCard to={to} data={data} />;
}
