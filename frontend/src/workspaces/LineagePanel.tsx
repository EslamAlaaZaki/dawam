"use client";

import { ChevronDown, Search } from "lucide-react";
import { usePathname, useRouter, useSearchParams } from "next/navigation";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { useDwTable, useDwTables, type DwLayer } from "../api/dwModel";
import { useKpis } from "../api/kpis";
import { usePiiMarks } from "../api/piiView";
import { useLineage, type LineageNode } from "../api/lineage";
import { useSourceSchema } from "../api/snapshots";
import { useSourceSystems } from "../api/systems";
import type { Workspace } from "../api/workspaces";
import { PageHeader } from "../components/PageHeader";
import { Input } from "../components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "../components/ui/popover";
import { LineageGraph, useLineageLayout } from "../diagrams/LineageGraph";
import { adjacency, splitLabel } from "../diagrams/lineageLayout";
import { cn } from "../lib/utils";
import { Loading } from "../shell/Loading";
import { LineageDetails } from "./LineageDetails";
import { Segmented } from "./SourceErDiagram";
import { EmptyState, ErrorText } from "./parts";

type ColumnLayer = "source" | "staging" | "core" | "mart";

/** What the filters show: the KPI list, or a Layer's tables (a Source System's for Source). */
interface Filters {
  mode: "kpi" | "column";
  layer: ColumnLayer;
  /** The Source System's code (Source only). */
  system: string | null;
  /** The table's name: `schema.table` in a Source System, the name in the Data Warehouse. */
  table: string | null;
}

const DEFAULT_FILTERS: Filters = { mode: "kpi", layer: "mart", system: null, table: null };

/** The filters that show a node: its KPI, or its Layer, system, table and column. */
function filtersFor(node: LineageNode): Filters {
  if (node.type === "kpi") {
    return { ...DEFAULT_FILTERS, mode: "kpi" };
  }
  const [table] = node.type === "dw_table" ? [node.label] : splitLabel(node.label);
  if (node.layer === "source") {
    const dot = table.indexOf(".");
    return {
      mode: "column",
      layer: "source",
      system: dot < 0 ? table : table.slice(0, dot),
      table: dot < 0 ? null : table.slice(dot + 1),
    };
  }
  return { mode: "column", layer: node.layer as ColumnLayer, system: null, table };
}

/**
 * The lineage page (spec §6.14, stories 110–112): pick a KPI or a column (source or DW) in
 * the filters, or arrive with `node` in the URL, and see its whole lineage, everything it
 * comes from and everything that depends on it, as the ER diagram draws tables. A click on
 * a card opens its details; a right-click on a column or KPI shows that one's lineage.
 */
