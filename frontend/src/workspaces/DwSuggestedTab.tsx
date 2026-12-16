"use client";

import {
  ArrowRight,
  CalendarDays,
  Check,
  ChevronRight,
  Search,
  Table2,
  X,
} from "lucide-react";
import { Fragment, useState, type ComponentProps, type ReactNode } from "react";

import {
  useAcceptDwSuggestion,
  useRejectDwSuggestion,
  type DwSuggestion,
  type ModelLayer,
  type SuggestedColumn,
} from "../api/dwGeneration";
import {
  ADDITIVITY_LABELS,
  FACT_TYPE_LABELS,
  usePreviewDwColumnEdit,
  usePreviewDwTableEdit,
  type ColumnEditPreview,
  type DownstreamItem,
} from "../api/dwModel";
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
import { Input } from "../components/ui/input";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "../components/ui/tooltip";
import { typeText } from "../lib/typeText";
import { cn } from "../lib/utils";
import { Loading } from "../shell/Loading";
import { EditImpactConfirm } from "./DeleteImpact";
import { LAYER_LABELS } from "./ModelDialogs";
import { EmptyState, ErrorText, monoClasses } from "./parts";
import {
  LayerSkippedSection,
  Overwrites,
  SuggestionWarning,
} from "./SuggestedParts";

type Kind = DwSuggestion["kind"];
export type SuggestedFilter =
  "all" | "new" | "column" | "index" | "change" | "remove";

const plural = (n: number, one: string, many: string) =>
  `${n} ${n === 1 ? one : many}`;

type TypeVariant = "success" | "neutral" | "warning" | "danger" | "accent";

const TYPES: Record<Kind, [string, TypeVariant]> = {
  table: ["Add", "success"],
  date: ["Add", "success"],
  column: ["Add", "success"],
  index: ["Add", "success"],
  change: ["Change", "neutral"],
  remove: ["Remove", "danger"],
};

/** The Change cell's badge: Add, Change, Rename, Rename + Change, Remove, or Out of date. */
function typeOf(s: DwSuggestion): [string, TypeVariant] {
  if (s.out_of_date) {
    return ["Out of date", "warning"];
  }
  if (s.kind === "change" && s.changes.some((c) => c.field === "name")) {
    return [s.changes.length > 1 ? "Rename + Change" : "Rename", "accent"];
  }
  return TYPES[s.kind];
}

const FILTERS: [SuggestedFilter, string][] = [
  ["all", "All"],
  ["new", "New tables"],
  ["column", "New columns"],
  ["index", "Indexes"],
  ["change", "Changes"],
  ["remove", "Removals"],
];

const KINDS: Record<string, string> = {
  fact: "Fact",
  dimension: "Dimension",
  bridge: "Bridge",
  generated: "Generated",
};

const ROLES: Record<string, [string, "pk" | "fk" | "neutral" | "outline"]> = {
  sk: ["Surrogate key", "pk"],
  nk: ["Natural key", "pk"],
  fk: ["Foreign key", "fk"],
  measure: ["Measure", "neutral"],
  attribute: ["Attribute", "neutral"],
  degenerate_dimension: ["Degenerate dim.", "neutral"],
  audit: ["Audit", "outline"],
  scd_valid_from: ["SCD2 history", "outline"],
  scd_valid_to: ["SCD2 history", "outline"],
  scd_current_flag: ["SCD2 history", "outline"],
  row_hash: ["SCD2 history", "outline"],
};

const SCD: Record<number, string> = {
  0: "SCD 0 (fixed)",
  1: "SCD 1 (overwrite)",
  2: "SCD 2 (keep history)",
};

const FIELDS: Record<string, string> = {
  name: "Name",
  description: "Description",
  grain: "Grain",
  fact_type: "Fact type",
  is_aggregate: "Aggregate",
  scd_type: "SCD type",
  data_type: "Type",
  is_nullable: "Nullable",
  role: "Role",
  additivity: "Additivity",
  scd_type_override: "SCD type override",
  references_table_id: "References",
  role_name: "Role name",
  semantic_type: "Semantic type",
};

/** The Change | Object | What changes | Needs | Decision grid. */
const gridCols =
  "grid grid-cols-[7.5rem_minmax(0,1.3fr)_minmax(0,2fr)_minmax(0,1fr)_10rem] items-center gap-3";
/** A new table's indexes and columns, in a row's detail: twelve columns, spanned per cell. */
const miniGrid = "grid grid-cols-12 items-center gap-3";
/** Index | Columns | Why. */
const indexSpans = [
  "col-span-4 min-w-0",
  "col-span-3 min-w-0",
  "col-span-5 min-w-0",
];
/** Column | Type | Role | Details. */
const miniSpans = [
  "col-span-3 min-w-0",
  "col-span-3 min-w-0",
  "col-span-2 min-w-0",
  "col-span-4 min-w-0",
];

