"use client";

import { AI_OFF_REASON, AiButton, useWorkspaceAiOff } from "./WorkspaceAiControls";
import {
  CalendarDays,
  ExternalLink,
  GitFork,
  Layers,
  List,
  Loader2,
  MoreHorizontal,
  Pencil,
  Plus,
  RefreshCw,
  Table2,
  Trash2,
  X,
} from "lucide-react";
import { useSearchParams } from "next/navigation";
import { useEffect, useRef, useState, type ReactNode } from "react";

import { ApiError } from "../api/client";
import { PLATFORM_LABELS, useDataWarehouse } from "../api/dataWarehouse";
import {
  isGenerating,
  useDwGeneration,
  useDwSuggestions,
  useStartDwGeneration,
  type DwGenerationJob,
  type DwSuggestion,
  type ModelLayer,
} from "../api/dwGeneration";
import {
  ADDITIVITY_LABELS,
  FACT_TYPE_LABELS,
  hasIndexes,
  useDwTable,
  useDwTables,
  type DwTable,
  type DwTableSummary,
} from "../api/dwModel";
import { useTablesWithColumn } from "../api/dwDiagram";
import { usePiiMarks } from "../api/piiView";
import { useMe } from "../api/queries";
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
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "../components/ui/tabs";
import { Tooltip, TooltipContent, TooltipTrigger } from "../components/ui/tooltip";
import { relativeTime } from "../lib/relativeTime";
import { typeText } from "../lib/typeText";
import { cn } from "../lib/utils";
import { Loading } from "../shell/Loading";
import {
  ColumnChip,
  DwSuggestedTab,
  SuggestedTools,
  suggestionCounts,
  suggestionSummary,
  type SuggestedFilter,
} from "./DwSuggestedTab";
import { LayerStrip, MappingsExplorer, StateDot } from "./mappingParts";
import { PiiDerivedIcon } from "./mappingParts";
import { ModelDiagram } from "./ModelDiagram";
import { ModelTableKeys } from "./ModelTableKeys";
import { ROLES } from "./modelRoles";
import {
  AddColumnDialog,
  AddTableDialog,
  DeleteTableDialog,
  EditColumnDialog,
  EditTableDialog,
  IndexDialog,
  LAYER_LABELS,
  type Reference,
} from "./ModelDialogs";
import { EmptyState, ErrorText, Hint, InfoTip, h3Classes, h5Classes, monoClasses, TableCard } from "./parts";
import { TreeGroup, TreeLeaf } from "./SchemaBrowser";

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

const KIND_LABELS: Record<string, string> = {
  fact: "Fact",
  dimension: "Dimension",
  bridge: "Bridge",
  staging: "Staging",
  generated: "Generated",
  other: "Other",
};

/** Dimensions first, then facts, as the Mappings pages list them. */
const GROUPS: [string, string][] = [
  ["dimension", "Dimensions"],
  ["fact", "Facts"],
  ["bridge", "Bridges"],
  ["generated", "Generated"],
];

export const SCD_LABELS: Record<number, string> = {
  0: "SCD 0 (fixed)",
  1: "SCD 1 (overwrite)",
  2: "SCD 2 (keep history)",
};

/** A column role, as the prototype names it, and its badge. */

/** The Role header's ⓘ tooltip: each role badge and what it means. */
const ROLE_TIP: readonly [string, "pk" | "fk" | "neutral" | "outline", string][] = [
  ["Surrogate key", "pk", "The table's own key, numbered by DAWAM. Facts point to it."],
  ["Natural key", "pk", "The business key from the source, such as account_id."],
  ["Foreign key", "fk", "Points to a dimension's surrogate key."],
  ["Measure", "neutral", "A number you add up or average, such as amount."],
  ["Attribute", "neutral", "Describes the row, such as status or city."],
  [
    "Degenerate dim.",
    "neutral",
    "An identifier kept on the fact with no dimension of its own, such as an order number.",
  ],
  ["Audit", "outline", "When and from where the row was loaded. DAWAM adds it."],
  ["SCD2 history", "outline", "Keeps each version of a row over time. DAWAM maintains it."],
];

/** The Details header's ⓘ tooltip: each detail and what it means. */
const DETAILS_TIP: readonly [ReactNode, string][] = [
  ["Additive", "A measure you can sum across everything, such as amount."],
  ["Semi-additive", "Sums across some things but not time, such as a balance."],
  ["Non-additive", "Never summed, such as a rate or a percentage."],
  [
    <>
      → <span className={monoClasses}>dim_date</span> (order_date)
    </>,
    "The dimension a foreign key points to, and its role when one dimension is used twice.",
  ],
  [
    <>
      lookup on <span className={monoClasses}>stg_accounts.account_no</span>
    </>,
    "How the load finds a Core fact's dimension row. Click it to edit it in Core › Mappings.",
  ],
  ["SCD 1 / SCD 2", "This column keeps history differently from its table."],
  ["DAWAM", "DAWAM adds and maintains this column, so it cannot be edited."],
];

/** The Column | Type | Role | Details | edit grid of a table's columns. */
const gridCols =
  "grid grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)_8rem_minmax(0,1.7fr)_2rem] items-center gap-3";

const DESCRIPTION: Record<ModelLayer, string> = {
  core:
    "Kimball facts and dimensions built on the Staging Layer. Generate asks the AI for a design of this Layer; what it proposes waits in Suggested until you accept it. Everything you accept stays editable.",
  mart:
    "Facts and aggregates for your KPIs, built on the Core Layer you accepted. Mart tables reference Core's dimensions instead of copying them.",
};

const READS: Record<ModelLayer, string> = {
  core: "The AI reads the staging tables, the Source Schemas, the KPIs and the documents.",
  mart: "The AI reads the Core tables you accepted and the KPIs.",
};

// An ended run's outcome shows until it is dismissed, also on a later visit to the page.
const seenKey = (jobId: string) => `dawam:dw-generation-seen:${jobId}`;

