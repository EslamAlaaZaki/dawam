"use client";

import { useQueries } from "@tanstack/react-query";
import { ArrowUpRight } from "lucide-react";
import { usePathname, useRouter } from "next/navigation";
import { useCallback, useMemo } from "react";

import { useApiClient } from "../api/context";
import { useDwTables } from "../api/dwModel";
import { useKpis } from "../api/kpis";
import { EDGE_KIND_LABELS, LAYER_LABELS, type LineageEdge } from "../api/lineage";
import { sourceSchemaQuery, type SourceSchema } from "../api/snapshots";
import { useSourceSystems } from "../api/systems";
import { Badge } from "../components/ui/badge";
import { Dialog, DialogContent, DialogHeader, DialogTitle } from "../components/ui/dialog";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "../components/ui/table";
import { fullName } from "../diagrams/LineageGraph";
import {
  edgeStyle,
  type LineageCard,
  type LineageLayout,
  type adjacency,
} from "../diagrams/lineageLayout";
import { cn } from "../lib/utils";
import { TableCard, h5Classes } from "./parts";

type Adjacency = ReturnType<typeof adjacency>;

export interface CardTarget {
  /** The page, e.g. `Staging › Mappings`. */
  dest: string;
  href: string;
  systemName?: string;
}

/**
 * The page each card's table lives on, and the link that opens it there (spec §6.14),
 * resolved once for a whole dialog: the Source Systems, the DW tables by Layer and the
 * Source Schemas of the systems the cards come from.
 */
export function useCardTargets(
  workspaceId: string,
  cards: readonly LineageCard[],
): Map<string, CardTarget> {
  const pathname = usePathname();
  const client = useApiClient();
  const systems = useSourceSystems(workspaceId);
  const staging = useDwTables(workspaceId, "staging");
  const core = useDwTables(workspaceId, "core");
  const mart = useDwTables(workspaceId, "mart");
  const kpis = useKpis(workspaceId, { systemId: null, workspaceWide: true });
  const systemOf = useCallback(
    (card: LineageCard) =>
      card.layer === "source"
        ? systems.data?.find((s) => card.name.startsWith(`${s.code}.`))
        : undefined,
    [systems.data],
  );
  const needed = useMemo(
    () => [
      ...new Set(cards.map((c) => systemOf(c)?.id).filter((id): id is string => id !== undefined)),
    ],
    [cards, systemOf],
  );
  const schemas = useQueries({
    queries: needed.map((id) => sourceSchemaQuery(client, workspaceId, id)),
    combine: useCallback(
      (results: { data?: SourceSchema }[]) => results.map((r) => r.data),
      [],
    ),
  });
  return useMemo(() => {
    const dw = { staging: staging.data, core: core.data, mart: mart.data };
    const targets = new Map<string, CardTarget>();
    for (const card of cards) {
      let params: Record<string, string>;
      let dest: string;
      const system = systemOf(card);
      if (card.kind === "kpi") {
        // A Source System's KPI lives on that system's KPIs page, the others on the DW's.
        const ownerId = kpis.data?.find((k) => k.id === card.id)?.source_system_id;
        const owner = ownerId ? systems.data?.find((s) => s.id === ownerId) : undefined;
        params = { folder: owner ? `systems/${owner.id}/kpis` : "dw/kpis", kpi: card.id };
        dest = owner ? `${owner.name} › KPIs` : "KPIs";
      } else if (card.layer === "source") {
        const rest = system ? card.name.slice(system.code.length + 1) : "";
        const schema = system ? schemas[needed.indexOf(system.id)] : undefined;
        const table = schema?.tables.find(
          (t) => (t.db_schema ? `${t.db_schema}.${t.name}` : t.name) === rest,
        );
        params = system
          ? { folder: `systems/${system.id}/source-schema`, ...(table ? { table: table.id } : {}) }
          : { folder: "systems" };
        dest = `${system?.name ?? card.name.split(".")[0]} › Source schema`;
      } else {
        const layer = card.layer as "staging" | "core" | "mart";
        const id = card.head?.id ?? dw[layer]?.find((t) => t.name === card.name)?.id;
        const page = layer === "staging" ? "mappings" : "model";
        params = { folder: `dw/${layer}/${page}`, ...(id ? { table: id } : {}) };
        dest = `${LAYER_LABELS[layer]} › ${layer === "staging" ? "Mappings" : "Model"}`;
      }
      targets.set(card.id, {
        dest,
        href: `${pathname}?${new URLSearchParams(params)}`,
        systemName: system?.name,
      });
    }
    return targets;
  }, [
    cards,
    systemOf,
    needed,
    schemas,
    staging.data,
    core.data,
    mart.data,
    kpis.data,
    systems.data,
    pathname,
  ]);
}

