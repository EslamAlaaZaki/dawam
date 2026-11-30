"use client";

import {
  ArrowRight,
  CircleCheck,
  Database,
  LockKeyhole,
  Pencil,
  RefreshCw,
  Table2,
} from "lucide-react";
import Link from "next/link";
import { useState, type ReactNode } from "react";

import { PLATFORM_LABELS, useDataWarehouse } from "../api/dataWarehouse";
import {
  useDropRemovedStaging,
  useGenerateStaging,
  type StagingResult,
} from "../api/dwModel";
import {
  stagingMappingSheetUrl,
  useSetStagingHashing,
  useStagingMappings,
  type StagingMappingColumn,
  type StagingMappingTable,
} from "../api/mappings";
import { allows, type Workspace } from "../api/workspaces";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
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
import { EmptyState, ErrorText, h3Classes, monoClasses } from "./parts";
import { TreeGroup, TreeLeaf } from "./SchemaBrowser";
import { EditColumnDialog, RenameTableDialog } from "./StagingEditDialogs";
import { ResultStrip } from "./stagingParts";
import { hasKeptFlags, reviewLabels, tableNaming } from "./stagingReview";

const plural = (n: number, one: string, many: string) =>
  `${n} ${n === 1 ? one : many}`;

type Filter = "all" | "hashed" | "review" | "audit";

const FILTERS: [Filter, string][] = [
  ["all", "All"],
  ["hashed", "Hashed"],
  ["review", "To review"],
  ["audit", "Audit"],
];

const DOTS = {
  review: { label: "To review", className: "bg-warning" },
  hashed: { label: "Has hashed", className: "bg-danger" },
  direct: { label: "Copied direct", className: "bg-success" },
};

/** The Coverage bar's segments: every staging column is direct, hashed or audit. */
const SEGMENTS = [
  { key: "direct", label: "direct", className: "bg-success" },
  { key: "hashed", label: "hashed", className: "bg-danger" },
  { key: "audit", label: "audit", className: "bg-subtle-foreground" },
] as const;

const matches = (column: StagingMappingColumn, filter: Filter) =>
  filter === "all" ||
  (filter === "hashed" && column.mapping_type === "hashed") ||
  (filter === "audit" && column.mapping_type === "system") ||
  (filter === "review" && reviewLabels(column).length > 0);

/** The state a table's dot shows: to review wins over hashed, which wins over direct. */
function tableState(table: StagingMappingTable) {
  if (
    tableNaming(table).length > 0 ||
    table.columns.some((c) => reviewLabels(c).length > 0)
  ) {
    return DOTS.review;
  }
  if (table.columns.some((c) => c.mapping_type === "hashed")) {
    return DOTS.hashed;
  }
  return DOTS.direct;
}

/**
 * The Staging Layer's Mappings page: how each Staging column is copied from its source
 * column, and the one place the Layer is generated and fixed. DAWAM generates the tables,
 * hashing accepted PII from the start; owners and editors switch a PII column between hashed
 * and direct, and fix a flagged or misnamed name and type (an edit is kept when the source
 * changes).
 */