function wasSeen(jobId: string): boolean {
  try {
    return window.localStorage.getItem(seenKey(jobId)) !== null;
  } catch {
    return false;
  }
}

function markSeen(jobId: string): void {
  try {
    window.localStorage.setItem(seenKey(jobId), "1");
  } catch {
    // Without storage the outcome only hides until the page is opened again.
  }
}

const time = (iso: string) =>
  new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

/**
 * The Model folder of the Core or Mart Layer (spec stories 88-93a), on the pattern of Staging >
 * Mappings: a header with Generate {Layer} layer, stat cards, and two tabs. Model is the
 * Layer's tables (an explorer, or the star diagram); Suggested is what the AI's last runs
 * propose, one row per change, for owners and editors to accept or reject.
 */
export function ModelPanel({
  workspace,
  layer,
  onOpenMappings,
  onOpenModel,
}: {
  workspace: Workspace;
  layer: ModelLayer;
  /** Opens the Layer's Mappings page with this table selected. */
  onOpenMappings: (tableId: string) => void;
  /** Opens a related table on another Layer's Model page. */
  onOpenModel: (target: Reference) => void;
}) {
  const params = useSearchParams();
  const tables = useDwTables(workspace.id, layer);
  // A Mart fact may point at Core dimensions, so Core's tables are needed too.
  const core = useDwTables(workspace.id, "core");
  const warehouse = useDataWarehouse(workspace.id);
  const me = useMe();
  const editable = allows(workspace, "dw_schema.edit");
  const active = workspace.status === "active";
  // Owners and editors soft-delete a table; the permanent delete stays an owner's.
  const canDelete = allows(workspace, "dw_schema.edit");
  const generation = useDwGeneration(workspace.id, layer, editable);
  const suggestions = useDwSuggestions(workspace.id, layer, editable);
  const start = useStartDwGeneration(workspace.id, layer);
  const blocked = generation.data?.blocked ?? null;
  const aiOff = useWorkspaceAiOff(workspace.id, blocked === "no_model");
  const label = LAYER_LABELS[layer];

  const [tab, setTab] = useState<"model" | "suggested">(
    params.get("tab") === "suggested" && editable ? "suggested" : "model",
  );
  const [view, setView] = useState<"tables" | "diagram">("tables");
  const [chosen, setChosen] = useState<string | null>(params.get("table"));
  const [search, setSearch] = useState("");
  const withColumn = useTablesWithColumn(
    workspace.id,
    tables.data ?? [],
    search.trim().toLowerCase(),
  );
  const [leftLink, setLeftLink] = useState(false);
  const [suggestedSearch, setSuggestedSearch] = useState("");
  const [filter, setFilter] = useState<SuggestedFilter>("all");
  const [closed, setClosed] = useState<Set<string>>(new Set());
  const [adding, setAdding] = useState(false);
  const [confirming, setConfirming] = useState(false);

  const job = generation.data?.job ?? null;
  const running = isGenerating(job);
  const pending = suggestions.data ?? [];

  // The run whose end this page reports: one seen running here, or one that ended since its
  // outcome was last dismissed.
  const [watched, setWatched] = useState<string | null>(null);
  const [dismissed, setDismissed] = useState<string | null>(null);
  if (job && running && watched !== job.job_id) {
    setWatched(job.job_id);
  }
  const ended = job && !running && (job.job_id === watched || !wasSeen(job.job_id)) ? job : null;
  const endedId = ended?.job_id;
  const refetchSuggestions = suggestions.refetch;
  useEffect(() => {
    if (endedId !== undefined) {
      void refetchSuggestions();
    }
    // Once per ended run.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [endedId]);

  const startRun = () => {
    start.mutate(undefined, {
      onSuccess: (started) => setWatched(started.job_id),
      onError: (error) =>
        toast.error(
          error instanceof ApiError && error.code === "dw_generation_running"
            ? `A ${label} run is already going.`
            : `Could not start: ${error.message}`,
        ),
    });
  };

  const why = aiOff ? AI_OFF_REASON : running
    ? `A ${label} run is already going.`
    : blocked === "no_core_fact"
      ? "Not available yet. Generate and accept the Core layer first: Mart builds on Core facts."
        : blocked === "not_set_up"
          ? "Not available yet. Set up the Data Warehouse first."
          : !active
            ? "This Workspace is archived."
            : null;

  const generateButton = editable && (
    <Tooltip>
      <TooltipTrigger asChild>
        <span className="inline-flex rounded-md focus-visible:ring-2 focus-visible:ring-primary" tabIndex={aiOff ? 0 : undefined}>
        <Button
          type="button"
          variant="primary"
          aria-disabled={why !== null || undefined}
          className={cn(why !== null && "cursor-not-allowed opacity-50")}
          disabled={aiOff || start.isPending}
          onClick={() => {
            if (why !== null) {
              return;
            }
            if (pending.length > 0) {
              setConfirming(true);
            } else {
              startRun();
            }
          }}
        >
          {running || start.isPending ? (
            <Loader2 aria-hidden className="motion-safe:animate-spin" />
          ) : (
            <Layers aria-hidden />
          )}
          Generate {label} layer
        </Button>
        </span>
      </TooltipTrigger>
      {why && (
        <TooltipContent className="border border-border bg-surface-raised p-3 leading-normal text-foreground shadow-overlay">
          {why}
        </TooltipContent>
      )}
    </Tooltip>
  );

  if (tables.isPending) {
    return <Loading />;
  }
  if (tables.isError) {
    return <ErrorText>Could not load the model: {tables.error.message}</ErrorText>;
  }

  const list = tables.data;
  const columnCount = list.reduce((n, t) => n + t.column_count, 0);
  const platform = warehouse.data?.target_platform
    ? PLATFORM_LABELS[warehouse.data.target_platform]
    : null;
  const facts = [
    plural(list.length, "table", "tables"),
    plural(columnCount, "column", "columns"),
    platform,
  ]
    .filter(Boolean)
    .join(" · ");
  const coreTables = core.data ?? [];
  const references: Reference[] = [
    ...list,
    ...(layer === "mart" ? coreTables : []),
  ].filter((t) => t.kind === "dimension" || t.kind === "generated");
  const names = new Map(
    [...list, ...coreTables].map((t) => [
      t.id,
      layer === "mart" && t.layer === "core" ? `core.${t.name}` : t.name,
    ]),
  );
  const dates = warehouse.data?.date_dimension;
  const dateLine = dates
    ? `Built-in, ${dates.start_year} to ${dates.end_year}${dates.include_hijri ? ", Hijri attributes" : ""}. Facts point to it.`
    : undefined;
  const pendingFor = (name: string) => pending.filter((s) => s.table_name === name).length;
  const targetPlatform = warehouse.data?.target_platform ?? undefined;
  const indexed = hasIndexes(targetPlatform);

  const header = (
    <header className="flex flex-col gap-4 border-b border-border pb-5 xl:flex-row xl:items-start">
      <div className="flex min-w-0 flex-1 flex-col gap-2">
        <h3 id="folder-title" className={h3Classes}>
          {label} model
        </h3>
        <p className="max-w-3xl text-sm text-muted-foreground">{DESCRIPTION[layer]}</p>
        <p className="text-sm text-muted-foreground tabular-nums">{facts}</p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <LayerStrip
          steps={["Staging", "Core", "Mart"]}
          active={layer === "core" ? ["Staging", "Core"] : ["Staging", "Core", "Mart"]}
        />
        <Button
          type="button"
          variant="ghost"
          size="icon"
          aria-label="Refresh"
          title={`Refresh the ${label} model`}
          onClick={() => {
            void tables.refetch();
            void suggestions.refetch();
            void generation.refetch();
          }}
        >
          <RefreshCw aria-hidden className={cn(tables.isFetching && "motion-safe:animate-spin")} />
        </Button>
        {editable && (
          <Button type="button" variant="secondary" disabled={!active} onClick={() => setAdding(true)}>
            <Plus aria-hidden />
            Add table
          </Button>
        )}
        {generateButton}
      </div>
    </header>
  );

  const strips = (
    <>
      {running && job && (
        <RunningStrip
          job={job}
          layer={layer}
          waiting={pending.length}
          byYou={job.created_by === me.data?.id}
        />
      )}
      {ended && ended.job_id !== dismissed && (
        <ResultStrip
          job={ended}
          layer={layer}
          made={pending.filter((s) => s.job_id === ended.job_id)}
          onReview={() => setTab("suggested")}
          onDismiss={() => {
            markSeen(ended.job_id);
            setDismissed(ended.job_id);
          }}
        />
      )}
    </>
  );

  const counted = (kind: string) => list.filter((t) => t.kind === kind).length;
  const segments = [
    { kind: "fact", label: "facts", className: "bg-primary" },
    { kind: "dimension", label: "dimensions", className: "bg-info" },
    { kind: "generated", label: "generated", className: "bg-border-strong" },
  ];
  const measures = list.reduce((n, t) => n + t.measure_count, 0);
  const fks = list.reduce((n, t) => n + t.fk_count, 0);
  const indexCount = list.reduce((n, t) => n + (t.index_count ?? 0), 0);
  const coreDimensions = new Set(
    coreTables.filter((t) => t.kind === "dimension").map((t) => t.id),
  );
  const shared =
    layer === "core"
      ? list.filter((t) => t.kind === "dimension" && t.is_conformed).length
      : new Set(list.flatMap((t) => (t.references ?? []).filter((r) => coreDimensions.has(r)))).size;
  const lastRun = job?.status === "succeeded" && job.finished_at ? job.finished_at : null;

  const stats = (
    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-4">
      <Stat label="Tables">
        <Big>{list.length}</Big>
        <span aria-hidden className="flex h-1.5 gap-0.5 overflow-hidden rounded-sm">
          {list.length === 0 ? (
            <span className="grow bg-border-strong opacity-40" />
          ) : (
            segments
              .filter(({ kind }) => counted(kind) > 0)
              .map(({ kind, className }) => (
                <span key={kind} className={className} style={{ flexGrow: counted(kind) }} />
              ))
          )}
        </span>
        <ul className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground tabular-nums">
          {segments.map(({ kind, label: text, className }) => (
            <li key={kind} className="flex items-center gap-1.5">
              <span aria-hidden className={cn("size-2 rounded-xs", className)} />
              {counted(kind)} {text}
            </li>
          ))}
        </ul>
      </Stat>
      <Stat label="Columns">
        <Big>{columnCount}</Big>
        <Note>
          {plural(measures, "measure", "measures")} · {plural(fks, "foreign key", "foreign keys")}
          {indexed && ` · ${plural(indexCount, "index", "indexes")}`}
        </Note>
      </Stat>
      <Stat label={layer === "core" ? "Conformed dimensions" : "Core dimensions used"}>
        <Big>{shared}</Big>
        <Note>{layer === "core" ? "shared by two or more tables" : "referenced, not copied"}</Note>
      </Stat>
      <Stat label="Waiting in Suggested">
        <Big className={pending.length > 0 ? "text-warning-strong" : undefined}>
          {pending.length}
        </Big>
        <Note>{lastRun ? `from the run at ${time(lastRun)}` : "no run yet"}</Note>
      </Stat>
    </div>
  );

  const tabsRow = (
    <div className="flex flex-wrap items-end gap-3 border-b border-border">
      <Tabs value={tab} onValueChange={(value) => setTab(value as "model" | "suggested")}>
        <TabsList className="gap-5 border-b-0 px-0">
          <TabsTrigger value="model" className="flex items-center gap-1.5 text-sm">
            Model
            <Count>{list.length}</Count>
          </TabsTrigger>
          {editable && (
            <TabsTrigger value="suggested" className="flex items-center gap-1.5 text-sm">
              Suggested
              {pending.length > 0 && <span aria-hidden className="size-1.5 rounded-full bg-warning" />}
              <Count>{pending.length}</Count>
            </TabsTrigger>
          )}
        </TabsList>
      </Tabs>
      <div className="ms-auto flex flex-wrap items-center gap-2 pb-1.5">
        {tab === "model" ? (
          <SegmentGroup
            label="View"
            value={view}
            onChange={setView}
            options={[
              { value: "tables", label: "Tables", icon: <List aria-hidden /> },
              { value: "diagram", label: "Diagram", icon: <GitFork aria-hidden /> },
            ]}
          />
        ) : (
          <SuggestedTools
            suggestions={pending}
            filter={filter}
            onFilter={setFilter}
            search={suggestedSearch}
            onSearch={setSuggestedSearch}
          />
        )}
      </div>
    </div>
  );

  const empty = (
    <EmptyState icon={<Table2 />} title={`No tables in the ${label} Layer yet`}>
      {layer === "core"
        ? "Press Generate Core layer and the AI designs facts and dimensions from the staging tables, the Source Schemas, your KPIs and the documents. Its design waits in Suggested for you to accept. You can also add tables by hand."
        : !coreTables.some((t) => t.kind === "fact")
          ? "Mart builds on Core. Generate the Core layer and accept at least one fact first."
          : "Press Generate Mart layer and the AI designs aggregates for your KPIs on the Core tables you accepted."}
      {pending.length > 0 && (
        <span className="mt-3 block">
          <Button type="button" variant="secondary" onClick={() => setTab("suggested")}>
            Review {plural(pending.length, "suggestion", "suggestions")}
          </Button>
        </span>
      )}
    </EmptyState>
  );

  const needle = search.trim().toLowerCase();
  const visible = list.filter(
    (t) => !needle || t.name.toLowerCase().includes(needle) || withColumn.has(t.id),
  );
  const selected = visible.find((t) => t.id === chosen) ?? visible[0] ?? null;
  // The Checks link's `column` and `rename` open a dialog once: leaving its table ends them.
  if (selected && !leftLink && selected.id !== params.get("table")) {
    setLeftLink(true);
  }

  const explorer = (
    <MappingsExplorer
      idPrefix={`${layer}-model`}
      placeholder="A table or column"
      treeLabel={`${label} tables by kind`}
      search={search}
      onSearch={setSearch}
      empty={visible.length === 0}
      legend={[
        { label: "Suggestions waiting", className: "bg-warning" },
        { label: "Edited by you", className: "bg-primary" },
      ]}
      tree={GROUPS.map(([kind, groupLabel]) => {
        const items = visible.filter((t) => t.kind === kind);
        if (items.length === 0) {
          return null;
        }
        const key = `${layer}:${kind}`;
        return (
          <TreeGroup
            key={kind}
            label={groupLabel}
            icon={null}
            count={items.length}
            level={0}
            open={needle !== "" || !closed.has(key)}
            onToggle={() =>
              setClosed((c) => {
                const next = new Set(c);
                if (!next.delete(key)) {
                  next.add(key);
                }
                return next;
              })
            }
          >
            {items.map((t) => {
              const waiting = pendingFor(t.name);
              return (
                <TreeLeaf
                  key={t.id}
                  name={t.name}
                  title={t.name}
                  icon={t.kind === "generated" ? <CalendarDays /> : <Table2 />}
                  level={1}
                  selected={t.id === selected?.id}
                  onOpen={() => setChosen(t.id)}
                  after={
                    <>
                      {waiting > 0 && (
                        <>
                          <span
                            className="text-2xs text-warning-strong tabular-nums"
                            title={`${waiting} suggested`}
                          >
                            {waiting}
                          </span>
                          <StateDot label="Suggestions waiting" className="bg-warning" />
                        </>
                      )}
                      {t.edited && <StateDot label="Edited by you" className="bg-primary" />}
                    </>
                  }
                />
              );
            })}
          </TreeGroup>
        );
      })}
    >
      {selected ? (
        <TableDetail
          // Another table starts with its dialogs closed.
          key={selected.id}
          workspace={workspace}
          tableId={selected.id}
          linked={!leftLink}
          summary={selected}
          names={names}
          references={references}
          editable={editable && active}
          canDelete={canDelete && active}
          waiting={pendingFor(selected.name)}
          waitingIndexes={
            pending.filter((s) => s.kind === "index" && s.table_name === selected.name).length
          }
          platform={targetPlatform}
          onOpenMappings={onOpenMappings}
          onOpenRelatedTable={(target) => {
            if (target.layer === layer) {
              setSearch("");
              setChosen(target.id);
            } else {
              onOpenModel(target);
            }
          }}
          onShowSuggested={(only) => {
            setSuggestedSearch(selected.name);
            setFilter(only ?? "all");
            setTab("suggested");
          }}
          onDeleted={() => setChosen(null)}
        />
      ) : null}
    </MappingsExplorer>
  );

  return (
    <section aria-labelledby="folder-title" className="flex flex-col gap-6">
      {header}
      {start.isError && !(start.error instanceof ApiError) && (
        <ErrorText>{start.error.message}</ErrorText>
      )}
      {strips}
      {stats}
      <div className="flex flex-col gap-4">
        {tabsRow}
        {!editable && <Hint>Only owners and editors can edit the model.</Hint>}
        {tab === "suggested" && editable ? (
          <DwSuggestedTab
            workspaceId={workspace.id}
            layer={layer}
            suggestions={suggestions}
            lastRun={lastRun}
            filter={filter}
            search={suggestedSearch}
            canDecide={active}
            editable={editable}
            dateLine={dateLine}
          />
        ) : list.length === 0 ? (
          empty
        ) : view === "diagram" ? (
          <ModelDiagram
            workspaceId={workspace.id}
            layer={layer}
            onOpen={(id) => {
              setChosen(id);
              setSearch("");
              setView("tables");
            }}
          />
        ) : (
          explorer
        )}
      </div>
      {editable && (
        <AddTableDialog
          workspaceId={workspace.id}
          layer={layer}
          open={adding}
          onOpenChange={setAdding}
          onAdded={(t) => setChosen(t.id)}
        />
      )}
      <Dialog open={confirming} onOpenChange={setConfirming}>
        <DialogContent className="w-[min(520px,calc(100%-2rem))]">
          <DialogHeader>
            <DialogTitle>Generate the {label} layer again?</DialogTitle>
            <DialogDescription>
              The new run&apos;s suggestions replace the {pending.length} still waiting in
              Suggested. What you already accepted stays in the model, and a suggestion that
              would overwrite your edits is marked ⚠.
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
                setConfirming(false);
                startRun();
              }}
            >
              Generate
            </AiButton>
          </DialogFooter>
        </DialogContent>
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

/** A pressed-one-of group on a muted track (the Staging mappings filters' look). */
export function SegmentGroup<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: T;
  options: { value: T; label: string; icon?: ReactNode; count?: number }[];
  onChange: (value: T) => void;
}) {
  return (
    <div role="group" aria-label={label} className="flex gap-0.5 rounded-lg bg-muted p-0.5">
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          aria-pressed={value === option.value}
          onClick={() => onChange(option.value)}
          className={cn(
            "inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-md px-2.5 text-sm font-medium transition-colors [&_svg]:size-3.5",
            value === option.value
              ? "bg-surface-raised text-foreground ring-1 ring-border"
              : "text-muted-foreground hover:text-foreground",
          )}
        >
          {option.icon}
          {option.label}
          {option.count !== undefined && (
            <span className="text-subtle-foreground tabular-nums">{option.count}</span>
          )}
        </button>
      ))}
    </div>
  );
}

