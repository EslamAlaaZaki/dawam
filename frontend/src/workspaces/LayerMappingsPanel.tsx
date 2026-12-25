"use client";

import { AI_OFF_REASON, AiButton, AiOffTooltip, useWorkspaceAiOff } from "./WorkspaceAiControls";
import {
  CalendarDays,
  ChevronDown,
  ExternalLink,
  Folder,
  Loader2,
  MoreHorizontal,
  Pencil,
  RefreshCw,
  Route,
  Table2,
  X,
} from "lucide-react";
import { useSearchParams } from "next/navigation";
import { useEffect, useId, useState, type ReactNode } from "react";

import { ApiError } from "../api/client";
import { useTablesWithColumn } from "../api/dwDiagram";
import { useDwTable, useDwTables, type DwTableSummary } from "../api/dwModel";
import {
  isDrafting,
  useMappingDraft,
  useMappingSuggestions,
  useStartMappingDraft,
  type MappingDraftJob,
} from "../api/mappingDrafts";
import {
  MAPPING_TYPE_LABELS,
  TABLE_LEVEL_MAPPING_TYPES,
  layerMappingSheetUrl,
  useCoverage,
  useSaveBranchColumnMapping,
  useSaveColumnMapping,
  useTableMapping,
  useUpdateBranch,
  useValidation,
  type ColumnMapping,
  type MappingBranch,
  type MappingType,
  type SaveColumnMappingRequest,
  type TableMapping,
} from "../api/mappings";
import { piiMarkLabel, usePiiMarks } from "../api/piiView";
import { allows, type Workspace } from "../api/workspaces";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "../components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "../components/ui/dropdown-menu";
import { toast } from "../components/ui/sonner";
import { Textarea } from "../components/ui/textarea";
import { Tabs, TabsList, TabsTrigger } from "../components/ui/tabs";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "../components/ui/tooltip";
import { typeText } from "../lib/typeText";
import { cn } from "../lib/utils";
import { Loading } from "../shell/Loading";
import {
  ExportSheetMenu,
  LayerStrip,
  MappingsExplorer,
  PiiIcon,
  StateDot,
} from "./mappingParts";
import {
  MappingSuggestedTab,
  MappingSuggestedTools,
  type MappingSuggestedFilter,
} from "./MappingSuggestedTab";
import { TreeGroup, TreeLeaf } from "./SchemaBrowser";
import { BranchesTip, FromTip, KeysTip, MappingTip, RuleTip } from "./mappingTips";
import { EmptyState, ErrorText, h3Classes, monoClasses } from "./parts";

type Layer = "core" | "mart";

interface Counts {
  total: number;
  covered: number;
  percent: number;
}

const COPY: Record<Layer, { name: string; title: string }> = {
  core: {
    name: "Core",
    title: "Core mappings",
  },
  mart: {
    name: "Mart",
    title: "Mart mappings",
  },
};

const KIND_PLURALS: Record<string, string> = {
  fact: "Facts",
  dimension: "Dimensions",
  bridge: "Bridges",
  aggregate: "Aggregates",
  generated: "Generated",
  other: "Other",
};

const DOTS = {
  full: { label: "Fully mapped", className: "bg-success" },
  partial: { label: "Partly mapped", className: "bg-warning" },
  generated: { label: "Generated", className: "bg-border-strong" },
};

const KIND_LABELS: Record<string, string> = {
  fact: "Fact",
  dimension: "Dimension",
  bridge: "Bridge",
  generated: "Generated",
  other: "Other",
};

/** The mapping type pill's wording; the editor's select uses the longer labels. */
const STATE_LABELS: Record<MappingType, string> = {
  ...MAPPING_TYPE_LABELS,
  lookup: "Lookup",
  system: "System",
  not_in_branch: "Not in branch",
};

const time = (iso: string) =>
  new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

/** A table run's tables are `layer.name`; the page shows the bare name. */
const bare = (name: string) => name.slice(name.indexOf(".") + 1);

/**
 * The Core or Mart Layer's Mappings page: the Layer's coverage, its tables, and each
 * table's column mappings, which editors and owners edit in place. Draft {Layer} mappings
 * (and Redraft mappings of one table) runs the AI as a background job whose suggestions wait
 * in the Suggested tab. `initialTableId` preselects a table (the Model page links here with
 * one).
 */