export function StagingMappingsPanel({
  workspace,
  initialTableId = null,
  initialColumnId = null,
  initialRename = false,
}: {
  workspace: Workspace;
  /** A table to open with (the Evaluation page links to one). */
  initialTableId?: string | null;
  /** Opens that column's Edit dialog. */
  initialColumnId?: string | null;
  /** Opens the table's Rename dialog. */
  initialRename?: boolean;
}) {
  const mappings = useStagingMappings(workspace.id);
  const warehouse = useDataWarehouse(workspace.id);
  const generate = useGenerateStaging(workspace.id);
  const [result, setResult] = useState<StagingResult | null>(null);
  const [filter, setFilter] = useState<Filter>("all");
  const [text, setText] = useState("");
  const [chosen, setChosen] = useState<string | null>(initialTableId);
  const [closed, setClosed] = useState<Set<string>>(new Set());
  const canGenerate = allows(workspace, "dw_schema.edit");

  const generateButton = (
    <Button
      type="button"
      variant="primary"
      disabled={generate.isPending}
      onClick={() => {
        setResult(null);
        generate.reset();
        generate.mutate(undefined, { onSuccess: (data) => setResult(data) });
      }}
    >
      <Database aria-hidden />
      Generate Staging Layer
    </Button>
  );

  const head = (full: boolean, extra?: ReactNode, facts?: string) => (
    <header className="flex flex-col gap-3 border-b border-border pb-5 xl:flex-row xl:items-start">
      <div className="flex min-w-0 flex-1 flex-col gap-2">
        <h3
          id="folder-title"
          className={cn(
            h3Classes,
            "flex flex-wrap items-center gap-x-2 gap-y-1",
          )}
        >
          Staging mappings
          {full && (
            <Badge variant="success" dot>
              Fully mapped
            </Badge>
          )}
        </h3>
        <p className="text-sm text-muted-foreground">
          One Staging Table per source table, each column copied 1:1 from its
          source column. DAWAM generates them. Review the columns flagged on the
          way and fix their name or type here; your edits are kept when the
          source changes.
        </p>
        {facts && (
          <p className="text-sm text-muted-foreground tabular-nums">{facts}</p>
        )}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <LayerStrip active={["Source", "Staging"]} />
        <Button
          type="button"
          variant="ghost"
          size="icon"
          aria-label="Refresh"
          title="Refresh the Staging Tables"
          onClick={() => void mappings.refetch()}
        >
          <RefreshCw
            aria-hidden
            className={cn(mappings.isFetching && "motion-safe:animate-spin")}
          />
        </Button>
        {extra}
        {canGenerate && full && generateButton}
      </div>
    </header>
  );

  const outcome = (
    <>
      {generate.isError && <ErrorText>{generate.error.message}</ErrorText>}
      {result && (
        <ResultStrip result={result} onDismiss={() => setResult(null)} />
      )}
    </>
  );

  if (mappings.isPending) {
    return <Loading />;
  }
  if (mappings.isError) {
    return (
      <section aria-labelledby="folder-title" className="flex flex-col gap-5">
        {head(false)}
        <ErrorText>
          Could not load the Staging mappings: {mappings.error.message}
        </ErrorText>
      </section>
    );
  }
  const { tables, totals } = mappings.data;

  if (tables.length === 0) {
    return (
      <section aria-labelledby="folder-title" className="flex flex-col gap-5">
        {head(false)}
        {outcome}
        <EmptyState title="No Staging Tables yet">
          Staging Tables are created from the Source Schema: one per source
          table, named stg_&lt;system code&gt;_&lt;schema&gt;_&lt;table&gt;,
          with translated types and audit columns. Running it again adds only
          what is new.
          {canGenerate && <span className="mt-3 block">{generateButton}</span>}
        </EmptyState>
      </section>
    );
  }

  const exportMenu = (
    <ExportSheetMenu
      url={(format) => stagingMappingSheetUrl(workspace.id, format)}
    />
  );

  const all = tables.flatMap((t) => t.columns);
  const systemCount = new Set(tables.map((t) => t.system_id ?? "none")).size;
  const platform = warehouse.data?.target_platform
    ? PLATFORM_LABELS[warehouse.data.target_platform]
    : null;
  const facts = [
    plural(tables.length, "table", "tables"),
    plural(all.length, "column", "columns"),
    plural(systemCount, "Source System", "Source Systems"),
    platform,
  ]
    .filter(Boolean)
    .join(" · ");
  const counts: Record<Filter, number> = {
    all: all.length,
    hashed: all.filter((c) => matches(c, "hashed")).length,
    review: all.filter((c) => matches(c, "review")).length,
    audit: all.filter((c) => matches(c, "audit")).length,
  };
  const needle = text.trim().toLowerCase();
  const filtering = filter !== "all" || needle !== "";
  const visible = tables
    .map((table) => {
      const tableHit = table.table_name.toLowerCase().includes(needle);
      const columns = table.columns.filter(
        (c) =>
          matches(c, filter) &&
          (tableHit ||
            c.column_name.toLowerCase().includes(needle) ||
            (c.source_column_name ?? "").toLowerCase().includes(needle)),
      );
      return { table, columns };
    })
    .filter(
      ({ table, columns }) =>
        !filtering ||
        columns.length > 0 ||
        // A table whose own name is the issue has no column to show.
        (filter === "review" && needle === "" && tableNaming(table).length > 0),
    );
  // The clicked table, or the first visible one when it is filtered out.
  const selected =
    visible.find(({ table }) => table.table_id === chosen) ??
    visible[0] ??
    null;
  const groups: [string, typeof visible][] = [];
  for (const entry of visible) {
    const name = entry.table.system_name ?? "No Source System";
    const group = groups.find(([key]) => key === name);
    if (group) {
      group[1].push(entry);
    } else {
      groups.push([name, [entry]]);
    }
  }

  return (
    <section aria-labelledby="folder-title" className="flex flex-col gap-6">
      {head(true, exportMenu, facts)}
      {outcome}
      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <Stat label="Coverage">
          <Big>
            100%{" "}
            <span className="text-base font-normal text-muted-foreground">
              {totals.columns} / {totals.columns} columns
            </span>
          </Big>
          {/* Every column is covered: the bar is split by how, with no empty track. */}
          <span
            aria-hidden
            className="flex h-1.5 gap-0.5 overflow-hidden rounded-sm"
          >
            {SEGMENTS.filter(({ key }) => totals[key] > 0).map(
              ({ key, className }) => (
                <span
                  key={key}
                  className={className}
                  style={{ flexGrow: totals[key] }}
                />
              ),
            )}
          </span>
          <ul className="flex flex-wrap gap-x-3 gap-y-1 text-xs text-muted-foreground tabular-nums">
            {SEGMENTS.map(({ key, label, className }) => (
              <li key={key} className="flex items-center gap-1.5">
                <span
                  aria-hidden
                  className={cn("size-2 rounded-xs", className)}
                />
                {totals[key]} {label}
              </li>
            ))}
          </ul>
        </Stat>
        <Stat label="Copied direct">
          <Big>{totals.direct}</Big>
          <Note>
            across {totals.tables}{" "}
            {totals.tables === 1 ? "Staging Table" : "Staging Tables"}
          </Note>
        </Stat>
        <Stat label="Hashed (PII)">
          <Big className="text-danger-strong">{totals.hashed}</Big>
          <Note>
            of {totals.pii} PII {totals.pii === 1 ? "column" : "columns"} ·
            salted SHA-256
          </Note>
        </Stat>
        <Stat label="To review">
          <Big className="text-warning-strong">{totals.to_review}</Big>
          <Note>flagged, misnamed or removed</Note>
        </Stat>
      </div>

      {canGenerate && (
        <DropRemovedStrip workspaceId={workspace.id} tables={tables} />
      )}

      <section aria-labelledby="mappings-title" className="flex flex-col gap-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h4 id="mappings-title" className="text-xl font-semibold">
            Column mappings
          </h4>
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
                onClick={() => setFilter(id)}
                className={cn(
                  "inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-md px-2.5 text-sm font-medium transition-colors",
                  filter === id
                    ? "bg-surface-raised text-foreground ring-1 ring-border"
                    : "text-muted-foreground hover:text-foreground",
                )}
              >
                {label}
                <span className="text-subtle-foreground tabular-nums">
                  {counts[id]}
                </span>
              </button>
            ))}
          </div>
        </div>
        <MappingsExplorer
          idPrefix="staging-mappings"
          placeholder="A table or column"
          treeLabel="Staging tables by Source System"
          search={text}
          onSearch={setText}
          empty={visible.length === 0}
          legend={[DOTS.direct, DOTS.hashed, DOTS.review]}
          tree={groups.map(([name, entries]) => (
            <TreeGroup
              key={name}
              label={name}
              icon={<Database />}
              count={entries.length}
              level={0}
              open={filtering || !closed.has(name)}
              onToggle={() =>
                setClosed((c) => {
                  const next = new Set(c);
                  if (!next.delete(name)) {
                    next.add(name);
                  }
                  return next;
                })
              }
            >
              {entries.map(({ table, columns }) => {
                const state = tableState(table);
                return (
                  <TreeLeaf
                    key={table.table_id}
                    name={table.table_name}
                    title={table.table_name}
                    icon={<Table2 />}
                    level={1}
                    selected={table.table_id === selected?.table.table_id}
                    onOpen={() => setChosen(table.table_id)}
                    after={
                      <>
                        {filter !== "all" && (
                          <span className="text-xs text-subtle-foreground tabular-nums">
                            {columns.length}
                          </span>
                        )}
                        <StateDot
                          label={state.label}
                          className={state.className}
                        />
                      </>
                    }
                  />
                );
              })}
            </TreeGroup>
          ))}
        >
          {selected ? (
            <TableDetail
              workspace={workspace}
              table={selected.table}
              columns={selected.columns}
              limit={totals.identifier_limit}
              initialColumnId={
                selected.table.table_id === initialTableId
                  ? initialColumnId
                  : null
              }
              initialRename={
                selected.table.table_id === initialTableId && initialRename
              }
              onStale={() => void mappings.refetch()}
            />
          ) : (
            <EmptyState
              className="m-5"
              title={
                filter === "all"
                  ? "No table or column matches."
                  : "No column matches this filter."
              }
            >
              Try another filter or search.
            </EmptyState>
          )}
        </MappingsExplorer>
      </section>
    </section>
  );
}