function Stat({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div
      role="group"
      aria-label={label}
      className="flex min-w-0 flex-col gap-2 rounded-pill border border-border bg-surface-raised p-4"
    >
      <span className="text-sm font-medium text-muted-foreground">{label}</span>
      {children}
    </div>
  );
}

function Big({ children, className }: { children: ReactNode; className?: string }) {
  return <span className={cn("text-3xl font-semibold tabular-nums", className)}>{children}</span>;
}

function Note({ children }: { children: ReactNode }) {
  return <span className="text-sm text-subtle-foreground">{children}</span>;
}

function RunningStrip({
  job,
  layer,
  waiting,
  byYou,
}: {
  job: DwGenerationJob;
  layer: ModelLayer;
  waiting: number;
  byYou: boolean;
}) {
  return (
    <div
      role="status"
      aria-live="polite"
      className="flex items-start gap-2.5 rounded-pill border border-info bg-info-subtle px-4 py-3 text-sm"
    >
      <Loader2 aria-hidden className="mt-0.5 size-4 shrink-0 text-info motion-safe:animate-spin" />
      <div className="min-w-0">
        <div className="font-medium text-foreground">
          {`Generating the ${LAYER_LABELS[layer]} layer…`}
        </div>
        <div className="text-muted-foreground">
          {READS[layer]}
          {waiting > 0 &&
            ` When it ends, its suggestions replace the ${waiting} waiting.`}{" "}
          Started by {byYou ? "you" : "another member"} · {relativeTime(job.created_at)}.
        </div>
      </div>
    </div>
  );
}