export function LayerMappingsPanel({
  workspace,
  layer,
  initialTableId,
  onOpenModel,
}: {
  workspace: Workspace;
  layer: Layer;
  initialTableId?: string | null;
  /** Opens the Layer's Model page with this table selected. */
  onOpenModel?: (tableId: string) => void;
}) {
  const params = useSearchParams();
  const tables = useDwTables(workspace.id, layer);
  const coverage = useCoverage(workspace.id);
  const validation = useValidation(workspace.id);
  const editable = allows(workspace, "dw_schema.edit");
  const active = workspace.status === "active";
  const draft = useMappingDraft(workspace.id, layer, editable);
  const suggestions = useMappingSuggestions(workspace.id, layer, editable);
  const start = useStartMappingDraft(workspace.id, layer);
  const blocked = draft.data?.blocked ?? null;
  const aiOff = useWorkspaceAiOff(workspace.id, blocked === "no_model");
  const [chosen, setChosen] = useState<string | null>(initialTableId ?? null);
  // A link from the Checks page also opens one column of that table.
  const linkedColumn =
    initialTableId && params.get("table") === initialTableId
      ? params.get("column")
      : null;
  const [search, setSearch] = useState("");
  const withColumn = useTablesWithColumn(
    workspace.id,
    tables.data ?? [],
    search.trim().toLowerCase(),
  );
  const [leftLink, setLeftLink] = useState(false);
  const [closed, setClosed] = useState<Set<string>>(new Set());
  const [tab, setTab] = useState<"mappings" | "suggested">(
    params.get("tab") === "suggested" && editable ? "suggested" : "mappings",
  );
  const [suggestedSearch, setSuggestedSearch] = useState("");
  const [filter, setFilter] = useState<MappingSuggestedFilter>("all");
  const [confirming, setConfirming] = useState<{
    tableIds?: string[];
    tableName?: string;
    waiting: number;
  } | null>(null);
  const copy = COPY[layer];

  const job = draft.data?.job ?? null;
  const running = isDrafting(job);
  const pending = suggestions.data ?? [];

  // When a run seen running here ends, its suggestions and the coverage are fetched again.
  const [watched, setWatched] = useState<string | null>(null);
  const [hidden, setHidden] = useState<string | null>(null);
  if (job && running && watched !== job.job_id) {
    setWatched(job.job_id);
  }
  const endedId =
    job && !running && job.job_id === watched ? job.job_id : undefined;
  const refetchSuggestions = suggestions.refetch;
  const refetchCoverage = coverage.refetch;
  useEffect(() => {
    if (endedId !== undefined) {
      void refetchSuggestions();
      void refetchCoverage();
    }
    // Once per ended run.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [endedId]);

  const startRun = (tableIds?: string[]) => {
    start.mutate(tableIds, {
      onSuccess: (started) => setWatched(started.job_id),
      onError: (error) =>
        toast.error(
          error instanceof ApiError && error.code === "mapping_draft_running"
            ? `A ${copy.name} run is already going.`
            : `Could not start: ${error.message}`,
        ),
    });
  };

  const why = aiOff ? AI_OFF_REASON : running
    ? `A ${copy.name} run is already going.`
    : blocked === "no_tables"
      ? `Not available yet. Generate and accept the ${copy.name} layer first.`
        : blocked === "not_set_up"
          ? "Not available yet. Set up the Data Warehouse first."
          : !active
            ? "This Workspace is archived."
            : null;

  /** Start a run (of `tableIds`, or of the whole Layer), after a confirmation when
   * suggestions of its scope still wait. */
  const requestRun = (tableIds?: string[], tableName?: string) => {
    if (why !== null) {
      return;
    }
    const waiting = tableIds
      ? pending.filter((s) => s.table_id && tableIds.includes(s.table_id)).length
      : pending.length;
    if (waiting > 0) {
      setConfirming({ tableIds, tableName, waiting });
    } else {
      startRun(tableIds);
    }
  };

  const layerCoverage = coverage.data?.layers.find((l) => l.layer === layer);
  const unmappedIds =
    layerCoverage?.tables
      .filter((t) => t.coverage.covered < t.coverage.total)
      .map((t) => t.table_id) ?? [];
  const choices = [
    {
      label: "All tables",
      help: "Drafts every table of the Layer.",
      count: tables.data?.length ?? null,
      ids: undefined,
    },
    {
      label: "Tables with unmapped columns",
      help: "Drafts only the tables that still have unmapped columns.",
      count: layerCoverage ? unmappedIds.length : null,
      ids: unmappedIds,
    },
  ];

  const draftButton = editable && (
    <span className="inline-flex">
      <Tooltip>
        <TooltipTrigger asChild>
        <span className="inline-flex rounded-md focus-visible:ring-2 focus-visible:ring-primary" tabIndex={aiOff ? 0 : undefined}>
          <Button
            type="button"
            variant="primary"
            aria-disabled={why !== null || undefined}
            className={cn(
              "rounded-r-none",
              why !== null && "cursor-not-allowed opacity-50",
            )}
            disabled={aiOff || start.isPending}
            onClick={() => requestRun()}
          >
            {running || start.isPending ? (
              <Loader2 aria-hidden className="motion-safe:animate-spin" />
            ) : (
              <Route aria-hidden />
            )}
            Draft {copy.name} mappings
          </Button>
        </span>
        </TooltipTrigger>
        {why && (
          <TooltipContent className="border border-border bg-surface-raised p-3 leading-normal text-foreground shadow-overlay">
            {why}
          </TooltipContent>
        )}
      </Tooltip>
      <DropdownMenu>
        <AiOffTooltip off={aiOff}>
          <DropdownMenuTrigger asChild>
          <Button
            type="button"
            variant="primary"
            className="rounded-l-none border-l-0 px-2"
            aria-label="Draft options"
            disabled={why !== null || start.isPending}
          >
            <ChevronDown aria-hidden />
          </Button>
        </DropdownMenuTrigger>
        </AiOffTooltip>
        <DropdownMenuContent align="end" className="w-80">
          {choices.map(({ label, help, count, ids }) => (
            <DropdownMenuItem
              key={label}
              className="flex-col items-start gap-0.5"
              disabled={ids !== undefined && (count ?? 0) === 0}
              onSelect={() => requestRun(ids)}
            >
              <span className="flex w-full justify-between gap-2">
                <span className="font-medium">{label}</span>
                {count !== null && (
                  <span className="text-subtle-foreground tabular-nums">
                    {count}
                  </span>
                )}
              </span>
              <span className="text-xs text-muted-foreground">{help}</span>
            </DropdownMenuItem>
          ))}
        </DropdownMenuContent>
      </DropdownMenu>
    </span>
  );
  const lastRun =
    job?.status === "succeeded" && job.finished_at ? job.finished_at : null;
  const lastTable =
    job?.status === "succeeded" && job.tables?.length === 1 && job.tables[0]
      ? bare(job.tables[0])
      : null;

  const total = layerCoverage?.coverage;
  const full =
    total !== undefined && total.total > 0 && total.covered === total.total;

  const head = (
    <header className="flex flex-col gap-3 border-b border-border pb-5 sm:flex-row sm:items-start">
      <div className="flex min-w-0 flex-1 flex-col gap-2">
        <h3
          id="folder-title"
          className={cn(
            h3Classes,
            "flex flex-wrap items-center gap-x-2 gap-y-1",
          )}
        >
          {copy.title}
          {total && (
            <Badge variant={full ? "success" : "warning"} dot>
              {full ? "Fully mapped" : "In progress"}
            </Badge>
          )}
        </h3>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <LayerStrip
          active={layer === "core" ? ["Staging", "Core"] : ["Core", "Mart"]}
        />
        <ExportSheetMenu
          url={(format) => layerMappingSheetUrl(workspace.id, layer, format)}
        />
        {draftButton}
      </div>
    </header>
  );

  if (tables.isPending) {
    return <Loading />;
  }
  if (tables.isError) {
    return (
      <section aria-labelledby="folder-title" className="flex flex-col gap-5">
        {head}
        <ErrorText>Could not load the tables: {tables.error.message}</ErrorText>
      </section>
    );
  }
  const list = tables.data;
  const byTable = new Map(
    layerCoverage?.tables.map((t) => [t.table_id, t.coverage]),
  );
  const fullyMapped = layerCoverage?.tables.filter(
    (t) => t.coverage.total > 0 && t.coverage.covered === t.coverage.total,
  ).length;
  // As in the prototype, the Layer card counts every column: system columns are DAWAM's,
  // so always covered, on top of the mappable ones the API counts.
  const system = total?.system ?? 0;
  const allColumns = (total?.total ?? 0) + system;
  const allCovered = (total?.covered ?? 0) + system;
  const segments = [
    { label: "mapped", count: total?.covered ?? 0, className: "bg-success" },
    { label: "system", count: system, className: "bg-subtle-foreground" },
    {
      label: "unmapped",
      count: (total?.total ?? 0) - (total?.covered ?? 0),
      className: "bg-warning",
    },
  ];
  const multiSystem =
    layerCoverage?.tables.filter((t) => t.branch_count >= 2).length ?? 0;
  const aggregates = list.filter((t) => t.is_aggregate).length;
  const typeWarnings = validation.data?.problems.filter(
    (p) => p.layer === layer && TYPE_WARNINGS.has(p.code),
  ).length;

  const needle = search.trim().toLowerCase();
  const searching = needle !== "";
  const shown = list.filter(
    (t) => t.name.toLowerCase().includes(needle) || withColumn.has(t.id),
  );
  // The chosen table, or the first one the search leaves.
  const selected = shown.find((t) => t.id === chosen) ?? shown[0] ?? null;
  // The Checks link's `column` opens a row once: leaving its table ends it.
  if (selected && !leftLink && selected.id !== initialTableId) {
    setLeftLink(true);
  }
  const groups: [string, DwTableSummary[]][] = [];
  for (const table of shown) {
    const group = groups.find(([kind]) => kind === table.kind);
    if (group) {
      group[1].push(table);
    } else {
      groups.push([table.kind, [table]]);
    }
  }
  const legend = [
    DOTS.full,
    DOTS.partial,
    ...(list.some((t) => t.kind === "generated") ? [DOTS.generated] : []),
  ];

  return (
    <section aria-labelledby="folder-title" className="flex flex-col gap-6">
      {head}
      {coverage.isError && (
        <ErrorText>
          Could not load the coverage: {coverage.error.message}
        </ErrorText>
      )}
      {total && (
        <section
          aria-label="Coverage"
          className={cn(
            "grid grid-cols-1 items-center gap-6 rounded-lg border border-border bg-surface-raised p-5 sm:grid-cols-2",
            editable
              ? "xl:grid-cols-[minmax(16rem,1.4fr)_repeat(4,minmax(8rem,1fr))]"
              : "xl:grid-cols-[minmax(16rem,1.4fr)_repeat(3,minmax(8.75rem,1fr))]",
          )}
        >
          <div className="flex flex-col gap-2.5 sm:col-span-2 xl:col-span-1">
            <span className="text-xs font-medium text-subtle-foreground">
              Layer coverage
            </span>
            <span className="text-3xl font-semibold tabular-nums">
              {allColumns > 0 ? Math.floor((100 * allCovered) / allColumns) : 0}
              %{" "}
              <span className="text-base font-normal text-muted-foreground">
                {allCovered} of {allColumns} columns
              </span>
            </span>
            <span
              aria-hidden
              className="flex h-2 gap-0.5 overflow-hidden rounded-sm"
            >
              {segments
                .filter(({ count }) => count > 0)
                .map(({ label, count, className }) => (
                  <span
                    key={label}
                    className={className}
                    style={{ flexGrow: count }}
                  />
                ))}
            </span>
            <ul className="flex flex-wrap gap-4 text-xs text-muted-foreground tabular-nums">
              {segments.map(({ label, count, className }) => (
                <li key={label} className="flex items-center gap-1.5">
                  <span
                    aria-hidden
                    className={cn("size-2 rounded-xs", className)}
                  />
                  {count} {label}
                </li>
              ))}
            </ul>
          </div>
          <Tile label={`${copy.name} tables`} value={list.length}>
            {fullyMapped ?? 0} fully mapped
          </Tile>
          {layer === "core" ? (
            <Tile label="Multi-system" value={multiSystem}>
              tables with 2+ branches
            </Tile>
          ) : (
            <Tile label="Aggregates" value={aggregates}>
              with GROUP BY
            </Tile>
          )}
          <Tile
            label="Warnings"
            value={typeWarnings ?? "–"}
            className={typeWarnings ? "text-warning-strong" : undefined}
          >
            type may not fit
          </Tile>
          {editable && (
            <Tile
              label="Waiting in Suggested"
              value={pending.length}
              className={pending.length > 0 ? "text-warning-strong" : undefined}
            >
              {lastRun ? `from the run at ${time(lastRun)}` : "no run yet"}
            </Tile>
          )}
        </section>
      )}
      {running && job && (
        <RunningStrip job={job} layerName={copy.name} />
      )}
      {!running && job?.status === "succeeded" && job.outcome && hidden !== job.job_id && (
        <div
          role="status"
          aria-label="Last run"
          className="flex items-center gap-2.5 rounded-pill border border-border bg-surface-raised px-4 py-2.5 text-sm"
        >
          <Badge variant="success">Drafted</Badge>
          <span className="min-w-0 flex-1">
            {job.outcome}
            {(job.suggestions ?? 0) > 0 && " Nothing changes until you accept them."}
            {(job.skipped ?? 0) > 0 && " See Skipped in Suggested."}
          </span>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label="Hide the run's outcome"
            onClick={() => setHidden(job.job_id)}
          >
            <X aria-hidden />
          </Button>
        </div>
      )}
      {list.length > 0 && (
        <div className="flex flex-wrap items-end gap-3 border-b border-border">
          <Tabs
            value={tab}
            onValueChange={(value) => setTab(value as "mappings" | "suggested")}
          >
            <TabsList className="gap-5 border-b-0 px-0">
              <TabsTrigger
                value="mappings"
                className="flex items-center gap-1.5 text-sm"
              >
                Mappings
                <Count>{list.length}</Count>
              </TabsTrigger>
              {editable && (
                <TabsTrigger
                  value="suggested"
                  className="flex items-center gap-1.5 text-sm"
                >
                  Suggested
                  {pending.length > 0 && (
                    <span
                      aria-hidden
                      className="size-1.5 rounded-full bg-warning"
                    />
                  )}
                  <Count>{pending.length}</Count>
                </TabsTrigger>
              )}
            </TabsList>
          </Tabs>
          {tab === "suggested" && editable && (
            <div className="ms-auto flex flex-wrap items-center gap-2 pb-1.5">
              <MappingSuggestedTools
                suggestions={pending}
                filter={filter}
                onFilter={setFilter}
                search={suggestedSearch}
                onSearch={setSuggestedSearch}
              />
            </div>
          )}
        </div>
      )}
      {list.length > 0 && tab === "suggested" && editable ? (
        <MappingSuggestedTab
          workspaceId={workspace.id}
          layer={layer}
          suggestions={suggestions}
          filter={filter}
          search={suggestedSearch}
          lastRun={lastRun}
          lastTable={lastTable}
          canDecide={active}
          editable={editable}
        />
      ) : list.length === 0 ? (
        <EmptyState title={`No ${copy.name} tables yet`}>
          Model the Layer on the Model page. Its mappings show here once its
          tables exist.
        </EmptyState>
      ) : (
        <MappingsExplorer
          idPrefix={`${layer}-mappings`}
          placeholder="A table or column"
          treeLabel={`${copy.name} tables`}
          search={search}
          onSearch={setSearch}
          empty={shown.length === 0}
          legend={[
            ...legend,
            ...(pending.length > 0
              ? [{ label: "Suggestions waiting", className: "bg-warning" }]
              : []),
          ]}
          tree={groups.map(([kind, items]) => (
            <TreeGroup
              key={kind}
              label={KIND_PLURALS[kind] ?? `${kind}s`}
              icon={<Folder />}
              count={items.length}
              level={0}
              open={searching || !closed.has(kind)}
              onToggle={() =>
                setClosed((c) => {
                  const next = new Set(c);
                  if (!next.delete(kind)) {
                    next.add(kind);
                  }
                  return next;
                })
              }
            >
              {items.map((table) => (
                <TableLeaf
                  key={table.id}
                  table={table}
                  waiting={
                    pending.filter((s) => s.table_id === table.id).length
                  }
                  coverage={byTable.get(table.id)}
                  active={table.id === selected?.id}
                  onSelect={() => setChosen(table.id)}
                />
              ))}
            </TreeGroup>
          ))}
        >
          {!selected && (
            <EmptyState className="m-5" title="No table matches." />
          )}
          {selected && (
            <TableMappingView
              // Another table starts with no row open.
              key={selected.id}
              workspace={workspace}
              table={selected}
              covered={byTable.get(selected.id)}
              layerName={copy.name}
              initialColumnId={
                !leftLink && selected.id === initialTableId ? linkedColumn : null
              }
              waiting={pending.filter((s) => s.table_id === selected.id).length}
              canDraft={editable && why === null}
              aiOff={aiOff}
              onRedraft={() => requestRun([selected.id], selected.name)}
              onSeeSuggested={() => {
                setTab("suggested");
                setSuggestedSearch(selected.name);
                setFilter("all");
              }}
              onOpenModel={onOpenModel && (() => onOpenModel(selected.id))}
            />
          )}
        </MappingsExplorer>
      )}
      <Dialog
        open={confirming !== null}
        onOpenChange={(next) => !next && setConfirming(null)}
      >
        {confirming && (
          <DialogContent className="w-[min(520px,calc(100%-2rem))]">
            <DialogHeader>
              <DialogTitle>Draft the {copy.name} mappings again?</DialogTitle>
              <DialogDescription>
                {confirming.waiting === 1
                  ? "1 suggestion is"
                  : `${confirming.waiting} suggestions are`}{" "}
                still waiting
                {confirming.tableName && (
                  <>
                    {" "}
                    for{" "}
                    <span className={monoClasses}>{confirming.tableName}</span>
                  </>
                )}
                {!confirming.tableName && confirming.tableIds && (
                  <>
                    {" "}
                    for the {confirming.tableIds.length}{" "}
                    {confirming.tableIds.length === 1 ? "table" : "tables"} to
                    draft
                  </>
                )}
                . A new run replaces them with its own. Accepted mappings are
                not touched unless the run suggests a change.
              </DialogDescription>
            </DialogHeader>
            <DialogFooter>
              <DialogClose asChild>
                <Button type="button">Cancel</Button>
              </DialogClose>
              <AiButton
                off={aiOff}
                type="button"
                variant="primary"
                onClick={() => {
                  const tableIds = confirming.tableIds;
                  setConfirming(null);
                  startRun(tableIds);
                }}
              >
                Draft
              </AiButton>
            </DialogFooter>
          </DialogContent>
        )}
      </Dialog>
    </section>
  );
}

function Count({ children }: { children: ReactNode }) {
  return (
    <span className="rounded-md bg-muted px-1.5 text-xs font-normal text-subtle-foreground tabular-nums">
      {children}
    </span>
  );
}

/** A run going for the Layer: what it drafts, how far it is, and that nothing changes yet. */
function RunningStrip({
  job,
  layerName,
}: {
  job: MappingDraftJob;
  layerName: string;
}) {
  const tables = job.tables ?? [];
  return (
    <div
      role="status"
      aria-live="polite"
      className="flex items-start gap-2.5 rounded-pill border border-info bg-info-subtle px-4 py-3 text-sm"
    >
      <Loader2
        aria-hidden
        className="mt-0.5 size-4 shrink-0 text-info motion-safe:animate-spin"
      />
      <div className="min-w-0">
        <span className="font-medium text-foreground">
          Drafting{" "}
          {tables.length === 1 && tables[0] ? (
            <>
              the mappings of{" "}
              <span className={monoClasses}>{bare(tables[0])}</span>
            </>
          ) : tables.length > 1 ? (
            `${tables.length} tables' mappings`
          ) : (
            `the ${layerName} mappings`
          )}
          …
        </span>{" "}
        <span className="text-muted-foreground">
          {job.total != null && `${job.done ?? 0} of ${job.total} tables · `}
          started {time(job.created_at)}. You can leave this page; the job also
          shows in the jobs icon, and the bell tells you when it ends.
        </span>
        <div className="text-xs text-subtle-foreground">
          Nothing changes until you accept a suggestion.
        </div>
      </div>
    </div>
  );
}

/** Validation warnings that a value's data type may not fit its target column. */
const TYPE_WARNINGS = new Set([
  "may_truncate",
  "may_lose_precision",
  "may_fail_conversion",
  "nullable_into_required",
]);

/** One figure of the Coverage card, set off by a rule on wide screens. */
function Tile({
  label,
  value,
  className,
  children,
}: {
  label: string;
  value: ReactNode;
  className?: string;
  children: ReactNode;
}) {
  return (
    <div
      role="group"
      aria-label={label}
      className="flex flex-col gap-1 xl:border-s xl:border-border xl:ps-6"
    >
      <span className="text-xs font-medium text-subtle-foreground">
        {label}
      </span>
      <span className={cn("text-2xl font-semibold tabular-nums", className)}>
        {value}
      </span>
      <span className="text-sm text-subtle-foreground">{children}</span>
    </div>
  );
}

function TableLeaf({
  table,
  waiting,
  coverage,
  active,
  onSelect,
}: {
  table: DwTableSummary;
  waiting: number;
  coverage: Counts | undefined;
  active: boolean;
  onSelect: () => void;
}) {
  const generated = table.kind === "generated";
  const state = generated
    ? DOTS.generated
    : coverage
      ? coverage.percent >= 100
        ? DOTS.full
        : DOTS.partial
      : null;
  return (
    <TreeLeaf
      name={table.name}
      title={table.name}
      icon={<Table2 />}
      level={1}
      selected={active}
      onOpen={onSelect}
      after={
        <>
          {waiting > 0 && (
            <>
              <span
                className="text-xs text-warning-strong tabular-nums"
                title="Suggestions waiting"
              >
                {waiting}
              </span>
              <StateDot label="Suggestions waiting" className="bg-warning" />
            </>
          )}
          {!generated && coverage && (
            <span className="text-xs text-subtle-foreground tabular-nums">
              {Math.round(coverage.percent)}%
            </span>
          )}
          {state && (
            <StateDot label={state.label} className={state.className} />
          )}
        </>
      }
    />
  );
}

function TableMappingView({
  workspace,
  table,
  covered,
  layerName,
  initialColumnId,
  waiting,
  canDraft,
  aiOff,
  onRedraft,
  onSeeSuggested,
  onOpenModel,
}: {
  workspace: Workspace;
  table: DwTableSummary;
  covered: Counts | undefined;
  layerName: string;
  /** A column whose row opens with the table. */
  initialColumnId: string | null;
  /** This table's suggestions waiting in Suggested. */
  waiting: number;
  /** Whether a run may start now (an editor, nothing going). */
  canDraft: boolean;
  aiOff: boolean;
  onRedraft: () => void;
  onSeeSuggested: () => void;
  onOpenModel?: () => void;
}) {
  const generated = table.kind === "generated";
  const editable = allows(workspace, "dw_schema.edit");
  const menu = !generated && (editable || onOpenModel) && (
    <DropdownMenu modal={false}>
      <DropdownMenuTrigger asChild>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          aria-label="Table actions"
        >
          <MoreHorizontal aria-hidden />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="min-w-60">
        {editable && (
          <>
            {aiOff ? (
              <Tooltip>
                <TooltipTrigger asChild>
                  <DropdownMenuItem
                    aria-disabled
                    className="cursor-not-allowed opacity-60"
                    onSelect={(event) => event.preventDefault()}
                  >
                    <RefreshCw aria-hidden />
                    Redraft mappings
                  </DropdownMenuItem>
                </TooltipTrigger>
                <TooltipContent>{AI_OFF_REASON}</TooltipContent>
              </Tooltip>
            ) : <DropdownMenuItem disabled={!canDraft} onSelect={onRedraft}>
              <RefreshCw aria-hidden />
              Redraft mappings
            </DropdownMenuItem>}
            <p className="ps-8 pe-2 pb-1.5 text-xs leading-4 text-subtle-foreground">
              Drafts this table only. Its waiting suggestions are replaced;
              nothing changes until you accept.
            </p>
          </>
        )}
        {editable && onOpenModel && <DropdownMenuSeparator />}
        {onOpenModel && (
          <DropdownMenuItem onSelect={onOpenModel}>
            <ExternalLink aria-hidden />
            Open in Model
          </DropdownMenuItem>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
  const header = (extra?: ReactNode) => (
    <div className="flex flex-col gap-3 border-b border-border px-5 py-4">
      <div className="flex flex-wrap items-center gap-2.5">
        <h4 className={cn(monoClasses, "text-xl font-medium")}>{table.name}</h4>
        <Badge>{KIND_LABELS[table.kind] ?? table.kind}</Badge>
        {table.scd_type != null && <Badge>SCD {table.scd_type}</Badge>}
        {table.is_conformed && <Badge>Conformed</Badge>}
        {waiting > 0 && (
          <button
            type="button"
            className="cursor-pointer"
            onClick={onSeeSuggested}
          >
            <Badge variant="warning" dot>
              {waiting} suggested
            </Badge>
          </button>
        )}
        <span className="ms-auto flex items-center gap-2">
          {!generated && covered && (
            <span className="text-sm text-muted-foreground tabular-nums">
              {covered.covered} of {covered.total} columns covered
            </span>
          )}
          {menu}
        </span>
      </div>
      {extra}
    </div>
  );
  return (
    <section
      aria-label={`Mappings of ${table.name}`}
      className="flex min-w-0 flex-col"
    >
      {generated ? (
        <>
          {header()}
          <div className="flex flex-col items-center gap-2 px-5 py-10 text-center">
            <CalendarDays
              aria-hidden
              className="size-5 text-muted-foreground"
            />
            <p className="text-md font-medium">
              Generated table, no mapping needed
            </p>
            <p className="max-w-md text-sm text-muted-foreground">
              DAWAM generates this table, so its columns have no source to map.
            </p>
          </div>
        </>
      ) : (
        <MappedTable
          workspace={workspace}
          tableId={table.id}
          tableName={table.name}
          layerName={layerName}
          initialColumnId={initialColumnId}
          header={header}
        />
      )}
    </section>
  );
}

function MappedTable({
  workspace,
  tableId,
  tableName,
  layerName,
  initialColumnId,
  header,
}: {
  workspace: Workspace;
  tableId: string;
  tableName: string;
  layerName: string;
  initialColumnId: string | null;
  header: (extra?: ReactNode) => ReactNode;
}) {
  const mapping = useTableMapping(workspace.id, tableId);
  const columns = useDwTable(workspace.id, tableId);
  const marks = usePiiMarks(workspace.id);
  const editable = allows(workspace, "dw_schema.edit");
  const [openKey, setOpenKey] = useState<string | null>(initialColumnId);
  const [branchId, setBranchId] = useState<string | null>(null);

  if (mapping.isPending) {
    return (
      <>
        {header()}
        <Loading label="Loading mappings…" />
      </>
    );
  }
  if (mapping.isError) {
    return (
      <>
        {header()}
        <div className="p-5">
          <ErrorText>
            Could not load the mappings: {mapping.error.message}
          </ErrorText>
        </div>
      </>
    );
  }
  const m = mapping.data;
  const branch =
    m.branches.find((b) => b.id === branchId) ?? m.branches[0] ?? null;
  const details = new Map(columns.data?.columns.map((c) => [c.id, c]));

  return (
    <>
      {header(<Integration mapping={m} />)}
      {!branch && editable && (
        <p className="m-0 border-b border-border bg-surface px-5 py-4 text-sm text-muted-foreground">
          No branch yet. Press{" "}
          <span className="font-medium text-foreground">
            Draft {layerName} mappings
          </span>
          , or{" "}
          <span className="font-medium text-foreground">Redraft mappings</span>{" "}
          in this table&apos;s menu, and review the result in Suggested.
        </p>
      )}
      {branch && (
        <>
          <Tabs
            value={branch.id}
            onValueChange={(id) => {
              setBranchId(id);
              setOpenKey(null);
            }}
          >
            <div className="flex flex-wrap items-center gap-3 border-b border-border px-5">
              <span className="inline-flex items-center text-xs font-medium text-subtle-foreground">
                Branches
                <BranchesTip />
              </span>
              <TabsList aria-label="Branches" className="flex-wrap gap-5 border-b-0 px-0">
                {m.branches.map((b) => (
                  <TabsTrigger key={b.id} value={b.id} className="text-sm">
                    {b.name}
                  </TabsTrigger>
                ))}
              </TabsList>
            </div>
          </Tabs>
          <BranchQuery
            key={branch.id}
            branch={branch}
            workspaceId={workspace.id}
            tableId={tableId}
            tableName={tableName}
            editable={editable}
            onConflict={() => void mapping.refetch()}
          />
        </>
      )}
      <div className="overflow-x-auto">
        <div className="min-w-160">
          <div
            className={cn(
              rowGrid,
              "border-b border-border px-5 py-2.5 text-xs font-medium text-muted-foreground",
            )}
          >
            <span>Column</span>
            <span className="inline-flex items-center">
              Mapping
              <MappingTip />
            </span>
            <span className="inline-flex items-center">
              From
              <FromTip />
            </span>
            <span />
          </div>
          <ul aria-label="Column mappings">
            {(branch ? branch.columns : m.columns).map((column) => {
              const detail = details.get(column.column_id);
              const mark = marks.get(column.column_id);
              const common = {
                column,
                dataType: detail ? typeText(detail.data_type) : null,
                pii:
                  mark?.kind === "derived"
                    ? piiMarkLabel(mark)
                    : detail?.pii_note
                      ? "PII"
                      : null,
                editable: editable && column.mapping_type !== "system",
                open: openKey === column.column_id,
                branched: branch !== null,
                tableName,
                scope: branch
                  ? /branch$/i.test(branch.name)
                    ? branch.name
                    : `${branch.name} branch`
                  : "Table mapping",
                onToggle: () =>
                  setOpenKey((k) =>
                    k === column.column_id ? null : column.column_id,
                  ),
                onClose: () => setOpenKey(null),
                onConflict: () => void mapping.refetch(),
              };
              return branch ? (
                <BranchColumnRow
                  key={`${branch.id}:${column.column_id}`}
                  workspaceId={workspace.id}
                  tableId={tableId}
                  branchId={branch.id}
                  {...common}
                />
              ) : (
                <TableColumnRow
                  key={`table:${column.column_id}`}
                  workspaceId={workspace.id}
                  tableId={tableId}
                  {...common}
                />
              );
            })}
          </ul>
        </div>
      </div>
    </>
  );
}

/** The integration rule and match keys of a table fed by several branches (read-only);
 * "None yet" until the table has a rule. */
function Integration({ mapping }: { mapping: TableMapping }) {
  const hasRule = !!mapping.integration_rule || mapping.match_keys.length > 0;
  if (mapping.branches.length < 2 && !hasRule) {
    return null;
  }
  return (
    <div className="flex flex-wrap items-center gap-x-6 gap-y-2 text-sm">
      <p className="flex min-w-0 flex-1 basis-80 gap-6">
        <span className="inline-flex shrink-0 items-center self-start text-subtle-foreground">
          Integration rule
          <RuleTip />
        </span>
        {mapping.integration_rule ? (
          <span>{mapping.integration_rule}</span>
        ) : (
          <span className="text-subtle-foreground">None yet</span>
        )}
      </p>
      <p className="flex flex-wrap items-center gap-1.5">
        <span className="inline-flex items-center text-subtle-foreground">
          {mapping.match_keys.length === 1 ? "Match key" : "Match keys"}
          <KeysTip />
        </span>
        {mapping.match_keys.length === 0 ? (
          <span className="text-subtle-foreground">None</span>
        ) : (
          mapping.match_keys.map((key) => (
            <Badge key={key} variant="accent" className={monoClasses}>
              {key}
            </Badge>
          ))
        )}
      </p>
    </div>
  );
}

/** The branch's query around the column expressions: FROM, joins, WHERE, GROUP BY, HAVING. */
function BranchSql({
  branch,
  className,
}: {
  branch: MappingBranch;
  className?: string;
}) {
  const lines = [
    branch.driving_input && `FROM ${branch.driving_input}`,
    branch.joins,
    branch.filters && `WHERE ${branch.filters}`,
    branch.group_by && `GROUP BY ${branch.group_by}`,
    branch.having && `HAVING ${branch.having}`,
  ].filter(Boolean);
  if (lines.length === 0) {
    return null;
  }
  return (
    <pre
      aria-label="Branch SQL"
      className={cn(
        monoClasses,
        "border-b border-border bg-surface px-5 py-3 text-xs break-words whitespace-pre-wrap text-muted-foreground",
        className,
      )}
    >
      {lines.join("\n")}
    </pre>
  );
}

/** The branch query fields an editor can change, with their labels and placeholders. */
const BRANCH_FIELDS = [
  { field: "driving_input", label: "From", rows: 1, placeholder: "stg_table alias" },
  { field: "joins", label: "Joins", rows: 3, placeholder: "JOIN stg_other o ON o.id = t.other_id" },
  { field: "filters", label: "Where", rows: 2, placeholder: "t.deleted = 0" },
  { field: "group_by", label: "Group by", rows: 1, placeholder: "t.date_key" },
  { field: "having", label: "Having", rows: 1, placeholder: "COUNT(*) > 0" },
] as const;

type BranchField = (typeof BRANCH_FIELDS)[number]["field"];

function branchDraft(branch: MappingBranch): Record<BranchField, string> {
  return {
    driving_input: branch.driving_input ?? "",
    joins: branch.joins ?? "",
    filters: branch.filters ?? "",
    group_by: branch.group_by ?? "",
    having: branch.having ?? "",
  };
}

/** The branch's query, with an Edit dialog for an editor: FROM, joins, WHERE, GROUP BY
 * and HAVING are saved straight away (the branch name stays). */
function BranchQuery({
  branch,
  workspaceId,
  tableId,
  tableName,
  editable,
  onConflict,
}: {
  branch: MappingBranch;
  workspaceId: string;
  tableId: string;
  tableName: string;
  editable: boolean;
  onConflict: () => void;
}) {
  const fieldId = useId();
  const save = useUpdateBranch(workspaceId, tableId, branch.id);
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState(() => branchDraft(branch));

  function start() {
    setDraft(branchDraft(branch));
    save.reset();
    setOpen(true);
  }

  function submit() {
    save.mutate(
      { version: branch.version, ...draft },
      {
        onSuccess: () => setOpen(false),
        // A stale version: reload the mapping and keep the dialog open with what was typed.
        onError: (error) => {
          if (error instanceof ApiError && error.code === "version_conflict") {
            onConflict();
          }
        },
      },
    );
  }

  return (
    <div className="relative">
      <BranchSql branch={branch} className={editable ? "pe-20" : undefined} />
      {editable && (
        <>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            aria-label={`Edit the query of ${branch.name}`}
            onClick={start}
            className="absolute end-3 top-2"
          >
            <Pencil aria-hidden className="size-3.5" />
            Edit
          </Button>
          <Dialog open={open} onOpenChange={setOpen}>
            <DialogContent className="w-full max-w-2xl gap-0 overflow-hidden p-0">
              <form
                aria-label={`Query of ${branch.name}`}
                className="flex min-h-0 flex-col"
                onSubmit={(e) => {
                  e.preventDefault();
                  submit();
                }}
              >
                <div className="flex flex-col gap-1 border-b border-border px-5 pt-4 pb-3.5 pe-12">
                  <DialogTitle className="text-lg font-semibold">
                    Edit branch query
                  </DialogTitle>
                  <DialogDescription className="flex flex-wrap items-baseline gap-x-2 text-xs text-muted-foreground">
                    <span className={cn(monoClasses, "font-medium text-foreground")}>
                      {tableName}
                    </span>
                    <span aria-hidden>·</span>
                    <span>{branch.name}</span>
                  </DialogDescription>
                </div>
                <div className="flex min-h-0 flex-col gap-4 overflow-y-auto px-5 py-4.5">
                  {BRANCH_FIELDS.map(({ field, label, rows, placeholder }) => (
                    <div key={field} className="flex flex-col gap-2">
                      <label
                        htmlFor={`${fieldId}-${field}`}
                        className="text-xs font-medium text-muted-foreground"
                      >
                        {label}
                      </label>
                      <Textarea
                        id={`${fieldId}-${field}`}
                        rows={rows}
                        value={draft[field]}
                        placeholder={placeholder}
                        onChange={(e) =>
                          setDraft((d) => ({ ...d, [field]: e.target.value }))
                        }
                        className={monoClasses}
                      />
                    </div>
                  ))}
                  {save.error && <ErrorText>{save.error.message}</ErrorText>}
                </div>
                <div className="flex flex-wrap items-center gap-2 border-t border-border bg-surface px-5 py-3">
                  <span className="text-xs text-muted-foreground">
                    Every column of this branch reads through this query.
                  </span>
                  <span className="flex-1" />
                  <Button type="button" variant="ghost" onClick={() => setOpen(false)}>
                    Cancel
                  </Button>
                  <Button type="submit" variant="primary" disabled={save.isPending}>
                    Save query
                  </Button>
                </div>
              </form>
            </DialogContent>
          </Dialog>
        </>
      )}
    </div>
  );
}

/** The column grid: column, mapping type, from, the edit mark. */
const rowGrid =
  "grid grid-cols-[minmax(0,1fr)_6.5rem_minmax(0,1.6fr)_1rem] gap-3";

/** The mapping type chip's dot in the editor. */
const KIND_DOT: Record<MappingType, string> = {
  direct: "bg-muted-foreground",
  derived: "bg-primary",
  constant: "bg-subtle-foreground",
  lookup: "bg-info",
  not_in_branch: "bg-border-strong",
  unmapped: "bg-warning",
  system: "bg-border-strong",
};

/** One line under the type chips saying what the chosen type does. */
const KIND_HINTS: Record<MappingType, string> = {
  direct: "Copy one input column as it is.",
  derived: "Compute the value with a SQL expression over one or more inputs.",
  constant: "Use the same fixed value for every row.",
  lookup: "Find the dimension's key from the natural key in the SQL.",
  not_in_branch: "This branch has no value for the column, so it loads NULL.",
  unmapped: "Not mapped yet. The column counts as not covered.",
  system: "DAWAM generates this column.",
};

/** The mapping type pill's tint per type. */
const KIND_BADGE: Partial<Record<MappingType, string>> = {
  derived: "bg-primary-subtle text-primary",
  lookup: "bg-info-subtle text-info-strong",
  unmapped: "bg-warning-subtle text-warning-strong",
  system:
    "bg-transparent text-muted-foreground ring-1 ring-border-strong ring-inset",
  not_in_branch:
    "bg-transparent text-muted-foreground ring-1 ring-border ring-inset",
};

interface RowProps {
  column: ColumnMapping;
  dataType: string | null;
  /** The PII icon's label; null for a column that is not PII. */
  pii: string | null;
  editable: boolean;
  open: boolean;
  branched: boolean;
  /** The table's name, and which mapping is edited: a branch's or the table's. */
  tableName: string;
  scope: string;
  onToggle: () => void;
  onClose: () => void;
  onConflict: () => void;
}

interface Save {
  mutate: (
    body: SaveColumnMappingRequest,
    options: { onSuccess: () => void; onError: (error: Error) => void },
  ) => void;
  isPending: boolean;
  error: Error | null;
}

function TableColumnRow(
  props: RowProps & { workspaceId: string; tableId: string },
) {
  const save = useSaveColumnMapping(
    props.workspaceId,
    props.tableId,
    props.column.column_id,
  );
  return <ColumnRow {...props} save={save} />;
}

function BranchColumnRow(
  props: RowProps & { workspaceId: string; tableId: string; branchId: string },
) {
  const save = useSaveBranchColumnMapping(
    props.workspaceId,
    props.tableId,
    props.branchId,
    props.column.column_id,
  );
  return <ColumnRow {...props} save={save} />;
}

/** What the "From" cell says for a column: its SQL, lookup, or why there is none. */
function fromText(column: ColumnMapping): string {
  if (column.mapping_type === "not_in_branch") {
    return "NULL";
  }
  if (column.mapping_type === "system") {
    return "Generated by DAWAM";
  }
  if (column.mapping_type === "lookup" && column.lookup) {
    return `${column.lookup.dimension_name} on ${column.lookup.nk_inputs.join(", ")}`;
  }
  return column.sql_expression || "Not mapped yet";
}

function ColumnRow({
  column,
  dataType,
  pii,
  editable,
  open,
  branched,
  tableName,
  scope,
  onToggle,
  onClose,
  onConflict,
  save,
}: RowProps & { save: Save }) {
  const fieldId = useId();
  const [type, setType] = useState<MappingType>(column.mapping_type);
  const [rule, setRule] = useState(column.rule_text);
  const [sql, setSql] = useState(column.sql_expression);
  // The draft is seeded from the saved mapping each time the row opens, and survives a
  // refetch (a version conflict) while it stays open.
  const [wasOpen, setWasOpen] = useState(open);
  if (wasOpen !== open) {
    setWasOpen(open);
    if (open) {
      setType(column.mapping_type);
      setRule(column.rule_text);
      setSql(column.sql_expression);
    }
  }
  const name = column.column_name;
  const kind = column.mapping_type;
  const unmapped = kind === "unmapped";
  const noSql = type === "unmapped" || type === "not_in_branch";
  const options: MappingType[] = [
    ...TABLE_LEVEL_MAPPING_TYPES,
    ...(branched ? (["not_in_branch"] as const) : []),
  ];
  if (!options.includes(kind)) {
    options.push(kind);
  }
  const inputs = [...column.inputs, ...column.uses].map(
    (i) => `${i.table_name}.${i.column_name}`,
  );
  const plainFrom = unmapped || kind === "system";
  const sqlNote = noSql
    ? "not used for this type"
    : type === "lookup"
      ? "the natural key to look up"
      : null;

  function submit() {
    const lookup = column.lookup;
    save.mutate(
      {
        mapping_type: type,
        rule_text: rule,
        sql_expression: noSql ? "" : sql,
        version: column.version,
        ...(type === "lookup" && lookup
          ? {
              lookup: {
                nk_inputs: lookup.nk_inputs,
                as_of_input: lookup.as_of_input ?? null,
                unknown_key: lookup.unknown_key,
              },
            }
          : {}),
      },
      {
        onSuccess: onClose,
        // A stale version: reload the mapping and keep the row open with what was typed.
        onError: (error) => {
          if (error instanceof ApiError && error.code === "version_conflict") {
            onConflict();
          }
        },
      },
    );
  }

  const cells = (
    <>
      <span className="flex min-w-0 flex-wrap items-baseline gap-x-2">
        {pii && <PiiIcon label={pii} />}
        <span className={cn(monoClasses, "font-medium break-all")}>{name}</span>
        {dataType && (
          <span className={cn(monoClasses, "text-xs text-muted-foreground")}>
            {dataType}
          </span>
        )}
      </span>
      <span className="flex">
        <Badge className={KIND_BADGE[kind]}>{STATE_LABELS[kind]}</Badge>
      </span>
      <span className="flex min-w-0 flex-col gap-0.5">
        <span
          className={cn(
            "break-words whitespace-pre-wrap",
            plainFrom ? "text-sm" : cn(monoClasses, "text-xs"),
            unmapped
              ? "text-warning-strong"
              : kind === "system" || kind === "not_in_branch"
                ? "text-muted-foreground"
                : "text-foreground",
          )}
        >
          {fromText(column)}
        </span>
        {column.edited && (
          <span className="flex">
            <Badge variant="outline" title="Edited by hand">
              edited
            </Badge>
          </span>
        )}
        {column.validation.errors.map((e) => (
          <span key={e.code} className="text-xs text-warning-strong">
            {e.message}
          </span>
        ))}
      </span>
      {editable ? (
        <Pencil
          aria-hidden
          className={cn(
            "size-3.5",
            open ? "text-primary" : "text-subtle-foreground",
          )}
        />
      ) : (
        <span />
      )}
    </>
  );
  const rowClasses = cn(rowGrid, "min-h-10 items-center px-5 py-1.5 text-sm");

  return (
    <li
      className={cn(
        "border-s-2 border-b border-b-muted",
        open ? "border-s-primary bg-primary-subtle" : "border-s-transparent",
        !open && unmapped && "bg-warning-subtle",
      )}
    >
      {editable ? (
        <button
          type="button"
          aria-haspopup="dialog"
          aria-label={`Edit mapping of ${name}`}
          onClick={onToggle}
          className={cn(
            rowClasses,
            "w-full cursor-pointer text-start",
            !open && "hover:bg-muted",
          )}
        >
          {cells}
        </button>
      ) : (
        <div className={rowClasses}>{cells}</div>
      )}
      {editable && (
        <Dialog open={open} onOpenChange={(next) => !next && onClose()}>
          <DialogContent className="w-full max-w-2xl gap-0 overflow-hidden p-0">
            <form
              aria-label={`Mapping of ${name}`}
              className="flex min-h-0 flex-col"
              onSubmit={(e) => {
                e.preventDefault();
                submit();
              }}
            >
              <div className="flex flex-col gap-1 border-b border-border px-5 pt-4 pb-3.5 pe-12">
                <DialogTitle className="text-lg font-semibold">
                  Edit mapping
                </DialogTitle>
                <DialogDescription className="flex flex-wrap items-baseline gap-x-2 text-xs text-muted-foreground">
                  <span
                    className={cn(monoClasses, "font-medium text-foreground")}
                  >
                    {tableName}.{name}
                  </span>
                  {dataType && <span className={monoClasses}>{dataType}</span>}
                  <span aria-hidden>·</span>
                  <span>{scope}</span>
                </DialogDescription>
              </div>
              <div className="flex min-h-0 flex-col gap-4.5 overflow-y-auto px-5 py-4.5">
                <div className="flex flex-col gap-2">
                  <span
                    id={`${fieldId}-kind`}
                    className="text-xs font-medium text-muted-foreground"
                  >
                    Mapping type
                  </span>
                  <div
                    role="radiogroup"
                    aria-labelledby={`${fieldId}-kind`}
                    className="flex flex-wrap gap-1.5"
                  >
                    {options.map((t) => (
                      <button
                        key={t}
                        type="button"
                        role="radio"
                        aria-checked={type === t}
                        onClick={() => setType(t)}
                        className={cn(
                          "inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-full px-3 text-sm font-medium ring-1 transition-colors ring-inset",
                          type === t
                            ? "bg-primary-subtle text-primary ring-primary"
                            : "bg-surface-raised text-muted-foreground ring-border hover:text-foreground",
                        )}
                      >
                        <span
                          aria-hidden
                          className={cn("size-1.5 rounded-full", KIND_DOT[t])}
                        />
                        {STATE_LABELS[t]}
                      </button>
                    ))}
                  </div>
                  <span className="text-xs text-muted-foreground">
                    {KIND_HINTS[type]}
                  </span>
                </div>
                <div className="flex flex-col gap-2">
                  <span className="flex items-baseline gap-2 text-xs font-medium text-muted-foreground">
                    <label htmlFor={`${fieldId}-sql`}>SQL expression</label>
                    {sqlNote && (
                      <span className="font-normal text-subtle-foreground">
                        {sqlNote}
                      </span>
                    )}
                  </span>
                  <div
                    className={cn(
                      "grid grid-cols-[2.25rem_minmax(0,1fr)] overflow-hidden rounded-lg border",
                      noSql
                        ? "border-border bg-surface"
                        : "border-control-edge bg-surface-raised focus-within:border-primary",
                    )}
                  >
                    <span
                      aria-hidden
                      className={cn(
                        monoClasses,
                        "border-e border-border bg-surface py-2.5 text-center text-xs text-subtle-foreground",
                      )}
                    >
                      fx
                    </span>
                    <textarea
                      id={`${fieldId}-sql`}
                      rows={2}
                      value={noSql ? "" : sql}
                      disabled={noSql}
                      placeholder={noSql ? "NULL" : "alias.column"}
                      onChange={(e) => setSql(e.target.value)}
                      className={cn(
                        monoClasses,
                        "min-h-10 resize-y bg-transparent px-3 py-2.5 outline-none disabled:cursor-not-allowed disabled:text-subtle-foreground",
                      )}
                    />
                  </div>
                  <div className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
                    <span>Reads</span>
                    {!noSql && inputs.length > 0 ? (
                      inputs.map((input) => (
                        <span
                          key={input}
                          className={cn(
                            monoClasses,
                            "rounded-md bg-muted px-2 text-xs text-foreground",
                          )}
                        >
                          {input}
                        </span>
                      ))
                    ) : (
                      <span className="text-subtle-foreground">
                        nothing yet, the inputs are read from the SQL when you
                        save
                      </span>
                    )}
                  </div>
                </div>
                <div className="flex flex-col gap-2">
                  <span className="flex items-baseline gap-2 text-xs font-medium text-muted-foreground">
                    <label htmlFor={`${fieldId}-rule`}>Rule</label>
                    <span className="font-normal text-subtle-foreground">
                      what the column means, in plain language
                    </span>
                  </span>
                  <Textarea
                    id={`${fieldId}-rule`}
                    rows={2}
                    value={rule}
                    maxLength={4000}
                    placeholder="For example: the customer's full name, first name then last name"
                    onChange={(e) => setRule(e.target.value)}
                  />
                </div>
                {save.error && <ErrorText>{save.error.message}</ErrorText>}
              </div>
              <div className="flex flex-wrap items-center gap-2 border-t border-border bg-surface px-5 py-3">
                <span className="text-xs text-muted-foreground">
                  {branched
                    ? "Only this column's mapping changes. The branch's joins and filters stay as they are."
                    : "Only this column's mapping changes."}
                </span>
                <span className="flex-1" />
                <Button type="button" variant="ghost" onClick={onClose}>
                  Cancel
                </Button>
                <Button
                  type="submit"
                  variant="primary"
                  disabled={save.isPending}
                >
                  Save mapping
                </Button>
              </div>
            </form>
          </DialogContent>
        </Dialog>
      )}
    </li>
  );
}