const matchesFilter = (s: DwSuggestion, filter: SuggestedFilter) =>
  filter === "all" ||
  (filter === "new"
    ? s.kind === "table" || s.kind === "date"
    : s.kind === filter);

/** How many of each kind, for the result strip. */
export function suggestionCounts(list: DwSuggestion[]): Record<Kind, number> {
  const counts: Record<Kind, number> = {
    table: 0,
    date: 0,
    column: 0,
    index: 0,
    change: 0,
    remove: 0,
  };
  list.forEach((s) => (counts[s.kind] += 1));
  return counts;
}

/** "2 new tables, the date dimension, 1 change, 1 removal". */
export function suggestionSummary(k: Record<Kind, number>): string {
  return (
    [
      k.table > 0 && plural(k.table, "new table", "new tables"),
      k.date > 0 && "the date dimension",
      k.column > 0 && plural(k.column, "new column", "new columns"),
      k.index > 0 && plural(k.index, "new index", "new indexes"),
      k.change > 0 && plural(k.change, "change", "changes"),
      k.remove > 0 && plural(k.remove, "removal", "removals"),
    ]
      .filter(Boolean)
      .join(", ") || "nothing new"
  );
}

const objectName = (s: DwSuggestion) =>
  s.index
    ? `${s.object_layer}.${s.index.name}`
    : `${s.object_layer}.${s.table_name}${s.column_name ? `.${s.column_name}` : ""}`;

/** What a row is about, in its Object cell and where another row needs it. */
const shortName = (s: DwSuggestion) =>
  s.index?.name ?? s.column_name ?? s.table_name;

const changeLabel = (s: DwSuggestion) =>
  s.changes.map((c) => FIELDS[c.field] ?? c.field).join(", ");

/** How a suggestion is listed when rejecting another one rejects it too. */
function rowTitle(s: DwSuggestion): string {
  if (s.kind === "table") return `Create ${objectName(s)}`;
  if (s.kind === "date")
    return `Create ${objectName(s)} (built-in date dimension)`;
  if (s.kind === "column") return `Add ${objectName(s)}`;
  if (s.kind === "index") return `Add index ${objectName(s)}`;
  if (s.kind === "remove") return `Remove ${objectName(s)}`;
  return `${changeLabel(s)} of ${objectName(s)}`;
}

/** The tools of the Suggested tab, beside the tabs: search, and the change filters. */
export function SuggestedTools({
  suggestions,
  filter,
  onFilter,
  search,
  onSearch,
}: {
  suggestions: DwSuggestion[];
  filter: SuggestedFilter;
  onFilter: (filter: SuggestedFilter) => void;
  search: string;
  onSearch: (value: string) => void;
}) {
  return (
    <>
      <div className="relative w-56 max-w-full">
        <Search
          aria-hidden
          className="pointer-events-none absolute start-2.5 top-2 size-4 text-subtle-foreground"
        />
        <Input
          type="search"
          aria-label="Search suggestions"
          placeholder="A table or column"
          className="h-8 ps-8 text-sm"
          value={search}
          onChange={(event) => onSearch(event.target.value)}
        />
      </div>
      <div
        role="group"
        aria-label="Show"
        className="flex gap-0.5 rounded-lg bg-muted p-0.5"
      >
        {FILTERS.map(([id, label]) => (
          <button
            key={id}
            type="button"
            aria-pressed={filter === id}
            onClick={() => onFilter(id)}
            className={cn(
              "inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-md px-2.5 text-sm font-medium transition-colors",
              filter === id
                ? "bg-surface-raised text-foreground ring-1 ring-border"
                : "text-muted-foreground hover:text-foreground",
            )}
          >
            {label}
            <span className="text-subtle-foreground tabular-nums">
              {suggestions.filter((s) => matchesFilter(s, id)).length}
            </span>
          </button>
        ))}
      </div>
    </>
  );
}

const time = (iso: string) =>
  new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });

/**
 * Accept on a row. A rename of a table, or a rename, type or nullability change of a column,
 * reaches downstream like a manual edit, so it previews that first (the same confirm the edit
 * dialogs use) and accepts at once when the preview lists nothing. Every other row accepts at once.
 */