/** What the strip names: removed tables, and removed columns of tables still there. */
function removedObjects(tables: StagingMappingTable[]) {
  return tables.flatMap((t) =>
    t.status === "source_removed"
      ? [{ name: t.table_name, table: true }]
      : t.columns
          .filter((c) => c.status === "source_removed")
          .map((c) => ({
            name: `${t.table_name}.${c.column_name}`,
            table: false,
          })),
  );
}

/**
 * Between the stat cards and the column grid: Staging objects whose source is gone, and the
 * one action that drops them (owners and editors). It proposes a Change Set; nothing changes
 * until it is approved.
 */
function DropRemovedStrip({
  workspaceId,
  tables,
}: {
  workspaceId: string;
  tables: StagingMappingTable[];
}) {
  const drop = useDropRemovedStaging(workspaceId);
  const removed = removedObjects(tables);
  const proposed = drop.data?.change_set_id ? drop.data : null;
  if (removed.length === 0 && !proposed) {
    return null;
  }
  const noun = (n: number) =>
    removed.every((r) => r.table)
      ? plural(n, "table", "tables")
      : removed.every((r) => !r.table)
        ? plural(n, "column", "columns")
        : plural(n, "object", "objects");
  const stripClasses =
    "flex flex-wrap items-center gap-x-3 gap-y-2 rounded-md border border-l-2 border-border px-3 py-2.5 text-sm";

  if (proposed) {
    return (
      <div
        role="status"
        aria-label="Removed from the source"
        className={cn(stripClasses, "border-l-success bg-success-subtle")}
      >
        <CircleCheck aria-hidden className="size-4 text-success-strong" />
        <span className="min-w-60 flex-1">
          <b className="font-medium text-success-strong">Change Set proposed</b>
          : drop {noun(proposed.items)} from Staging. Nothing changes until it
          is approved.
        </span>
        <Button type="button" size="sm" asChild>
          <Link
            href={`/workspaces/${workspaceId}/change-sets/${proposed.change_set_id}`}
          >
            Review Change Set
          </Link>
        </Button>
      </div>
    );
  }
  const many = removed.length !== 1;
  return (
    <div
      role="status"
      aria-label="Removed from the source"
      className={cn(stripClasses, "border-l-warning bg-warning-subtle")}
    >
      <span className="min-w-60 flex-1">
        <b className="font-medium text-warning-strong">
          {noun(removed.length)} {many ? "are" : "is"} gone from the source
        </b>
        :{" "}
        <span className={monoClasses}>
          {removed.map((r) => r.name).join(", ")}
        </span>
        . Fix what reads {many ? "them" : "it"} in Core and Mart first, then
        drop {many ? "them" : "it"} from Staging.
        {drop.isSuccess && (
          <span className="mt-1 block text-muted-foreground">
            Nothing can be dropped yet: Core or Mart mappings still read{" "}
            {many ? "them" : "it"}.
          </span>
        )}
        {drop.isError && <ErrorText>{drop.error.message}</ErrorText>}
      </span>
      <Button
        type="button"
        size="sm"
        disabled={drop.isPending}
        onClick={() => drop.mutate()}
      >
        Drop removed columns
      </Button>
    </div>
  );
}