function ResultStrip({
  job,
  layer,
  made,
  onReview,
  onDismiss,
}: {
  job: DwGenerationJob;
  layer: ModelLayer;
  made: DwSuggestion[];
  onReview: () => void;
  onDismiss: () => void;
}) {
  const close = (
    <Button
      type="button"
      variant="ghost"
      size="icon"
      className="shrink-0"
      aria-label="Dismiss"
      onClick={onDismiss}
    >
      <X aria-hidden />
    </Button>
  );
  if (job.status !== "succeeded") {
    return (
      <div
        role="status"
        className="flex items-start gap-2.5 rounded-pill border border-danger bg-danger-subtle px-4 py-3 text-sm"
      >
        <div className="min-w-0">
          <div className="font-medium text-foreground">
            {`Generating the ${LAYER_LABELS[layer]} layer failed`}
          </div>
          <div className="text-muted-foreground">
            {job.error || "The job ended before it finished."}
          </div>
        </div>
        <span className="ms-auto">{close}</span>
      </div>
    );
  }
  const n = job.suggestions ?? 0;
  const finished = job.finished_at;
  return (
    <div
      role="status"
      className="flex flex-wrap items-center gap-3 rounded-pill border border-border bg-surface px-3.5 py-2.5 text-sm"
    >
      <span aria-hidden className="size-2 shrink-0 rounded-full bg-success" />
      <span className="font-medium text-foreground">
        {`${LAYER_LABELS[layer]} generation finished`}
      </span>
      <span className="min-w-0 text-muted-foreground">
        {job.outcome ? (
          <span>{job.outcome.replace(/\.$/, "")}</span>
        ) : (
          <span>
            {plural(n, "suggestion", "suggestions")}:{" "}
            {suggestionSummary(suggestionCounts(made))}
          </span>
        )}
        {finished && ` · ${took(job.created_at, finished)}`}
      </span>
      {n > 0 && (
        <button
          type="button"
          className="cursor-pointer font-medium text-primary hover:underline"
          onClick={onReview}
        >
          Review suggestions
        </button>
      )}
      <span className="ms-auto flex items-center gap-2">
        {finished && (
          <span className="text-xs text-subtle-foreground">{endedAt(finished)}</span>
        )}
        {close}
      </span>
    </div>
  );
}