function AcceptButton({
  workspaceId,
  s,
  accept,
  blocked,
  onPreviewError,
  ...props
}: {
  workspaceId: string;
  s: DwSuggestion;
  accept: ReturnType<typeof useAcceptDwSuggestion>;
  blocked: boolean;
  onPreviewError: (message: string | null) => void;
} & Omit<ComponentProps<typeof Button>, "onClick">) {
  const previewTable = usePreviewDwTableEdit(workspaceId, s.table_id);
  const previewColumn = usePreviewDwColumnEdit(workspaceId, s.table_id);
  const [reached, setReached] = useState<DownstreamItem[] | null>(null);

  const onClick = () => {
    if (blocked) {
      return;
    }
    onPreviewError(null);
    const suggested = new Map(s.changes.map((c) => [c.field, c.suggested]));
    const options = {
      onSuccess: (items: DownstreamItem[]) =>
        items.length > 0 ? setReached(items) : accept.mutate(s.id),
      onError: (error: Error) => onPreviewError(error.message),
    };
    if (
      s.kind === "change" &&
      s.column_id &&
      ["name", "data_type", "is_nullable"].some((f) => suggested.has(f))
    ) {
      previewColumn.mutate(
        {
          columnId: s.column_id,
          body: {
            name: suggested.get("name") as string | undefined,
            data_type: suggested.get(
              "data_type",
            ) as ColumnEditPreview["data_type"],
            is_nullable: suggested.get("is_nullable") as boolean | undefined,
          },
        },
        options,
      );
    } else if (s.kind === "change" && !s.column_name && suggested.has("name")) {
      previewTable.mutate({ name: suggested.get("name") as string }, options);
    } else {
      accept.mutate(s.id);
    }
  };

  return (
    <>
      <Button
        {...props}
        disabled={
          props.disabled || previewTable.isPending || previewColumn.isPending
        }
        onClick={onClick}
      />
      <EditImpactConfirm
        items={reached}
        pending={accept.isPending}
        error={null}
        title="Accept this change?"
        intro="Accepting this change also does this at once:"
        confirmLabel="Accept change"
        onCancel={() => setReached(null)}
        onConfirm={() => {
          setReached(null);
          accept.mutate(s.id);
        }}
      />
    </>
  );
}

/**
 * Model > Suggested: what the AI's runs of the Layer propose, one row per change, grouped by
 * table, for owners and editors to accept or reject. A row that needs another pending one
 * (a foreign key to a suggested dimension) can't be accepted before it; rejecting a row
 * rejects the rows that need it, after a confirmation.
 */