/** A line of the link's kind, as the graph draws it. */
function LineSample({ kind }: { kind: LineageEdge["kind"] }) {
  const style = edgeStyle(kind);
  return (
    <svg aria-hidden width="18" height="8" className="shrink-0">
      <path d="M0 4H18" stroke={style.stroke} strokeWidth="1.5" strokeDasharray={style.strokeDasharray} />
    </svg>
  );
}

const linkClasses =
  "flex w-full cursor-pointer items-center gap-2 py-1 text-left font-mono text-xs text-primary hover:underline focus-visible:outline-2 focus-visible:outline-primary";

/** A node at the other end of a link: its name and where it opens. */
function NodeLink({
  layout,
  targets,
  nodeId,
  kind,
}: {
  layout: LineageLayout;
  targets: ReadonlyMap<string, CardTarget>;
  nodeId: string;
  kind: LineageEdge["kind"];
}) {
  const router = useRouter();
  const card = layout.slots.get(nodeId)!.card;
  const target = targets.get(card.id)!;
  return (
    <a
      href={target.href}
      className={linkClasses}
      title={`${EDGE_KIND_LABELS[kind]} · opens ${card.name} in ${target.dest}`}
      onClick={(event) => {
        event.preventDefault();
        router.push(target.href);
      }}
    >
      <LineSample kind={kind} />
      <span className="min-w-0 truncate">{fullName(nodeId, layout)}</span>
      <span className="shrink-0 font-sans text-2xs text-subtle-foreground">{target.dest}</span>
      <ArrowUpRight aria-hidden className="size-3 shrink-0" />
    </a>
  );
}

interface Row {
  id: string;
  name: string;
  aNone: string;
  bNone: string;
}