export function LineagePanel({ workspace }: { workspace: Workspace }) {
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const nodeId = searchParams.get("node");
  const lineage = useLineage(workspace.id, nodeId ? { node: nodeId, direction: "both" } : null);
  const [filters, setFilters] = useState<Filters>(DEFAULT_FILTERS);
  const [query, setQuery] = useState("");
  const search = useRef<HTMLInputElement>(null);

  // The filters follow the node shown, however it was picked (the filters, a right-click,
  // the URL or the browser's back button).
  const start = lineage.data?.start;
  const [syncedFor, setSyncedFor] = useState<string | null>(null);
  if (start && start.id === nodeId && start.id !== syncedFor) {
    setSyncedFor(start.id);
    setFilters(filtersFor(start));
  }

  const pick = useCallback(
    (node: LineageNode | string) => {
      const id = typeof node === "string" ? node : node.id;
      if (typeof node !== "string") setFilters(filtersFor(node));
      const params = new URLSearchParams(searchParams.toString());
      params.set("node", id);
      router.push(`${pathname}?${params}`);
    },
    [pathname, router, searchParams],
  );

  // "/" focuses the search, unless the user is typing or a dialog is open.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "/" || event.defaultPrevented) return;
      const target = event.target as Element | null;
      if (target?.closest?.("input, select, textarea, [contenteditable='true'], [role='dialog']")) {
        return;
      }
      if (!search.current) return;
      event.preventDefault();
      search.current.focus();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);

  return (
    <section aria-labelledby="lineage-title" className="flex flex-col gap-6">
      <PageHeader
        title={<span id="lineage-title">Lineage</span>}
        description="Pick a KPI or a column to see everything it comes from, back to the source, and everything that depends on it."
      />
      <div className="rounded-lg border border-border bg-surface">
        <div className="flex flex-wrap items-center gap-2 rounded-t-lg border-b border-border bg-surface-raised px-2.5 py-2">
          <Segmented
            label="Show lineage of"
            value={filters.mode}
            onChange={(mode) => setFilters((f) => ({ ...f, mode }))}
            options={[
              { value: "kpi", label: "KPI" },
              { value: "column", label: "Column" },
            ]}
          />
          {filters.mode === "column" && (
            <Segmented
              label="Layer"
              value={filters.layer}
              onChange={(layer) => setFilters((f) => ({ ...f, layer, system: null, table: null }))}
              options={[
                { value: "source", label: "Source" },
                { value: "staging", label: "Staging" },
                { value: "core", label: "Core" },
                { value: "mart", label: "Mart" },
              ]}
            />
          )}
          {filters.mode === "kpi" ? (
            <KpiPicker workspaceId={workspace.id} pickedId={nodeId} onPick={pick} />
          ) : filters.layer === "source" ? (
            <SourcePicker
              workspaceId={workspace.id}
              filters={filters}
              pickedId={nodeId}
              onFilters={setFilters}
              onPick={pick}
            />
          ) : (
            <DwPicker
              workspaceId={workspace.id}
              filters={filters}
              pickedId={nodeId}
              onFilters={setFilters}
              onPick={pick}
            />
          )}
          <span className="flex-1" />
          <div className="relative w-60 min-w-40 shrink">
            <Search
              aria-hidden
              className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-subtle-foreground"
            />
            <Input
              ref={search}
              type="search"
              aria-label="Search the graph"
              placeholder="Search tables or columns"
              autoComplete="off"
              className="h-8 ps-8 pe-8 text-sm"
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Escape") setQuery("");
              }}
            />
            <kbd
              aria-hidden
              className="pointer-events-none absolute top-1/2 right-2 -translate-y-1/2 rounded-sm border border-border bg-surface px-1 font-mono text-2xs text-subtle-foreground"
            >
              /
            </kbd>
          </div>
        </div>
        {!nodeId ? (
          <EmptyState className="m-4">Pick a KPI or a column to see its lineage</EmptyState>
        ) : lineage.isPending ? (
          <Loading />
        ) : lineage.isError ? (
          <div className="m-4">
            <ErrorText>Could not load the lineage: {lineage.error.message}</ErrorText>
          </div>
        ) : lineage.data.edges.length === 0 ? (
          <EmptyState className="m-4">No lineage is recorded for this node yet.</EmptyState>
        ) : (
          <LineageView
            // Another pick (the filters, a right-click, Back) starts with no dialog open.
            key={lineage.data.start.id}
            workspaceId={workspace.id}
            nodes={lineage.data.nodes}
            edges={lineage.data.edges}
            pickedId={lineage.data.start.id}
            query={query}
            onPick={pick}
          />
        )}
      </div>
    </section>
  );
}