export function DwSuggestedTab({
  workspaceId,
  layer,
  suggestions,
  filter,
  search,
  lastRun,
  canDecide,
  editable,
  dateLine = "Built-in; DAWAM fills it. Facts point to it.",
}: {
  workspaceId: string;
  layer: ModelLayer;
  suggestions: {
    data?: DwSuggestion[];
    isPending: boolean;
    error: Error | null;
  };
  filter: SuggestedFilter;
  search: string;
  /** When the Layer's last run finished, if it succeeded. */
  lastRun: string | null;
  /** False in an archived Workspace: the rows show but cannot be decided. */
  canDecide: boolean;
  /** The member may edit the DW schema: only then is the Skipped list read. */
  editable: boolean;
  /** What the date dimension's row says, from the warehouse's date settings. */
  dateLine?: string;
}) {
  const accept = useAcceptDwSuggestion(workspaceId);
  const reject = useRejectDwSuggestion(workspaceId);
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [rejecting, setRejecting] = useState<DwSuggestion | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const skipped = (
    <LayerSkippedSection
      workspaceId={workspaceId}
      layer={layer}
      source="dw_generation"
      run={lastRun}
      enabled={editable}
      canDismiss={canDecide}
    />
  );

  if (suggestions.isPending) {
    return <Loading label="Loading suggestions…" className="p-0" />;
  }
  if (suggestions.error) {
    return (
      <ErrorText>
        Could not load the suggestions: {suggestions.error.message}
      </ErrorText>
    );
  }
  const all = suggestions.data ?? [];
  if (all.length === 0) {
    return (
      <div className="flex flex-col gap-3">
        {skipped}
        <EmptyState icon={<Check />} title="No suggestions waiting">
          {lastRun
            ? `Everything from the run at ${time(lastRun)} was accepted or rejected. Rejected suggestions are not kept: a later run may suggest them again.`
            : `Press Generate ${LAYER_LABELS[layer]} layer. The AI's design lands here, one row per change, for you to accept or reject.`}
        </EmptyState>
      </div>
    );
  }
  const byId = new Map(all.map((s) => [s.id, s]));
  const dependents = (s: DwSuggestion): DwSuggestion[] => {
    const found = new Set<string>();
    let grew = true;
    while (grew) {
      grew = false;
      for (const other of all) {
        if (
          !found.has(other.id) &&
          other.depends_on.some((d) => d === s.id || found.has(d))
        ) {
          found.add(other.id);
          grew = true;
        }
      }
    }
    return all.filter((o) => found.has(o.id));
  };
  const needle = search.trim().toLowerCase();
  const list = all.filter(
    (s) =>
      matchesFilter(s, filter) &&
      (!needle || objectName(s).toLowerCase().includes(needle)),
  );
  const groups: [string, DwSuggestion[]][] = [];
  for (const s of list) {
    const key = `${s.object_layer}.${s.table_name}`;
    const group = groups.find(([k]) => k === key);
    if (group) {
      group[1].push(s);
    } else {
      groups.push([key, [s]]);
    }
  }

  const onReject = (s: DwSuggestion) => {
    if (dependents(s).length > 0) {
      setRejecting(s);
    } else {
      reject.mutate(s.id);
    }
  };

  return (
    <div className="flex flex-col gap-3">
      {skipped}
      <div className="flex flex-wrap items-center gap-3">
        <h2 className="m-0 text-base font-semibold">Suggestions</h2>
        <span className="text-sm text-subtle-foreground">
          Accept or reject each one. A new run replaces the ones still waiting.
        </span>
      </div>
      {(accept.isError || reject.isError || previewError) && (
        <ErrorText>
          {accept.error?.message ?? reject.error?.message ?? previewError}
        </ErrorText>
      )}
      <div className="overflow-x-auto rounded-pill">
        <div
          role="table"
          aria-label="Suggested changes"
          className="min-w-215 overflow-hidden rounded-pill border border-border bg-surface-raised"
        >
          <div
            role="row"
            className={cn(
              gridCols,
              "border-b border-border bg-surface px-5 py-2.5 text-xs font-medium text-muted-foreground",
            )}
          >
            <span role="columnheader">Change</span>
            <span role="columnheader">Object</span>
            <span role="columnheader">What changes</span>
            <span role="columnheader">Needs</span>
            <span role="columnheader">Decision</span>
          </div>
          {list.length === 0 ? (
            <p className="m-0 px-5 py-4 text-sm text-muted-foreground">
              No suggestion matches this filter.
            </p>
          ) : (
            groups.map(([key, items], index) => {
              const first = items[0];
              if (!first) {
                return null;
              }
              return (
                <Fragment key={key}>
                  <div
                    role="row"
                    className={cn(
                      "flex items-center gap-2 border-b border-border bg-surface px-5 py-2 text-sm [&_svg]:size-3.5",
                      index > 0 && "border-t",
                    )}
                  >
                    <span aria-hidden className="text-subtle-foreground">
                      {first.table_kind === "generated" ? (
                        <CalendarDays />
                      ) : (
                        <Table2 />
                      )}
                    </span>
                    <span className={cn(monoClasses, "font-medium")}>
                      {key}
                    </span>
                    <Badge>{KINDS[first.table_kind] ?? first.table_kind}</Badge>
                    <span className="text-subtle-foreground">
                      {first.table_exists ? "in the model" : "new"}
                    </span>
                    <span className="ms-auto text-subtle-foreground tabular-nums">
                      {plural(items.length, "suggestion", "suggestions")}
                    </span>
                  </div>
                  {items.map((s) => {
                    const blocked = s.depends_on
                      .map((d) => byId.get(d))
                      .filter((d): d is DwSuggestion => d !== undefined);
                    const isOpen = open.has(s.id);
                    const [typeLabel, typeVariant] = typeOf(s);
                    const stale = Boolean(s.out_of_date);
                    const cascade = s.removal?.also_removes.length ?? 0;
                    const acceptButton = (
                      <AcceptButton
                        workspaceId={workspaceId}
                        s={s}
                        accept={accept}
                        blocked={blocked.length > 0}
                        onPreviewError={setPreviewError}
                        type="button"
                        size="sm"
                        variant="secondary"
                        aria-disabled={blocked.length > 0 || undefined}
                        className={cn(
                          blocked.length > 0 && "cursor-not-allowed opacity-50",
                        )}
                        disabled={!canDecide || accept.isPending}
                      >
                        <Check aria-hidden />
                        {cascade > 0 ? `Accept all ${cascade + 1}` : "Accept"}
                      </AcceptButton>
                    );
                    return (
                      <Fragment key={s.id}>
                        <div
                          role="row"
                          aria-expanded={isOpen}
                          tabIndex={0}
                          onClick={(event) => {
                            if (
                              (event.target as HTMLElement).closest(
                                "[data-decision]",
                              )
                            ) {
                              return;
                            }
                            setOpen((o) => {
                              const next = new Set(o);
                              if (!next.delete(s.id)) {
                                next.add(s.id);
                              }
                              return next;
                            });
                          }}
                          onKeyDown={(event) => {
                            if (
                              event.key === "Enter" &&
                              event.target === event.currentTarget
                            ) {
                              event.currentTarget.click();
                            }
                          }}
                          className={cn(
                            gridCols,
                            "min-h-11 cursor-pointer border-b border-muted px-5 py-1.5 text-sm",
                            isOpen
                              ? "bg-primary-subtle"
                              : stale
                                ? "bg-surface hover:bg-muted"
                                : s.kind === "remove"
                                  ? "bg-danger-subtle hover:bg-muted"
                                  : "hover:bg-muted",
                          )}
                        >
                          <span
                            role="cell"
                            className="flex items-center gap-1.5"
                          >
                            <ChevronRight
                              aria-hidden
                              className={cn(
                                "size-3.5 text-subtle-foreground transition-transform",
                                isOpen && "rotate-90",
                              )}
                            />
                            <Badge variant={typeVariant}>{typeLabel}</Badge>
                          </span>
                          <span
                            role="cell"
                            className="flex min-w-0 flex-wrap items-center gap-1.5"
                          >
                            <span
                              className={cn(
                                monoClasses,
                                "break-all",
                                stale && "text-muted-foreground",
                              )}
                            >
                              {shortName(s)}
                            </span>
                            {s.overwrites && <Overwrites text={s.overwrites} />}
                            {!!s.review_flags?.length && (
                              <SuggestionWarning
                                reasons={s.review_flags.map((flag) => flag.message)}
                              />
                            )}
                          </span>
                          <span
                            role="cell"
                            className="min-w-0 text-muted-foreground"
                          >
                            {stale ? (
                              <span className="flex flex-col gap-1">
                                <span>
                                  Was: <WhatChanges s={s} dateLine={dateLine} />
                                </span>
                                <span className="text-xs text-subtle-foreground">
                                  {s.out_of_date} Reject it, or generate again.
                                </span>
                              </span>
                            ) : (
                              <WhatChanges s={s} dateLine={dateLine} />
                            )}
                          </span>
                          <span role="cell" className="min-w-0">
                            {blocked.length > 0 && !stale ? (
                              blocked.map((b, i) => (
                                <span key={b.id}>
                                  {i > 0 && ", "}
                                  <span
                                    className={cn(
                                      monoClasses,
                                      "text-subtle-foreground",
                                    )}
                                  >
                                    {shortName(b)}
                                  </span>
                                </span>
                              ))
                            ) : (
                              <span className="text-subtle-foreground">—</span>
                            )}
                          </span>
                          <span
                            role="cell"
                            data-decision
                            className="flex gap-1.5"
                          >
                            {stale ? null : blocked.length > 0 ? (
                              <Tooltip>
                                <TooltipTrigger asChild>
                                  {acceptButton}
                                </TooltipTrigger>
                                <TooltipContent className="border border-border bg-surface-raised p-3 leading-normal text-foreground shadow-overlay">
                                  Accept {blocked.map(shortName).join(", ")}{" "}
                                  first.
                                </TooltipContent>
                              </Tooltip>
                            ) : (
                              acceptButton
                            )}
                            <Button
                              type="button"
                              size="sm"
                              variant={stale ? "secondary" : "ghost"}
                              disabled={!canDecide || reject.isPending}
                              onClick={() => onReject(s)}
                            >
                              <X aria-hidden />
                              Reject
                            </Button>
                          </span>
                        </div>
                        {isOpen && (
                          <div className="flex flex-col gap-3 border-b border-border bg-surface py-4 ps-14 pe-5 text-sm">
                            <Detail s={s} blocked={blocked} />
                          </div>
                        )}
                      </Fragment>
                    );
                  })}
                </Fragment>
              );
            })
          )}
        </div>
      </div>
      <Dialog
        open={rejecting !== null}
        onOpenChange={(next) => !next && setRejecting(null)}
      >
        {rejecting && (
          <DialogContent className="w-[min(520px,calc(100%-2rem))]">
            <DialogHeader>
              <DialogTitle>
                Reject{" "}
                <span className={monoClasses}>{objectName(rejecting)}</span>?
              </DialogTitle>
              <DialogDescription>
                These suggestions need it, so they are rejected too:
              </DialogDescription>
            </DialogHeader>
            <ul className={cn(monoClasses, "m-0 list-disc ps-5")}>
              {dependents(rejecting).map((d) => (
                <li key={d.id}>{rowTitle(d)}</li>
              ))}
            </ul>
            <p className="m-0 text-xs text-subtle-foreground">
              Rejected suggestions are not kept. A later run may suggest them
              again.
            </p>
            <DialogFooter>
              <DialogClose asChild>
                <Button type="button">Cancel</Button>
              </DialogClose>
              <Button
                type="button"
                variant="primary"
                onClick={() => {
                  reject.mutate(rejecting.id);
                  setRejecting(null);
                }}
              >
                Reject {dependents(rejecting).length + 1} suggestions
              </Button>
            </DialogFooter>
          </DialogContent>
        )}
      </Dialog>
    </div>
  );
}