function Section({
  title,
  head,
  rows,
  targets,
  layout,
  adj,
  pickedId,
  focusId,
}: {
  title: string;
  head: string;
  rows: Row[];
  targets: ReadonlyMap<string, CardTarget>;
  layout: LineageLayout;
  adj: Adjacency;
  pickedId: string;
  focusId: string | null;
}) {
  const links = (edges: LineageEdge[] | undefined, end: "from_id" | "to_id", none: string) => {
    const shown = (edges ?? []).filter((e) => layout.slots.has(e[end]));
    return shown.length === 0 ? (
      <span className="block py-1 text-subtle-foreground">{none}</span>
    ) : (
      shown.map((e) => (
        <NodeLink key={e.id} layout={layout} targets={targets} nodeId={e[end]} kind={e.kind} />
      ))
    );
  };
  return (
    <section className="flex flex-col gap-2">
      <h4 className={cn(h5Classes, "text-foreground")}>{title}</h4>
      <TableCard>
        <Table aria-label={title}>
          <TableHeader>
            <TableRow>
              <TableHead>{head}</TableHead>
              <TableHead>Comes from</TableHead>
              <TableHead>Feeds into</TableHead>
              <TableHead />
            </TableRow>
          </TableHeader>
          <TableBody>
            {rows.map((row) => (
              <TableRow
                key={row.id}
                aria-current={row.id === focusId || undefined}
                className={cn(row.id === focusId && "bg-primary-subtle")}
              >
                <TableCell mono className="align-top font-medium whitespace-nowrap">
                  {row.name}
                </TableCell>
                <TableCell className="align-top">{links(adj.in.get(row.id), "from_id", row.aNone)}</TableCell>
                <TableCell className="align-top">{links(adj.out.get(row.id), "to_id", row.bNone)}</TableCell>
                <TableCell className="text-right align-top whitespace-nowrap">
                  {row.id === pickedId && <Badge variant="accent">Shown</Badge>}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </TableCard>
    </section>
  );
}

/**
 * A card's details from the lineage graph: a table's columns in this lineage (or the KPI),
 * each with what it comes from and what it feeds into, every name a link to the page
 * where it lives; a table that joins, filters, GROUP BY or lookups steer lists those too.
 */
export function LineageDetails({
  workspaceId,
  card,
  focusId,
  layout,
  adj,
  pickedId,
  onClose,
}: {
  workspaceId: string;
  card: LineageCard | null;
  /** The clicked column (or the KPI), highlighted. */
  focusId: string | null;
  layout: LineageLayout;
  adj: Adjacency;
  pickedId: string;
  onClose: () => void;
}) {
  return (
    <Dialog open={card !== null} onOpenChange={(open) => !open && onClose()}>
      {card && (
        <DialogContent aria-describedby={undefined} className="w-220 max-w-full gap-4 p-6">
          <Details
            workspaceId={workspaceId}
            card={card}
            focusId={focusId}
            layout={layout}
            adj={adj}
            pickedId={pickedId}
          />
        </DialogContent>
      )}
    </Dialog>
  );
}

function Details({
  workspaceId,
  card,
  focusId,
  layout,
  adj,
  pickedId,
}: {
  workspaceId: string;
  card: LineageCard;
  focusId: string | null;
  layout: LineageLayout;
  adj: Adjacency;
  pickedId: string;
}) {
  const router = useRouter();
  // The cards this dialog links to: its own, and those at the other end of its links.
  const linked = useMemo(() => {
    const ids = [card.head?.id, ...card.rows.map((r) => r.id)].filter((i): i is string => !!i);
    const cards = new Set([card]);
    for (const id of ids) {
      for (const e of adj.in.get(id) ?? []) {
        const slot = layout.slots.get(e.from_id);
        if (slot) cards.add(slot.card);
      }
      for (const e of adj.out.get(id) ?? []) {
        const slot = layout.slots.get(e.to_id);
        if (slot) cards.add(slot.card);
      }
    }
    return [...cards];
  }, [card, adj, layout]);
  const targets = useCardTargets(workspaceId, linked);
  const target = targets.get(card.id)!;
  const kpi = card.kind === "kpi";
  const n = card.rows.length;
  const props = { targets, layout, adj, pickedId, focusId };
  const none = "Nothing in this lineage.";
  return (
    <>
      <DialogHeader className="gap-2">
        <DialogTitle className={cn("text-lg break-all", !kpi && "font-mono")}>{card.name}</DialogTitle>
        <div className="flex flex-wrap items-center gap-2 text-sm text-subtle-foreground">
          <Badge>{LAYER_LABELS[card.layer]}</Badge>
          <Badge>{kpi ? "KPI" : "Table"}</Badge>
          {!kpi && (
            <span>
              {card.layer === "source" && target.systemName ? `${target.systemName} · ` : ""}
              {n} {n === 1 ? "column" : "columns"} in this lineage
            </span>
          )}
          <a
            href={target.href}
            className="inline-flex cursor-pointer items-center gap-2 text-sm text-primary hover:underline focus-visible:outline-2 focus-visible:outline-primary"
            onClick={(event) => {
              event.preventDefault();
              router.push(target.href);
            }}
          >
            Open in {target.dest}
            <ArrowUpRight aria-hidden className="size-3 shrink-0" />
          </a>
        </div>
      </DialogHeader>
      {kpi ? (
        <Section
          title="Lineage"
          head="KPI"
          rows={[
            {
              id: card.id,
              name: card.name,
              aNone: none,
              bNone: "Nothing: KPIs are the end of the lineage.",
            },
          ]}
          {...props}
        />
      ) : (
        <>
          {n > 0 && (
            <Section
              title="Columns in this lineage"
              head="Column"
              rows={card.rows.map((r) => ({
                id: r.id,
                name: layout.slots.get(r.id)!.name,
                aNone: card.layer === "source" ? "Source column" : none,
                bNone: none,
              }))}
              {...props}
            />
          )}
          {card.head && (
            <Section
              title="Joins, filters, GROUP BY and lookups that steer this table"
              head="Steers"
              rows={[{ id: card.head.id, name: "whole table", aNone: none, bNone: none }]}
              {...props}
            />
          )}
        </>
      )}
    </>
  );
}