function LineageView({
  workspaceId,
  nodes,
  edges,
  pickedId,
  query,
  onPick,
}: {
  workspaceId: string;
  nodes: LineageNode[];
  edges: NonNullable<ReturnType<typeof useLineage>["data"]>["edges"];
  pickedId: string;
  query: string;
  onPick: (node: LineageNode) => void;
}) {
  const layout = useLineageLayout(nodes);
  const adj = useMemo(() => adjacency(edges), [edges]);
  const pii = usePiiMarks(workspaceId);
  const [details, setDetails] = useState<{ card: string; focus: string | null } | null>(null);
  const card = details ? (layout.cards.find((c) => c.id === details.card) ?? null) : null;
  return (
    <>
      <LineageGraph
        layout={layout}
        edges={edges}
        pickedId={pickedId}
        openCardId={card?.id ?? null}
        query={query}
        pii={pii}
        onOpen={(id, focus) => setDetails({ card: id, focus })}
        onPick={(node) => {
          setDetails(null);
          onPick(node);
        }}
      />
      <LineageDetails
        workspaceId={workspaceId}
        card={card}
        focusId={details?.focus ?? null}
        layout={layout}
        adj={adj}
        pickedId={pickedId}
        onClose={() => setDetails(null)}
      />
    </>
  );
}

interface Option {
  key: string;
  label: string;
  hint?: string;
  selected: boolean;
  onPick: () => void;
}

/** A filter's searchable list: its label and value on the trigger, names in mono. */
function Combo({
  label,
  value,
  mono = false,
  options,
  find,
  disabled = false,
  className,
}: {
  label: string;
  value: string | null;
  mono?: boolean;
  options: Option[];
  find: string;
  disabled?: boolean;
  className: string;
}) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const shown = options.filter((o) => o.label.toLowerCase().includes(q.trim().toLowerCase()));
  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        setQ("");
      }}
    >
      <PopoverTrigger
        aria-label={`${label}: ${value ?? "Choose…"}`}
        title={value ?? undefined}
        disabled={disabled}
        className={cn(
          "box-border inline-flex h-8 max-w-full cursor-pointer items-center gap-2 rounded-md border bg-surface-raised px-2.5 focus-visible:outline-2 focus-visible:outline-primary disabled:cursor-not-allowed disabled:bg-surface disabled:opacity-60",
          open ? "border-primary" : "border-border-strong",
          className,
        )}
      >
        <span className="shrink-0 text-xs text-subtle-foreground">{label}</span>
        <span
          className={cn(
            "min-w-0 flex-1 truncate text-left",
            value ? "font-medium text-foreground" : "text-sm text-subtle-foreground",
            value && mono ? "font-mono text-xs" : "text-sm",
          )}
        >
          {value ?? "Choose…"}
        </span>
        <ChevronDown aria-hidden className="size-3.5 shrink-0 text-subtle-foreground" />
      </PopoverTrigger>
      <PopoverContent align="start" className="w-75 p-1">
        <div className="flex max-h-80 flex-col overflow-auto">
          <Input
            type="search"
            aria-label={find}
            placeholder={find}
            autoComplete="off"
            className="mb-1 h-8 shrink-0 text-sm"
            value={q}
            onChange={(event) => setQ(event.target.value)}
          />
          <div role="listbox" aria-label={label} className="flex flex-col">
            {shown.map((o) => (
              <button
                key={o.key}
                type="button"
                role="option"
                aria-selected={o.selected}
                title={o.label}
                className={cn(
                  "flex min-h-8 w-full cursor-pointer items-center justify-between gap-2 rounded-md px-2 text-left text-sm hover:bg-muted",
                  o.selected ? "bg-primary-subtle font-medium text-primary" : "text-foreground",
                )}
                onClick={() => {
                  setOpen(false);
                  o.onPick();
                }}
              >
                <span className={cn("min-w-0 truncate", mono && "font-mono text-xs")}>{o.label}</span>
                {o.hint && (
                  <span className="shrink-0 text-xs font-normal whitespace-nowrap text-subtle-foreground">
                    {o.hint}
                  </span>
                )}
              </button>
            ))}
          </div>
        </div>
      </PopoverContent>
    </Popover>
  );
}

const cols = (n: number) => `${n} ${n === 1 ? "col" : "cols"}`;