function value(field: string, v: unknown): ReactNode {
  if (v === null || v === undefined || v === "") {
    return "—";
  }
  if (field === "scd_type" || field === "scd_type_override") {
    return `SCD ${String(v)}`;
  }
  if (field === "description" || field === "grain") {
    return `“${String(v)}”`;
  }
  if (field === "fact_type") {
    return FACT_TYPE_LABELS[v as keyof typeof FACT_TYPE_LABELS] ?? String(v);
  }
  if (field === "additivity") {
    return ADDITIVITY_LABELS[v as keyof typeof ADDITIVITY_LABELS] ?? String(v);
  }
  if (typeof v === "boolean") {
    return v ? "yes" : "no";
  }
  if (field === "data_type") {
    return (
      <span className={monoClasses}>
        {typeText(v as Parameters<typeof typeText>[0])}
      </span>
    );
  }
  return <span className={monoClasses}>{String(v)}</span>;
}

const CASCADE = /^(Column|Index|Foreign key|Mapping of|KPI link) (.+)$/;

/** One "Also removes" chip; a KPI link's is danger. */
function AlsoChip({
  children,
  mono = false,
  danger = false,
}: {
  children: ReactNode;
  mono?: boolean;
  danger?: boolean;
}) {
  return (
    <span
      className={cn(
        "rounded-md px-1.5 py-0.5",
        mono && monoClasses,
        danger
          ? "bg-danger-subtle text-danger-strong"
          : "border border-border bg-surface-raised",
      )}
    >
      {children}
    </span>
  );
}