function Stat({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div
      role="group"
      aria-label={label}
      className="flex min-w-0 flex-col gap-2 rounded-lg border border-border bg-surface-raised p-4"
    >
      <span className="text-sm font-medium text-muted-foreground">{label}</span>
      {children}
    </div>
  );
}

function Big({
  children,
  className,
}: {
  children: ReactNode;
  className?: string;
}) {
  return (
    <span className={cn("text-3xl font-semibold tabular-nums", className)}>
      {children}
    </span>
  );
}

function Note({ children }: { children: ReactNode }) {
  return <span className="text-sm text-subtle-foreground">{children}</span>;
}

/** The column grid: source column, arrow, staging column, mapping, review, edit. */
const gridCols =
  "grid grid-cols-[minmax(0,1.25fr)_1.75rem_minmax(0,1.25fr)_8.5rem_minmax(0,1fr)_2rem] gap-3";

const ARROW: Record<StagingMappingColumn["mapping_type"], string> = {
  direct: "text-success",
  hashed: "text-danger",
  system: "text-border-strong",
};

/** Hashed or direct, for a PII column an owner or editor can switch. */
function HashSwitch({
  column,
  disabled,
  onChange,
}: {
  column: StagingMappingColumn;
  disabled: boolean;
  onChange: (mappingType: "direct" | "hashed") => void;
}) {
  const option = (value: "hashed" | "direct", label: ReactNode) => {
    const on = column.mapping_type === value;
    return (
      <button
        type="button"
        role="radio"
        aria-checked={on}
        disabled={disabled}
        onClick={() => !on && onChange(value)}
        className={cn(
          "inline-flex h-5.5 cursor-pointer items-center gap-1 rounded-sm px-2 text-xs font-medium transition-colors disabled:cursor-wait",
          on
            ? value === "hashed"
              ? "bg-surface-raised text-danger-strong ring-1 ring-danger-subtle"
              : "bg-surface-raised text-foreground ring-1 ring-border"
            : "text-muted-foreground hover:text-foreground",
        )}
      >
        {label}
      </button>
    );
  };
  return (
    <span
      role="radiogroup"
      aria-label={`Mapping of ${column.column_name}`}
      className="inline-flex gap-0.5 rounded-md bg-muted p-0.5"
    >
      {option(
        "hashed",
        <>
          <LockKeyhole aria-hidden className="size-3" />
          Hashed
        </>,
      )}
      {option("direct", "Direct")}
    </span>
  );
}