function KpiPicker({
  workspaceId,
  pickedId,
  onPick,
}: {
  workspaceId: string;
  pickedId: string | null;
  onPick: (id: string) => void;
}) {
  const kpis = useKpis(workspaceId, { systemId: null, workspaceWide: true });
  const current = kpis.data?.find((k) => k.id === pickedId);
  return (
    <Combo
      label="KPI"
      value={current?.name ?? null}
      find="Find a KPI"
      className="w-75"
      options={(kpis.data ?? []).map((k) => ({
        key: k.id,
        label: k.name,
        selected: k.id === pickedId,
        onPick: () => onPick(k.id),
      }))}
    />
  );
}

function DwPicker({
  workspaceId,
  filters,
  pickedId,
  onFilters,
  onPick,
}: {
  workspaceId: string;
  filters: Filters;
  pickedId: string | null;
  onFilters: (filters: Filters) => void;
  onPick: (id: string) => void;
}) {
  // Rendered for a DW Layer only.
  const tables = useDwTables(workspaceId, filters.layer as DwLayer);
  const table = tables.data?.find((t) => t.name === filters.table) ?? null;
  const detail = useDwTable(workspaceId, table?.id ?? null);
  const columns = table && detail.data?.id === table.id ? detail.data.columns : [];
  const current = columns.find((c) => c.id === pickedId);
  return (
    <>
      <Combo
        label="Table"
        value={table?.name ?? null}
        mono
        find="Find a table"
        className="w-65"
        options={(tables.data ?? []).map((t) => ({
          key: t.id,
          label: t.name,
          hint: cols(t.column_count),
          selected: t.id === table?.id,
          onPick: () => onFilters({ ...filters, table: t.name }),
        }))}
      />
      <Combo
        label="Column"
        value={current?.name ?? null}
        mono
        find="Find a column"
        className="w-55"
        disabled={!table}
        options={columns.map((c) => ({
          key: c.id,
          label: c.name,
          selected: c.id === pickedId,
          onPick: () => onPick(c.id),
        }))}
      />
    </>
  );
}

function SourcePicker({
  workspaceId,
  filters,
  pickedId,
  onFilters,
  onPick,
}: {
  workspaceId: string;
  filters: Filters;
  pickedId: string | null;
  onFilters: (filters: Filters) => void;
  onPick: (id: string) => void;
}) {
  const systems = useSourceSystems(workspaceId);
  const system = systems.data?.find((s) => s.code === filters.system) ?? null;
  const schema = useSourceSchema(workspaceId, system?.id ?? "", system !== null);
  const tables = (schema.data?.tables ?? []).filter((t) => !t.status || t.status === "present");
  const name = (t: (typeof tables)[number]) => (t.db_schema ? `${t.db_schema}.${t.name}` : t.name);
  const table = tables.find((t) => name(t) === filters.table) ?? null;
  const columns = (table?.columns ?? []).filter((c) => !c.status || c.status === "present");
  const current = columns.find((c) => c.id === pickedId);
  return (
    <>
      <Combo
        label="Source System"
        value={system?.name ?? null}
        find="Find a Source System"
        className="w-55"
        options={(systems.data ?? []).map((s) => ({
          key: s.id,
          label: s.name,
          selected: s.id === system?.id,
          onPick: () => onFilters({ ...filters, system: s.code, table: null }),
        }))}
      />
      <Combo
        label="Table"
        value={table ? name(table) : null}
        mono
        find="Find a table"
        className="w-65"
        disabled={!system}
        options={tables.map((t) => ({
          key: t.id,
          label: name(t),
          hint: cols(t.columns.length),
          selected: t.id === table?.id,
          onPick: () => onFilters({ ...filters, table: name(t) }),
        }))}
      />
      <Combo
        label="Column"
        value={current?.name ?? null}
        mono
        find="Find a column"
        className="w-55"
        disabled={!table}
        options={columns.map((c) => ({
          key: c.id,
          label: c.name,
          selected: c.id === pickedId,
          onPick: () => onPick(c.id),
        }))}
      />
    </>
  );
}