/**
 * The "Also removes" chips: each foreign key by name, the columns, indexes and mappings
 * counted, and the KPI links with their KPIs. A line DAWAM doesn't know reads as it is.
 */
function AlsoChips({ lines }: { lines: readonly string[] }) {
  const of = (kind: string) =>
    lines.flatMap((line) => {
      const match = CASCADE.exec(line);
      return match?.[1] === kind ? [match[2]!] : [];
    });
  const kpis = [...new Set(of("KPI link").map((l) => l.split(" → ")[0]))];
  const counted: [number, string, string][] = [
    [of("Column").length, "column", "columns"],
    [of("Index").length, "index", "indexes"],
    [of("Mapping of").length, "mapping", "mappings"],
  ];
  return (
    <span className="flex flex-wrap gap-1.5">
      {of("Foreign key").map((fk) => (
        <AlsoChip key={fk} mono>
          {`${fk.replace(/^(core|mart)\./, "")} (FK)`}
        </AlsoChip>
      ))}
      {counted.map(
        ([n, one, many]) =>
          n > 0 && <AlsoChip key={one}>{plural(n, one, many)}</AlsoChip>,
      )}
      {kpis.length > 0 && (
        <AlsoChip danger>
          {`${plural(of("KPI link").length, "KPI link", "KPI links")}: ${kpis.join(", ")}`}
        </AlsoChip>
      )}
      {lines
        .filter((line) => !CASCADE.test(line))
        .map((line) => (
          <AlsoChip key={line}>{line}</AlsoChip>
        ))}
    </span>
  );
}

function Removal({ s }: { s: DwSuggestion }) {
  const removal = s.removal;
  if (!removal) {
    return null;
  }
  return (
    <span className="flex flex-col gap-1.5">
      {removal.reason && <span>Why: {removal.reason}</span>}
      {removal.also_removes.length > 0 && (
        <>
          <span className="font-medium text-foreground">Also removes</span>
          <AlsoChips lines={removal.also_removes} />
        </>
      )}
      {!s.column_name && !s.index && (
        <span className="text-xs text-subtle-foreground">
          The table goes to the Deleted list for you to confirm.
        </span>
      )}
    </span>
  );
}

function WhatChanges({ s, dateLine }: { s: DwSuggestion; dateLine: string }) {
  if (s.kind === "remove") {
    return <Removal s={s} />;
  }
  if (s.kind === "date") {
    return <>{dateLine}</>;
  }
  if (s.kind === "table" && s.table) {
    const t = s.table;
    return (
      <>
        {KINDS[t.kind] ?? t.kind} ·{" "}
        {t.kind === "fact" ? t.grain : `SCD ${t.scd_type ?? 1}`} ·{" "}
        {plural(t.columns.length, "column", "columns")}
        {(t.indexes ?? []).length > 0 &&
          ` · ${plural((t.indexes ?? []).length, "index", "indexes")}`}
        {t.is_aggregate ? " · aggregate" : ""}
      </>
    );
  }
  if (s.kind === "index" && s.index) {
    return (
      <>
        On <span className={monoClasses}>({s.index.columns.join(", ")})</span>
        {s.index.why && ` · ${s.index.why}`}
      </>
    );
  }
  if (s.kind === "column" && s.column) {
    const c = s.column;
    return (
      <>
        <span className={monoClasses}>
          {typeText(c.data_type as Parameters<typeof typeText>[0])}
        </span>{" "}
        · {ROLES[c.role]?.[0] ?? c.role}
        {c.references && (
          <>
            {" "}
            → <span className={monoClasses}>{c.references}</span>
          </>
        )}
      </>
    );
  }
  return (
    <>
      {s.changes.map((c, i) => (
        <span key={c.field}>
          {i > 0 && "; "}
          {FIELDS[c.field] ?? c.field}:{" "}
          <span className="text-subtle-foreground line-through">
            {value(c.field, c.current)}
          </span>{" "}
          → {value(c.field, c.suggested)}
        </span>
      ))}
    </>
  );
}

