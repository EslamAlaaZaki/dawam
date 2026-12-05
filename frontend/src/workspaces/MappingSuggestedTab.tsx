"use client";

import {
  AlertCircle,
  ArrowRight,
  Check,
  ChevronRight,
  Search,
  Table2,
  X,
} from "lucide-react";
import { Fragment, useState, type ReactNode } from "react";

import type { ModelLayer } from "../api/dwGeneration";
import {
  useAcceptMappingSuggestion,
  useRejectMappingSuggestion,
  type MappingSuggestion,
  type SuggestedMapping,
  type SuggestedRule,
} from "../api/mappingDrafts";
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
import {
  ChangeKindsTip,
  FromTip,
  MappingTip,
  MappingTypeBadge,
  NeedsTip,
} from "./mappingTips";
import { EmptyState, monoClasses } from "./parts";
import { LayerSkippedSection, Overwrites } from "./SuggestedParts";

type Kind = MappingSuggestion["kind"];
export type MappingSuggestedFilter = "all" | Kind;

const plural = (n: number, one: string, many: string) =>
  `${n} ${n === 1 ? one : many}`;

const LAYERS: Record<ModelLayer, string> = { core: "Core", mart: "Mart" };

type TypeVariant = "success" | "neutral" | "warning" | "info";

const TYPES: Record<Kind, [string, TypeVariant]> = {
  branch: ["New branch", "success"],
  mapping: ["New mapping", "success"],
  rule: ["Table rule", "info"],
  change: ["Change", "neutral"],
};

/** The Change cell's badge: the row's kind, or Out of date. */
function typeOf(s: MappingSuggestion): [string, TypeVariant] {
  if (s.out_of_date) {
    return ["Out of date", "warning"];
  }
  // A row stored as a conflict, before that type was removed, reads as a change.
  return TYPES[s.kind] ?? TYPES.change;
}

const FILTERS: [MappingSuggestedFilter, string][] = [
  ["all", "All"],
  ["branch", "New branches"],
  ["mapping", "New mappings"],
  ["rule", "Table rules"],
  ["change", "Changes"],
];

const KINDS: Record<string, string> = {
  fact: "Fact",
  dimension: "Dimension",
  bridge: "Bridge",
  generated: "Generated",
};

/** The Change | Object | What changes | Needs | Decision grid. */
const gridCols =
  "grid grid-cols-[8rem_minmax(0,1.3fr)_minmax(0,2fr)_minmax(0,1fr)_10rem] items-center gap-3";
/** A new branch's columns, in a row's detail. */
const miniCols =
  "grid grid-cols-[minmax(0,1fr)_7.5rem_minmax(0,2fr)] items-center gap-3";

const matchesFilter = (s: MappingSuggestion, filter: MappingSuggestedFilter) =>
  filter === "all" || s.kind === filter;

const isRule = (s: MappingSuggestion) =>
  s.kind !== "branch" && s.column_name === null;

/** What a mapping reads: its SQL, or a lookup's natural-key inputs. */
function fromOf(
  m: Pick<SuggestedMapping, "mapping_type" | "sql_expression" | "lookup">,
): string {
  if (m.mapping_type === "not_in_branch") {
    return "NULL";
  }
  if (m.mapping_type === "lookup" && m.lookup) {
    const inputs = (m.lookup.nk_inputs as string[] | undefined) ?? [];
    return `on ${inputs.join(", ")}`;
  }
  return m.sql_expression;
}

const searchText = (s: MappingSuggestion) =>
  `${s.layer}.${s.table_name}.${s.branch_name ?? ""}.${s.column_name ?? ""}`.toLowerCase();