/** How long a run took: "4 min" (at least 1). */
function took(from: string, to: string): string {
  return `${Math.max(1, Math.round((Date.parse(to) - Date.parse(from)) / 60_000))} min`;
}

/** When a run ended: "Today 10:42", or the date before the time. */
function endedAt(iso: string): string {
  const at = new Date(iso);
  const clock = at.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const today = at.toDateString() === new Date().toDateString();
  return `${today ? "Today" : at.toLocaleDateString()} ${clock}`;
}

function TableDetail({
  workspace,
  tableId,
  linked: linkLive,
  summary,
  names,
  references,
  editable,
  canDelete,
  waiting,
  waitingIndexes,
  platform,
  onOpenMappings,
  onOpenRelatedTable,
  onShowSuggested,
  onDeleted,
}: {
  workspace: Workspace;
  tableId: string;
  /** Whether the page URL's `column` and `rename` are still to be used. */
  linked: boolean;
  summary: DwTableSummary;
  names: Map<string, string>;
  references: Reference[];
  editable: boolean;
  canDelete: boolean;
  waiting: number;
  /** The index suggestions waiting for this table. */
  waitingIndexes: number;
  /** The target platform; indexes exist only on PostgreSQL, SQL Server and Oracle. */
  platform: string | undefined;
  onOpenMappings: (tableId: string) => void;
  onOpenRelatedTable: (target: Reference) => void;
  /** Opens Suggested for this table, showing only its index suggestions with `"index"`. */
  onShowSuggested: (only?: "index") => void;
  onDeleted: () => void;
}) {
  const table = useDwTable(workspace.id, tableId);
  const pii = usePiiMarks(workspace.id);
  // A link from the Checks page opens the table's Edit dialog (`rename`) or one column's
  // (`column`) at once.
  const params = useSearchParams();
  const linked = linkLive && params.get("table") === tableId;
  const [dialog, setDialog] = useState<"edit" | "column" | "delete" | "index" | null>(
    linked && params.get("rename") === "1" ? "edit" : null,
  );
  const [editingColumn, setEditingColumn] = useState<string | null>(
    linked ? params.get("column") : null,
  );
  const [editingIndex, setEditingIndex] = useState<string | null>(null);
  // A menu item that opens a dialog keeps the menu from taking focus back to its trigger,
  // which would close the dialog it just opened.
  const openingDialog = useRef(false);
  const openDialog = (next: "edit" | "delete") => {
    openingDialog.current = true;
    setDialog(next);
  };

  if (table.isPending) {
    return <Loading />;
  }
  if (table.isError) {
    return (
      <div className="m-5">
        <ErrorText>Could not load the table: {table.error.message}</ErrorText>
      </div>
    );
  }
  const t: DwTable = table.data;
  const editedFields = t.edited_fields ?? [];
  const sources = t.source_tables ?? [];
  const edited = (field: string) => editedFields.includes(field);
  const editedBadge = (
    <Badge variant="accent" title="Your edit: a later run's change to it is marked ⚠ and overwrites your edit only if accepted">
      Edited
    </Badge>
  );

  return (
    <section aria-label={`Table ${t.name}`} className="flex min-w-0 flex-col">
      <div className="flex flex-wrap items-center gap-2 border-b border-border px-5 py-4">
        <h5 className={cn(monoClasses, "text-xl font-medium break-all")}>{t.name}</h5>
        <Badge variant="accent">{KIND_LABELS[t.kind] ?? t.kind}</Badge>
        {t.kind === "dimension" && <Badge>SCD {t.scd_type}</Badge>}
        {t.kind === "dimension" && t.is_conformed && (
          <Badge variant="success" dot>
            Conformed
          </Badge>
        )}
        {t.is_aggregate && <Badge>Aggregate</Badge>}
        {editedFields.length > 0 && <Badge variant="accent">Edited</Badge>}
        {summary.naming_violation_count > 0 && (
          <Badge variant="warning" role="status">
            Naming: {summary.naming_violation_count} to fix
          </Badge>
        )}
        {waiting > 0 && (
          <button
            type="button"
            className="cursor-pointer rounded-md"
            onClick={() => onShowSuggested()}
          >
            <Badge variant="warning">{waiting} suggested</Badge>
          </button>
        )}
        <span className="ms-auto flex flex-wrap items-center gap-1.5 text-sm text-muted-foreground">
          {sources.length > 0 && (
            <span>
              from{" "}
              {sources.map((name, i) => (
                <span key={name}>
                  {i > 0 && ", "}
                  <span className={monoClasses}>{name}</span>
                </span>
              ))}{" "}
              ·
            </span>
          )}
          <span className="tabular-nums">{plural(t.columns.length, "column", "columns")}</span>
          <Button asChild variant="ghost" size="sm">
            <a
              href={`?${new URLSearchParams({ folder: `dw/${t.layer}/mappings`, table: t.id })}`}
              onClick={(event) => {
                event.preventDefault();
                onOpenMappings(t.id);
              }}
            >
              Open in Mappings
              <ExternalLink aria-hidden />
            </a>
          </Button>
          {editable && (
            <DropdownMenu modal={false}>
              <DropdownMenuTrigger asChild>
                <Button type="button" variant="ghost" size="icon" aria-label="More actions">
                  <MoreHorizontal aria-hidden />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent
                align="end"
                className="min-w-56"
                onCloseAutoFocus={(event) => {
                  if (openingDialog.current) {
                    event.preventDefault();
                    openingDialog.current = false;
                  }
                }}
              >
                <DropdownMenuItem onSelect={() => openDialog("edit")}>
                  <Pencil aria-hidden />
                  Edit table
                </DropdownMenuItem>
                {canDelete && (
                  <>
                    <DropdownMenuSeparator />
                    <DropdownMenuItem variant="danger" onSelect={() => openDialog("delete")}>
                      <Trash2 aria-hidden />
                      Delete table
                    </DropdownMenuItem>
                  </>
                )}
              </DropdownMenuContent>
            </DropdownMenu>
          )}
        </span>
      </div>
      <div className="flex flex-wrap gap-6 border-b border-border px-5 py-3 text-sm">
        <dl className="m-0">
          <dt className="text-xs font-medium text-subtle-foreground">
            {t.kind === "fact" ? "Grain" : "Description"}
          </dt>
          <dd className="mt-0.5">
            {(t.kind === "fact" ? t.grain : t.description) || "—"}
            {edited(t.kind === "fact" ? "grain" : "description") && <> {editedBadge}</>}
          </dd>
        </dl>
        {t.kind === "fact" && (
          <dl className="m-0">
            <dt className="text-xs font-medium text-subtle-foreground">Fact type</dt>
            <dd className="mt-0.5">{t.fact_type ? FACT_TYPE_LABELS[t.fact_type] : "—"}</dd>
          </dl>
        )}
        {t.kind === "dimension" && (
          <dl className="m-0">
            <dt className="text-xs font-medium text-subtle-foreground">History</dt>
            <dd className="mt-0.5">{SCD_LABELS[t.scd_type ?? 1]}</dd>
          </dl>
        )}
      </div>
      {t.naming_violations.length > 0 && (
        <ul aria-label="Naming violations" className="border-b border-border px-5 py-2 text-sm text-danger-strong">
          {t.naming_violations.map((v) => (
            <li key={v.code}>{v.message}</li>
          ))}
        </ul>
      )}
      <Tabs defaultValue="columns" className="min-w-0">
        <TabsList aria-label="Table details" className="flex-wrap px-5">
          <TabsTrigger value="columns" className="text-sm">
            Columns{" "}
            <span className="ms-1 font-normal text-subtle-foreground tabular-nums">
              {t.columns.length}
            </span>
          </TabsTrigger>
          <TabsTrigger value="keys" className="text-sm">
            Keys and relationships{" "}
            {waitingIndexes > 0 && (
              <Badge variant="warning" className="ms-1.5 rounded-full tabular-nums">
                {waitingIndexes} suggested
              </Badge>
            )}
          </TabsTrigger>
        </TabsList>
        <TabsContent value="columns">
          <div className="overflow-x-auto">
            <div role="table" aria-label={`Columns of ${t.name}`} className="min-w-160">
              <div
                role="row"
                className={cn(gridCols, "border-b border-border px-5 py-2.5 text-xs font-medium text-muted-foreground")}
              >
                <span role="columnheader">Column</span>
                <span role="columnheader">Type</span>
                <span role="columnheader" className="inline-flex items-center">
                  Role
                  <InfoTip
                    label="Role"
                    ariaLabel="What are the roles?"
                    contentClassName="max-w-xs font-normal"
                  >
                    <p className="m-0">
                      <span className="font-semibold">Role</span>: what the column does in the table.
                    </p>
                    <ul className="m-0 flex list-none flex-col gap-1.5 p-0">
                      {ROLE_TIP.map(([label, variant, text]) => (
                        <li key={label}>
                          <Badge variant={variant} className="me-1.5">
                            {label}
                          </Badge>
                          {text}
                        </li>
                      ))}
                    </ul>
                  </InfoTip>
                </span>
                <span role="columnheader" className="inline-flex items-center">
                  Details
                  <InfoTip
                    label="Details"
                    ariaLabel="What are the details?"
                    contentClassName="max-w-xs font-normal"
                  >
                    <p className="m-0">
                      <span className="font-semibold">Details</span>: more about the column, when
                      there is any.
                    </p>
                    <ul className="m-0 flex list-none flex-col gap-1.5 p-0">
                      {DETAILS_TIP.map(([shown, text], i) => (
                        <li key={i}>
                          <span className="me-1.5 font-medium">{shown}</span>
                          {text}
                        </li>
                      ))}
                    </ul>
                  </InfoTip>
                </span>
                <span role="columnheader">
                  <span className="sr-only">Edit</span>
                </span>
              </div>
              {t.columns.map((column) => {
                const [roleLabel, roleVariant] = ROLES[column.role];
                const reference = column.references_table_id
                  ? (names.get(column.references_table_id) ?? "another table")
                  : null;
                const details = [
                  column.additivity && ADDITIVITY_LABELS[column.additivity],
                  reference && (
                    <span key="ref">
                      → <span className={monoClasses}>{reference}</span>
                      {column.role_name ? ` (${column.role_name})` : ""}
                    </span>
                  ),
                  column.lookup && (
                    <button
                      key="lookup"
                      type="button"
                      className="cursor-pointer text-start hover:text-foreground hover:underline"
                      title="Edit it in Core › Mappings"
                      onClick={() => onOpenMappings(t.id)}
                    >
                      lookup on{" "}
                      <span className={monoClasses}>{column.lookup.nk_inputs.join(", ")}</span>
                      {column.lookup.as_of_input && (
                        <>
                          {" "}
                          as of{" "}
                          <span className={monoClasses}>
                            {column.lookup.as_of_input.split(".").pop()}
                          </span>
                        </>
                      )}
                    </button>
                  ),
                  column.scd_type_override != null && `SCD ${column.scd_type_override}`,
                  column.is_system && "DAWAM",
                ].filter(Boolean);
                return (
                  <div
                    role="row"
                    key={column.id}
                    className={cn(
                      gridCols,
                      "min-h-10 border-b border-muted px-5 py-1 text-sm last:border-b-0",
                      column.is_system && "text-muted-foreground",
                    )}
                  >
                    <span role="cell" className="flex min-w-0 flex-wrap items-center gap-1.5">
                      <PiiDerivedIcon mark={pii.get(column.id)} />
                      <span className={cn(monoClasses, "break-all", !column.is_system && "font-medium")}>
                        {column.name}
                      </span>
                      {(column.edited_fields ?? []).length > 0 && editedBadge}
                      {column.naming_violations.map((v) => (
                        <Badge key={v.code} variant="warning" role="status">
                          {v.message}
                        </Badge>
                      ))}
                    </span>
                    <span role="cell" className={cn(monoClasses, "break-all text-muted-foreground")}>
                      {typeText(column.data_type)}
                      {column.is_nullable ? "" : " not null"}
                    </span>
                    <span role="cell">
                      <Badge variant={roleVariant}>{roleLabel}</Badge>
                    </span>
                    <span role="cell" className="flex min-w-0 flex-wrap items-center gap-1 text-muted-foreground">
                      {details.length === 0
                        ? "—"
                        : details.map((part, i) => (
                            <span key={i}>
                              {i > 0 && " · "}
                              {part}
                            </span>
                          ))}
                    </span>
                    <span role="cell" className="flex">
                      {editable && !column.is_system && (
                        <Button
                          type="button"
                          variant="ghost"
                          size="icon"
                          aria-label={`Edit ${column.name}`}
                          title="Edit column"
                          onClick={() => setEditingColumn(column.id)}
                        >
                          <Pencil aria-hidden />
                        </Button>
                      )}
                    </span>
                  </div>
                );
              })}
            </div>
          </div>
          {editable && (
            <div className="border-t border-border px-5 py-2.5">
              <Button type="button" variant="ghost" size="sm" onClick={() => setDialog("column")}>
                <Plus aria-hidden />
                Add column
              </Button>
            </div>
          )}
        </TabsContent>
        <TabsContent
          value="keys"
          className="flex min-w-0 flex-col gap-5 px-5 py-4 data-[state=inactive]:hidden"
        >
          <ModelTableKeys workspaceId={workspace.id} table={t} onOpenTable={onOpenRelatedTable} />
          <IndexSection
            table={t}
            platform={platform}
            editable={editable}
            waiting={waitingIndexes}
            onShowSuggested={() => onShowSuggested("index")}
            onAdd={() => setDialog("index")}
            onEdit={setEditingIndex}
          />
        </TabsContent>
      </Tabs>
      {editable && (
        <>
          <EditTableDialog
            workspaceId={workspace.id}
            table={t}
            open={dialog === "edit"}
            onOpenChange={(open) => setDialog(open ? "edit" : null)}
            reload={() => void table.refetch()}
          />
          <AddColumnDialog
            workspaceId={workspace.id}
            table={t}
            references={references.filter((r) => r.id !== t.id)}
            open={dialog === "column"}
            onOpenChange={(open) => setDialog(open ? "column" : null)}
          />
          <EditColumnDialog
            workspaceId={workspace.id}
            table={t}
            column={t.columns.find((c) => c.id === editingColumn) ?? null}
            references={references.filter((r) => r.id !== t.id)}
            onOpenChange={(open) => !open && setEditingColumn(null)}
            reload={() => void table.refetch()}
          />
          {platform && hasIndexes(platform) && (
            <IndexDialog
              workspaceId={workspace.id}
              table={t}
              platform={platform}
              index={(t.indexes ?? []).find((i) => i.id === editingIndex) ?? null}
              open={dialog === "index" || editingIndex !== null}
              onOpenChange={(open) => {
                if (!open) {
                  setDialog(null);
                  setEditingIndex(null);
                }
              }}
              reload={() => void table.refetch()}
            />
          )}
        </>
      )}

      {canDelete && (
        <DeleteTableDialog
          workspaceId={workspace.id}
          table={t}
          open={dialog === "delete"}
          onOpenChange={(open) => setDialog(open ? "delete" : null)}
          onDeleted={onDeleted}
        />
      )}
    </section>
  );
}