function Fact({
  label,
  children,
  mono = false,
}: {
  label: string;
  children: ReactNode;
  mono?: boolean;
}) {
  return (
    <dl className="m-0">
      <dt className="text-xs font-medium text-subtle-foreground">{label}</dt>
      <dd className={cn("mt-0.5", mono && monoClasses)}>{children}</dd>
    </dl>
  );
}

/** One column of an index, with its place in the index's order. */
export function ColumnChip({ n, name }: { n: number; name: string }) {
  return (
    <span className="inline-flex h-5.5 items-center gap-1 rounded-md bg-muted px-1.5 text-xs">
      <span className="font-medium text-subtle-foreground tabular-nums">
        {n}
      </span>
      <span className={monoClasses}>{name}</span>
    </span>
  );
}

function columnDetails(c: SuggestedColumn): ReactNode {
  const parts: ReactNode[] = [
    c.additivity &&
      (ADDITIVITY_LABELS[c.additivity as keyof typeof ADDITIVITY_LABELS] ??
        c.additivity),
    c.references && (
      <>
        → <span className={monoClasses}>{c.references}</span>
        {c.role_name ? ` (${c.role_name})` : ""}
      </>
    ),
    c.lookup.length > 0 && (
      <>
        lookup on <span className={monoClasses}>{c.lookup.join(", ")}</span>
      </>
    ),
    c.dawam && "added by DAWAM",
  ].filter(Boolean);
  if (parts.length === 0) {
    return "—";
  }
  return parts.map((part, i) => (
    <Fragment key={i}>
      {i > 0 && " · "}
      {part}
    </Fragment>
  ));
}