/** The chosen table: its header, then the columns that pass the filter and search. */
function TableDetail({
  workspace,
  table,
  columns,
  limit,
  initialColumnId,
  initialRename,
  onStale,
}: {
  workspace: Workspace;
  table: StagingMappingTable;
  columns: StagingMappingColumn[];
  /** The longest name the platform takes, in bytes. */
  limit: number;
  /** A column whose Edit dialog opens with the page. */
  initialColumnId: string | null;
  /** Opens the Rename dialog with the page. */
  initialRename: boolean;
  /** Loads the latest, after an edit hit a version conflict. */
  onStale: () => void;
}) {
  const canSwitch = allows(workspace, "dw_schema.edit");
  const [editing, setEditing] = useState<string | null>(
    canSwitch ? initialColumnId : null,
  );
  const [renaming, setRenaming] = useState(canSwitch && initialRename);
  const switchHashing = useSetStagingHashing(workspace.id);
  const hashed = table.columns.filter(
    (c) => c.mapping_type === "hashed",
  ).length;
  const review = table.columns.filter((c) => reviewLabels(c).length > 0).length;
  const naming = tableNaming(table);
  const source = table.source_table_name
    ? [table.source_db_schema, table.source_table_name]
        .filter(Boolean)
        .join(".")
    : null;
  return (
    <section
      aria-label={`Mappings of ${table.table_name}`}
      className="flex min-w-0 flex-col"
    >
      <div className="flex flex-wrap items-center gap-2 border-b border-border px-5 py-4">
        <h5 className={cn(monoClasses, "text-xl font-medium break-all")}>
          {table.table_name}
        </h5>
        {canSwitch && (
          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label={`Rename ${table.table_name}`}
            title="Rename table"
            onClick={() => setRenaming(true)}
          >
            <Pencil aria-hidden />
          </Button>
        )}
        {naming.map((label) => (
          <Badge key={label} variant="warning">
            {label}
          </Badge>
        ))}
        {table.system_name && <Badge>{table.system_name}</Badge>}
        {hashed > 0 && <Badge variant="danger">{hashed} hashed</Badge>}
        {review > 0 && <Badge variant="warning">{review} to review</Badge>}
        <span className="ms-auto text-sm text-muted-foreground tabular-nums">
          {source && (
            <>
              from <span className={monoClasses}>{source}</span> ·{" "}
            </>
          )}
          {table.columns.length} columns
        </span>
      </div>
      {switchHashing.isError && (
        <div className="border-b border-border px-5 py-2">
          <ErrorText>{switchHashing.error.message}</ErrorText>
        </div>
      )}
      <div className="overflow-x-auto">
        <div
          role="table"
          aria-label={`Columns of ${table.table_name}`}
          className="min-w-180"
        >
          <div
            role="row"
            className={cn(
              gridCols,
              "border-b border-border px-5 py-2.5 text-xs font-medium text-muted-foreground",
            )}
          >
            <span role="columnheader">Source column</span>
            <span role="columnheader">
              <span className="sr-only">Copied to</span>
            </span>
            <span role="columnheader">Staging column</span>
            <span role="columnheader">Mapping</span>
            <span role="columnheader">Review</span>
            <span role="columnheader">
              <span className="sr-only">Edit</span>
            </span>
          </div>
          {columns.map((column) => (
            <div
              role="row"
              key={column.column_id}
              className={cn(
                gridCols,
                "min-h-10 items-center border-b border-muted px-5 py-1 text-sm last:border-b-0",
              )}
            >
              <span
                role="cell"
                className="flex min-w-0 flex-wrap items-baseline gap-x-2"
              >
                {column.source_column_name ? (
                  <>
                    {column.is_pii && <PiiIcon />}
                    <span className={cn(monoClasses, "break-all")}>
                      {column.source_column_name}
                    </span>
                    <span
                      className={cn(
                        monoClasses,
                        "text-xs text-muted-foreground",
                      )}
                    >
                      {column.source_data_type}
                    </span>
                  </>
                ) : (
                  <span
                    className={cn(monoClasses, "text-subtle-foreground italic")}
                  >
                    none
                  </span>
                )}
              </span>
              <span role="cell" className="flex">
                <ArrowRight
                  aria-hidden
                  className={cn("size-4", ARROW[column.mapping_type])}
                />
              </span>
              <span
                role="cell"
                className="flex min-w-0 flex-wrap items-baseline gap-x-2"
              >
                <span className={cn(monoClasses, "font-medium break-all")}>
                  {column.column_name}
                </span>
                <span
                  className={cn(monoClasses, "text-xs text-muted-foreground")}
                >
                  {typeText(column.data_type)}
                  {column.is_nullable ? "" : " not null"}
                </span>
                {column.edited_fields.length > 0 && (
                  <Badge
                    variant="accent"
                    title="Your edit: kept when the source changes"
                  >
                    Edited
                  </Badge>
                )}
                {hasKeptFlags(column) && (
                  <Badge title="Flag reviewed: the generated value is kept">
                    Kept as generated
                  </Badge>
                )}
              </span>
              <span role="cell" className="flex">
                {column.mapping_type !== "system" &&
                column.is_pii &&
                canSwitch &&
                column.mapping_version != null ? (
                  <HashSwitch
                    column={column}
                    disabled={switchHashing.isPending}
                    onChange={(mappingType) =>
                      switchHashing.mutate({
                        columnId: column.column_id,
                        mapping_type: mappingType,
                        version: column.mapping_version ?? 0,
                      })
                    }
                  />
                ) : (
                  <>
                    {column.mapping_type === "direct" && <Badge>Direct</Badge>}
                    {column.mapping_type === "hashed" && (
                      <Badge variant="danger">Hashed</Badge>
                    )}
                  </>
                )}
                {column.mapping_type === "system" && (
                  <Badge className="bg-transparent text-muted-foreground ring-1 ring-border-strong ring-inset">
                    Audit
                  </Badge>
                )}
              </span>
              <span role="cell" className="flex flex-wrap items-center gap-2">
                {reviewLabels(column).map((label) => (
                  <Badge key={label} variant="warning">
                    {label}
                  </Badge>
                ))}
                {column.is_pii && column.mapping_type === "direct" && (
                  <Badge variant="danger">PII not hashed</Badge>
                )}
                {column.mapping_type === "system" && (
                  <span className="text-xs text-muted-foreground">
                    Set at load
                  </span>
                )}
              </span>
              <span role="cell" className="flex">
                {canSwitch && column.mapping_type !== "system" && (
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    aria-label={`Edit ${column.column_name}`}
                    title="Edit column"
                    onClick={() => setEditing(column.column_id)}
                  >
                    <Pencil aria-hidden />
                  </Button>
                )}
              </span>
            </div>
          ))}
        </div>
      </div>
      <RenameTableDialog
        workspaceId={workspace.id}
        table={table}
        limit={limit}
        open={renaming}
        onClose={() => setRenaming(false)}
        onStale={onStale}
      />
      <EditColumnDialog
        workspaceId={workspace.id}
        table={table}
        column={table.columns.find((c) => c.column_id === editing) ?? null}
        limit={limit}
        onClose={() => setEditing(null)}
        onStale={onStale}
      />
    </section>
  );
}