/** The tools of the Suggested tab, beside the tabs: search, and the change filters. */
export function MappingSuggestedTools({
  suggestions,
  filter,
  onFilter,
  search,
  onSearch,
}: {
  suggestions: MappingSuggestion[];
  filter: MappingSuggestedFilter;
  onFilter: (filter: MappingSuggestedFilter) => void;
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
          placeholder="A table, branch or column"
          className="h-8 ps-8 text-sm"
          value={search}
          onChange={(event) => onSearch(event.target.value)}
        />
      </div>
      <div
        role="group"
        aria-label="Show"
        className="flex flex-wrap gap-0.5 rounded-lg bg-muted p-0.5"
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
 * Mappings > Suggested: what the AI's mapping drafts of the Layer propose, one row per change,
 * grouped by table, for owners and editors to accept or reject. A table rule needs the new
 * branches it combines, so it can't be accepted before them; rejecting a branch rejects the
 * rows that need it, after a confirmation.
 */
export function MappingSuggestedTab({
  workspaceId,
  layer,
  suggestions,
  filter,
  search,
  lastRun,
  lastTable,
  canDecide,
  editable,
}: {
  workspaceId: string;
  layer: ModelLayer;
  suggestions: {
    data?: MappingSuggestion[];
    isPending: boolean;
    error: Error | null;
  };
  filter: MappingSuggestedFilter;
  search: string;
  /** When the Layer's last run finished, if it succeeded. */
  lastRun: string | null;
  /** That run's table, for a one-table run. */
  lastTable: string | null;
  /** False in an archived Workspace: the rows show but cannot be decided. */
  canDecide: boolean;
  /** The member may edit the DW schema: only then is the Skipped list read. */
  editable: boolean;
}) {
  const accept = useAcceptMappingSuggestion(workspaceId);
  const reject = useRejectMappingSuggestion(workspaceId);
  const [open, setOpen] = useState<Set<string>>(new Set());
  const [rejecting, setRejecting] = useState<MappingSuggestion | null>(null);
  const skipped = (
    <LayerSkippedSection
      workspaceId={workspaceId}
      layer={layer}
      source="mapping"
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
      <Alert>Could not load the suggestions: {suggestions.error.message}</Alert>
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
            : `Press Draft ${LAYERS[layer]} mappings. The AI's mappings land here, one row per change, for you to accept or reject.`}
        </EmptyState>
      </div>
    );
  }
  const byId = new Map(all.map((s) => [s.id, s]));
  const dependents = (s: MappingSuggestion): MappingSuggestion[] => {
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
      matchesFilter(s, filter) && (!needle || searchText(s).includes(needle)),
  );
  const groups: [string, MappingSuggestion[]][] = [];
  for (const s of list) {
    const group = groups.find(([id]) => id === s.table_id);
    if (group) {
      group[1].push(s);
    } else {
      groups.push([s.table_id, [s]]);
    }
  }

  const onReject = (s: MappingSuggestion) => {
    if (dependents(s).length > 0) {
      setRejecting(s);
    } else {
      reject.mutate(s.id);
    }
  };
  const failed = accept.error ?? reject.error;

  return (
    <div className="flex flex-col gap-3">
      {skipped}
      <p className="m-0 text-sm text-muted-foreground">
        From the{" "}
        {lastTable && (
          <>
            <span className={monoClasses}>{lastTable}</span>{" "}
          </>
        )}
        run at {lastRun ? time(lastRun) : "—"} · {all.length} waiting · accepted
        rows apply at once and stay editable in Mappings. A new run replaces
        what is still waiting here.
      </p>
      {failed && <Alert>{failed.message}</Alert>}
      <div className="overflow-x-auto rounded-pill">
        <div
          role="table"
          aria-label="Suggested mappings"
          className="min-w-220 overflow-hidden rounded-pill border border-border bg-surface-raised"
        >
          <div
            role="row"
            className={cn(
              gridCols,
              "border-b border-border bg-surface px-5 py-2.5 text-xs font-medium text-muted-foreground",
            )}
          >
            <span role="columnheader" className="inline-flex items-center">
              Change
              <ChangeKindsTip />
            </span>
            <span role="columnheader">Object</span>
            <span role="columnheader">What changes</span>
            <span role="columnheader" className="inline-flex items-center">
              Needs
              <NeedsTip />
            </span>
            <span role="columnheader" className="text-end">
              Decision
            </span>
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
                      <Table2 />
                    </span>
                    <span className={cn(monoClasses, "font-medium")}>
                      {first.layer}.{first.table_name}
                    </span>
                    <Badge>{KINDS[first.table_kind] ?? first.table_kind}</Badge>
                    <span className="text-subtle-foreground">
                      {first.branch_count > 0
                        ? `${plural(first.branch_count, "branch", "branches")} today`
                        : "no branch yet"}
                    </span>
                    <span className="ms-auto text-subtle-foreground tabular-nums">
                      {plural(items.length, "suggestion", "suggestions")}
                    </span>
                  </div>
                  {items.map((s) => {
                    const blocked = s.depends_on
                      .map((d) => byId.get(d))
                      .filter((d): d is MappingSuggestion => d !== undefined);
                    const isOpen = open.has(s.id);
                    const [typeLabel, typeVariant] = typeOf(s);
                    const stale = Boolean(s.out_of_date);
                    const acceptButton = (
                      <Button
                        type="button"
                        size="sm"
                        variant="secondary"
                        aria-disabled={blocked.length > 0 || undefined}
                        className={cn(
                          blocked.length > 0 && "cursor-not-allowed opacity-50",
                        )}
                        disabled={!canDecide || accept.isPending}
                        onClick={() => {
                          if (blocked.length === 0) {
                            accept.mutate(s.id);
                          }
                        }}
                      >
                        <Check aria-hidden />
                        Accept
                      </Button>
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
                            <ObjectCell s={s} />
                            {s.overwrites && <Overwrites text={s.overwrites} />}
                          </span>
                          <span
                            role="cell"
                            className="flex min-w-0 flex-wrap items-center gap-1.5"
                          >
                            {stale ? (
                              <span className="flex flex-col gap-1">
                                <span className="flex flex-wrap items-center gap-1.5">
                                  Was: <WhatChanges s={s} />
                                </span>
                                <span className="text-xs text-subtle-foreground">
                                  {s.out_of_date} Reject it, or redraft the
                                  table.
                                </span>
                              </span>
                            ) : (
                              <WhatChanges s={s} />
                            )}
                          </span>
                          <span role="cell" className="min-w-0">
                            {blocked.length > 0 && !stale ? (
                              blocked.map((b, i) => (
                                <span key={b.id}>
                                  {i > 0 && ", "}
                                  <span className={monoClasses}>
                                    {b.branch_name}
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
                            className="flex justify-end gap-1.5"
                          >
                            {stale ? null : blocked.length > 0 ? (
                              <Tooltip>
                                <TooltipTrigger asChild>
                                  {acceptButton}
                                </TooltipTrigger>
                                <TooltipContent className="border border-border bg-surface-raised p-3 leading-normal text-foreground shadow-overlay">
                                  Accept{" "}
                                  {blocked
                                    .map((b) => `branch ${b.branch_name}`)
                                    .join(" and ")}{" "}
                                  first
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
                            <Detail s={s} />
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
                Reject branch{" "}
                <span className={monoClasses}>{rejecting.branch_name}</span>?
              </DialogTitle>
              <DialogDescription>
                These suggestions need it, so they are rejected too:
              </DialogDescription>
            </DialogHeader>
            <ul className="m-0 list-disc ps-5 text-sm">
              {dependents(rejecting).map((d) => (
                <li key={d.id}>
                  {typeOf(d)[0]} of{" "}
                  <span className={monoClasses}>
                    {d.layer}.{d.table_name}
                  </span>
                </li>
              ))}
            </ul>
            <p className="m-0 text-xs text-subtle-foreground">
              Nothing is remembered: a later run may suggest them again.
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
                Reject {dependents(rejecting).length + 1}
              </Button>
            </DialogFooter>
          </DialogContent>
        )}
      </Dialog>
    </div>
  );
}

function Alert({ children }: { children: ReactNode }) {
  return (
    <p
      role="alert"
      className="m-0 flex items-start gap-2 rounded-lg border border-danger bg-danger-subtle px-3 py-2.5 text-sm text-danger-strong"
    >
      <AlertCircle aria-hidden className="mt-0.5 size-3.5 shrink-0" />
      {children}
    </p>
  );
}

function KeyBadges({ keys }: { keys: string[] }) {
  return (
    <>
      {keys.map((key) => (
        <Badge key={key} variant="accent" className={monoClasses}>
          {key}
        </Badge>
      ))}
    </>
  );
}

function ObjectCell({ s }: { s: MappingSuggestion }) {
  if (s.kind === "branch") {
    return (
      <>
        <span className={cn(monoClasses, "break-all")}>{s.branch_name}</span>
        <span className="text-subtle-foreground">branch</span>
      </>
    );
  }
  if (isRule(s)) {
    return <span>Integration rule, match keys</span>;
  }
  return (
    <>
      <span className={cn(monoClasses, "break-all")}>{s.column_name}</span>
      <span className="text-subtle-foreground">
        in <span className={monoClasses}>{s.branch_name}</span>
      </span>
    </>
  );
}

function WhatChanges({ s }: { s: MappingSuggestion }) {
  if (s.kind === "branch" && s.branch) {
    const mapped = s.branch.columns.filter(
      (c) => c.mapping_type !== "unmapped",
    );
    const lookups = mapped.filter((c) => c.mapping_type === "lookup").length;
    return (
      <>
        <span className={monoClasses}>
          FROM {s.branch.driving_input.split(" ")[0]}
        </span>
        <span className="text-subtle-foreground">
          · {plural(mapped.length, "column", "columns")}
          {lookups > 0 && `, ${plural(lookups, "lookup", "lookups")}`}
          {s.branch.group_by && ", GROUP BY"}
        </span>
      </>
    );
  }
  if (s.kind === "rule" && s.rule) {
    return (
      <>
        <span>Match on</span>
        <KeyBadges keys={s.rule.match_keys} />
        <span className="text-subtle-foreground">· integration rule</span>
      </>
    );
  }
  if (isRule(s)) {
    return (
      <span>{s.overwrites ? "You edited the rule" : "Rule rewritten"}</span>
    );
  }
  const next = s.mapping;
  if (!next) {
    return null;
  }
  if (s.kind === "mapping") {
    return (
      <>
        <MappingTypeBadge type={next.mapping_type} />
        <span className={cn(monoClasses, "break-all")}>{fromOf(next)}</span>
      </>
    );
  }
  const before =
    (s.current?.mapping_type as string | undefined) ?? next.mapping_type;
  return before !== next.mapping_type ? (
    <>
      <MappingTypeBadge type={before} />
      <ArrowRight aria-hidden className="size-3.5 text-subtle-foreground" />
      <MappingTypeBadge type={next.mapping_type} />
      <span className="text-subtle-foreground">expression</span>
    </>
  ) : (
    <>
      <MappingTypeBadge type={next.mapping_type} />
      <span className="text-subtle-foreground">expression</span>
    </>
  );
}

function RuleFacts({ rule }: { rule: SuggestedRule }) {
  return (
    <div className="grid grid-cols-1 gap-6 sm:grid-cols-[minmax(0,3fr)_minmax(0,1fr)]">
      <dl className="m-0">
        <dt className="text-xs font-medium text-subtle-foreground">
          Integration rule
        </dt>
        <dd className="m-0 mt-1">{rule.integration_rule ?? "—"}</dd>
      </dl>
      <dl className="m-0">
        <dt className="text-xs font-medium text-subtle-foreground">
          {rule.match_keys.length === 1 ? "Match key" : "Match keys"}
        </dt>
        <dd className="m-0 mt-1 flex flex-wrap gap-1.5">
          <KeyBadges keys={rule.match_keys} />
        </dd>
      </dl>
    </div>
  );
}

function Value({
  s,
  value,
}: {
  s: MappingSuggestion;
  value: Record<string, unknown>;
}) {
  if (isRule(s)) {
    const keys = (value.match_keys as string[] | undefined) ?? [];
    return (
      <>
        <span>
          {(value.integration_rule as string | null | undefined) ?? "—"}
        </span>
        <span className="flex flex-wrap gap-1.5">
          <KeyBadges keys={keys} />
        </span>
      </>
    );
  }
  const mapping = value as unknown as SuggestedMapping;
  return (
    <>
      <span>
        <MappingTypeBadge type={mapping.mapping_type} />
      </span>
      <span className={cn(monoClasses, "break-all")}>{fromOf(mapping)}</span>
    </>
  );
}

/** The clause keywords of a branch's SQL, set off in the primary colour as in the prototype. */
const SQL_KEYWORDS =
  /\b(LEFT JOIN|INNER JOIN|JOIN|FROM|ON|WHERE|GROUP BY|HAVING)\b/g;

function SqlText({ text }: { text: string }) {
  return (
    <>
      {text.split(SQL_KEYWORDS).map((part, i) =>
        i % 2 === 1 ? (
          <strong key={i} className="font-semibold text-primary">
            {part}
          </strong>
        ) : (
          part
        ),
      )}
    </>
  );
}

function Detail({ s }: { s: MappingSuggestion }) {
  if (s.kind === "branch" && s.branch) {
    const b = s.branch;
    const lines = [
      `FROM ${b.driving_input}`,
      b.joins,
      b.filters && `WHERE ${b.filters}`,
      b.group_by && `GROUP BY ${b.group_by}`,
      b.having && `HAVING ${b.having}`,
    ].filter(Boolean);
    return (
      <>
        <pre
          className={cn(
            monoClasses,
            "m-0 rounded-lg border border-border bg-surface-raised px-3.5 py-2.5 text-xs break-words whitespace-pre-wrap text-muted-foreground",
          )}
        >
          <SqlText text={lines.join("\n")} />
        </pre>
        <div className="overflow-hidden rounded-lg border border-border bg-surface-raised">
          <div
            className={cn(
              miniCols,
              "border-b border-border px-3.5 py-2 text-xs font-medium text-muted-foreground",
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
          </div>
          {b.columns.map((c) => (
            <div
              key={c.column_name}
              className={cn(
                miniCols,
                "min-h-8.5 border-b border-muted px-3.5 py-0.5 last:border-b-0",
              )}
            >
              <span className="flex min-w-0 flex-wrap items-center gap-1.5">
                <span className={cn(monoClasses, "break-all")}>
                  {c.column_name}
                </span>
                <span
                  className={cn(monoClasses, "text-xs text-subtle-foreground")}
                >
                  {typeText(c.data_type as Parameters<typeof typeText>[0])}
                </span>
              </span>
              <span>
                <MappingTypeBadge type={c.mapping_type} />
              </span>
              <span className={cn(monoClasses, "break-all")}>
                {c.mapping_type === "unmapped" ? (
                  <span className="text-subtle-foreground">—</span>
                ) : (
                  fromOf(c)
                )}
              </span>
            </div>
          ))}
        </div>
        <span className="text-xs text-subtle-foreground">
          DAWAM&apos;s system columns (keys, history, audit) are mapped by DAWAM
          and are not part of the suggestion. Accept adds the branch with every
          mapping above.
        </span>
      </>
    );
  }
  if (s.kind === "mapping" && s.mapping) {
    return (
      <>
        <div className="flex flex-wrap items-center gap-1.5">
          <MappingTypeBadge type={s.mapping.mapping_type} />
          <span className={cn(monoClasses, "break-all")}>
            {fromOf(s.mapping)}
          </span>
        </div>
        <span className="text-xs text-subtle-foreground">
          Fills a column that is unmapped in the{" "}
          <span className={monoClasses}>{s.branch_name}</span> branch.
        </span>
      </>
    );
  }
  if (s.kind === "rule" && s.rule) {
    return (
      <>
        <RuleFacts rule={s.rule} />
        <span className="text-xs text-subtle-foreground">
          Applies to the whole table, across its branches.
          {s.depends_on.length > 0 &&
            " It needs the branches it combines, so accept those first."}
        </span>
      </>
    );
  }
  const now = s.current ?? {};
  const next = (isRule(s) ? s.rule : s.mapping) as unknown as Record<
    string,
    unknown
  > | null;
  if (!next) {
    return null;
  }
  const conflict = Boolean(s.overwrites);
  const byHand = s.overwrites === "Made by hand";
  return (
    <>
      <div className="grid max-w-225 grid-cols-[minmax(0,1fr)_1.75rem_minmax(0,1fr)] items-stretch gap-2.5">
        <div
          className={cn(
            "flex flex-col gap-1.5 rounded-lg border bg-surface-raised px-3 py-2.5",
            conflict ? "border-primary" : "border-border",
          )}
        >
          <span className="text-xs font-medium text-subtle-foreground">
            {conflict
              ? `Yours · ${byHand ? "made by hand" : "edited by you"}`
              : "Now · written by the AI"}
          </span>
          <Value s={s} value={now} />
        </div>
        <span
          aria-hidden
          className="grid place-items-center text-subtle-foreground"
        >
          <ArrowRight className="size-4" />
        </span>
        <div className="flex flex-col gap-1.5 rounded-lg border border-border bg-surface-raised px-3 py-2.5">
          <span className="text-xs font-medium text-subtle-foreground">
            {conflict ? "The AI's suggestion" : "Suggested"}
          </span>
          <Value s={s} value={next} />
        </div>
      </div>
      <span className="text-xs text-subtle-foreground">
        {s.out_of_date
          ? `${s.out_of_date} Reject it, or redraft the table.`
          : conflict
            ? `${s.overwrites}. Accept replaces your value with the AI's. Reject keeps yours; a later run may suggest it again.`
            : "Nobody edited this since the AI wrote it, so the AI may change it, but only if you accept."}
      </span>
    </>
  );
}