function Detail({ s, blocked }: { s: DwSuggestion; blocked: DwSuggestion[] }) {
  if ((s.kind === "table" || s.kind === "date") && s.table) {
    const t = s.table;
    return (
      <>
        <div className="flex flex-wrap gap-6">
          <Fact label={t.kind === "fact" ? "Grain" : "Description"}>
            {(t.kind === "fact" ? t.grain : t.description) || "—"}
          </Fact>
          {t.fact_type && (
            <Fact label="Fact type">
              {FACT_TYPE_LABELS[t.fact_type as keyof typeof FACT_TYPE_LABELS] ??
                t.fact_type}
            </Fact>
          )}
          {t.kind === "dimension" && (
            <Fact label="History">{SCD[t.scd_type ?? 1]}</Fact>
          )}
        </div>
        {t.columns.length > 0 && (
          <div className="overflow-hidden rounded-lg border border-border bg-surface-raised">
            <div
              className={cn(
                miniGrid,
                "border-b border-border px-3.5 py-2 text-xs font-medium text-muted-foreground",
              )}
            >
              <span className={miniSpans[0]}>Column</span>
              <span className={miniSpans[1]}>Type</span>
              <span className={miniSpans[2]}>Role</span>
              <span className={miniSpans[3]}>Details</span>
            </div>
            {t.columns.map((c) => {
              const [roleLabel, roleVariant] = ROLES[c.role] ?? [
                c.role,
                "neutral",
              ];
              return (
                <div
                  key={c.name}
                  className={cn(
                    miniGrid,
                    "min-h-8 border-b border-muted px-3.5 py-0.5 last:border-b-0",
                    c.dawam && "text-muted-foreground",
                  )}
                >
                  <span className={cn(miniSpans[0], monoClasses, "break-all")}>
                    {c.name}
                  </span>
                  <span
                    className={cn(
                      miniSpans[1],
                      monoClasses,
                      "text-muted-foreground",
                    )}
                  >
                    {typeText(c.data_type as Parameters<typeof typeText>[0])}
                  </span>
                  <span className={miniSpans[2]}>
                    <Badge variant={roleVariant}>{roleLabel}</Badge>
                  </span>
                  <span className={cn(miniSpans[3], "text-muted-foreground")}>
                    {columnDetails(c)}
                  </span>
                </div>
              );
            })}
          </div>
        )}
        {(t.indexes ?? []).length > 0 && (
          <div className="overflow-hidden rounded-lg border border-border bg-surface-raised">
            <div
              className={cn(
                miniGrid,
                "border-b border-border px-3.5 py-2 text-xs font-medium text-muted-foreground",
              )}
            >
              <span className={indexSpans[0]}>Index</span>
              <span className={indexSpans[1]}>Columns</span>
              <span className={indexSpans[2]}>Why</span>
            </div>
            {(t.indexes ?? []).map((i) => (
              <div
                key={i.name}
                className={cn(
                  miniGrid,
                  "min-h-8 border-b border-muted px-3.5 py-0.5 last:border-b-0",
                )}
              >
                <span className={cn(indexSpans[0], monoClasses, "break-all")}>
                  {i.name}
                </span>
                <span
                  className={cn(
                    indexSpans[1],
                    monoClasses,
                    "text-muted-foreground",
                  )}
                >
                  ({i.columns.join(", ")})
                </span>
                <span className={cn(indexSpans[2], "text-muted-foreground")}>
                  {i.why || "—"}
                </span>
              </div>
            ))}
          </div>
        )}
        {t.columns.some((c) => c.lookup.length > 0) && (
          <p className="m-0 text-xs text-subtle-foreground">
            Accepting also writes the lookups to {LAYER_LABELS[s.object_layer]}{" "}
            › Mappings.
          </p>
        )}
      </>
    );
  }
  if (s.kind === "index" && s.index) {
    return (
      <>
        <div className="flex flex-wrap gap-6">
          <Fact label="Name" mono>
            {s.index.name}
          </Fact>
          <Fact label="Columns, in order">
            <span className="flex flex-wrap gap-1">
              {s.index.columns.map((name, i) => (
                <ColumnChip key={name} n={i + 1} name={name} />
              ))}
            </span>
          </Fact>
          <Fact label="Why">{s.index.why || "—"}</Fact>
        </div>
        <p className="m-0 text-xs text-subtle-foreground">
          {blocked[0] ? (
            <>
              Needs <span className={monoClasses}>{shortName(blocked[0])}</span>
              , which is still waiting. Accept it first, or rejecting it rejects
              this too.
            </>
          ) : (
            "DAWAM names it from the table and its columns. A later run never suggests removing an index."
          )}
        </p>
      </>
    );
  }
  if (s.kind === "column" && s.column) {
    const c = s.column;
    return (
      <>
        <div className="flex flex-wrap gap-6">
          <Fact label="Column" mono>
            {c.name}
          </Fact>
          <Fact label="Type" mono>
            {typeText(c.data_type as Parameters<typeof typeText>[0])}
          </Fact>
          <Fact label="Role">{ROLES[c.role]?.[0] ?? c.role}</Fact>
          {c.references && (
            <Fact label="References" mono>
              {c.references}
            </Fact>
          )}
          {c.lookup.length > 0 && (
            <Fact label="Lookup" mono>
              {c.lookup.join(", ")}
            </Fact>
          )}
        </div>
        {blocked[0] && (
          <p className="m-0 text-xs text-subtle-foreground">
            Needs{" "}
            <span className={monoClasses}>
              {blocked[0].column_name ?? blocked[0].table_name}
            </span>
            , which is still waiting. Accept it first, or rejecting it rejects
            this too.
          </p>
        )}
      </>
    );
  }
  if (s.kind === "remove") {
    return (
      <p className="m-0 text-xs text-subtle-foreground">
        {s.out_of_date
          ? `${s.out_of_date} Reject it, or generate again.`
          : "Accepting removes it and everything listed with it, as the model is then. Mappings and KPI links that use them go too."}
      </p>
    );
  }
  const mine = Boolean(s.overwrites);
  const byHand = s.overwrites === "Made by hand";
  const mono = s.changes.some((c) => ["name", "data_type"].includes(c.field));
  const shown = (field: string, v: unknown) =>
    field === "scd_type" ? (SCD[v as number] ?? String(v)) : value(field, v);
  return (
    <>
      <div className="grid max-w-215 grid-cols-[minmax(0,1fr)_1.75rem_minmax(0,1fr)] items-stretch gap-2.5">
        <div
          className={cn(
            "flex flex-col gap-1 rounded-lg border bg-surface-raised px-3 py-2.5",
            mine ? "border-primary" : "border-border",
          )}
        >
          <span className="text-xs font-medium text-subtle-foreground">
            {mine
              ? `Your value · ${byHand ? "made by hand" : "edited by you"}`
              : "Current value"}
          </span>
          {s.changes.map((c) => (
            <span key={c.field} className={cn(mono && monoClasses)}>
              {s.changes.length > 1 && `${FIELDS[c.field] ?? c.field}: `}
              {shown(c.field, c.current)}
            </span>
          ))}
        </div>
        <div
          aria-hidden
          className="grid place-items-center text-subtle-foreground"
        >
          <ArrowRight className="size-4" />
        </div>
        <div className="flex flex-col gap-1 rounded-lg border border-border bg-surface-raised px-3 py-2.5">
          <span className="text-xs font-medium text-subtle-foreground">
            The AI suggests
          </span>
          {s.changes.map((c) => (
            <span key={c.field} className={cn(mono && monoClasses)}>
              {s.changes.length > 1 && `${FIELDS[c.field] ?? c.field}: `}
              {shown(c.field, c.suggested)}
            </span>
          ))}
        </div>
      </div>
      <p className="m-0 text-xs text-subtle-foreground">
        {s.out_of_date
          ? `${s.out_of_date} Reject it, or generate again.`
          : mine
            ? `${s.overwrites}. Accepting replaces your value. Rejecting keeps it; this row is simply removed.`
            : "You never edited this field, so the AI may change it, but only if you accept."}
        {s.changes.some((c) => c.field === "name") &&
          " Mappings that read this column follow the rename."}
      </p>
    </>
  );
}