/** A table's indexes in the Keys and relationships tab, with their columns in order. */
function IndexSection({
  table,
  platform,
  editable,
  waiting,
  onShowSuggested,
  onAdd,
  onEdit,
}: {
  table: DwTable;
  platform: string | undefined;
  editable: boolean;
  waiting: number;
  onShowSuggested: () => void;
  onAdd: () => void;
  onEdit: (indexId: string) => void;
}) {
  if (platform === undefined) {
    return null;
  }
  if (!hasIndexes(platform)) {
    const label = PLATFORM_LABELS[platform as keyof typeof PLATFORM_LABELS] ?? platform;
    return (
      <section aria-label={`Indexes of ${table.name}`} className="flex flex-col gap-2">
        <h6 className={h5Classes}>Indexes</h6>
        <p className="m-0 text-sm text-muted-foreground">
          {label} has no indexes, so DAWAM suggests and creates none for this Data Warehouse.
        </p>
      </section>
    );
  }
  const indexes = table.indexes ?? [];
  return (
    <section aria-label={`Indexes of ${table.name}`} className="flex min-w-0 flex-col gap-2">
      <div className="flex flex-wrap items-center gap-2">
        <h6 className={h5Classes}>
          Indexes{" "}
          <span className="font-normal text-subtle-foreground tabular-nums">{indexes.length}</span>
        </h6>
        {waiting > 0 && (
          <button type="button" className="cursor-pointer rounded-md" onClick={onShowSuggested}>
            <Badge variant="warning">{waiting} suggested</Badge>
          </button>
        )}
        <span className="ms-auto flex items-center gap-2">
          <span className="text-xs text-subtle-foreground">Created with the table in the DDL.</span>
          {editable && (
            <Button type="button" variant="ghost" size="sm" onClick={onAdd}>
              <Plus aria-hidden />
              Add index
            </Button>
          )}
        </span>
      </div>
      {indexes.length === 0 ? (
        <p className="m-0 text-sm text-subtle-foreground">
          No indexes yet. Generate suggests them, or add one.
        </p>
      ) : (
        <TableCard>
          <Table aria-label={`Indexes of ${table.name}`}>
            <TableHeader>
              <TableRow>
                <TableHead className="w-2/5">Name</TableHead>
                <TableHead className="w-1/2">Columns, in order</TableHead>
                <TableHead><span className="sr-only">Edit</span></TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {indexes.map((index) => (
                <TableRow key={index.id}>
                  <TableCell className="whitespace-normal">
                    <span className="flex flex-wrap items-center gap-1.5">
                      <span className={cn(monoClasses, "break-all")}>{index.name}</span>
                      {(index.edited_fields ?? []).length > 0 && (
                        <Badge variant="accent" title="Your edit: a later run never changes it on its own">
                          Edited
                        </Badge>
                      )}
                    </span>
                  </TableCell>
                  <TableCell>
                    <span className="flex flex-wrap items-center gap-1">
                      {index.columns.map((column, i) => (
                        <ColumnChip key={column.id} n={i + 1} name={column.name} />
                      ))}
                    </span>
                  </TableCell>
                  <TableCell className="text-end">
                    {editable && (
                      <Button
                        type="button"
                        variant="ghost"
                        size="icon"
                        aria-label={`Edit ${index.name}`}
                        title="Edit index"
                        onClick={() => onEdit(index.id)}
                      >
                        <Pencil aria-hidden />
                      </Button>
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableCard>
      )}
    </section>
  );
}
