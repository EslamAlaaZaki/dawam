"use client";

import { ArrowUpRight } from "lucide-react";
import { usePathname, useRouter } from "next/navigation";

import { useDwTables } from "../api/dwModel";
import { EDGE_KIND_LABELS, LAYER_LABELS, type LineageEdge } from "../api/lineage";
import { useSourceSchema } from "../api/snapshots";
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

/** The page a card's table lives on, and the link that opens it there (spec §6.14). */
export function useCardTarget(workspaceId: string, card: LineageCard) {
  const pathname = usePathname();
  const systems = useSourceSystems(workspaceId);
  const source = card.layer === "source";
  const system = source
    ? systems.data?.find((s) => card.name.startsWith(`${s.code}.`))
    : undefined;
  const schema = useSourceSchema(workspaceId, system?.id ?? "", system !== undefined);
  const dwLayer = card.layer === "core" || card.layer === "mart" ? card.layer : "staging";
  const dwTables = useDwTables(workspaceId, dwLayer);

  let params: Record<string, string>;
  let dest: string;
  if (card.kind === "kpi") {
    params = { folder: "dw/kpis", kpi: card.id };
    dest = "KPIs";
  } else if (source) {
    const rest = system ? card.name.slice(system.code.length + 1) : "";
    const table = schema.data?.tables.find(
      (t) => (t.db_schema ? `${t.db_schema}.${t.name}` : t.name) === rest,
    );
    params = system
      ? { folder: `systems/${system.id}/source-schema`, ...(table ? { table: table.id } : {}) }
      : { folder: "systems" };
    dest = `${system?.name ?? card.name.split(".")[0]} › Source schema`;
  } else {
    const id = card.head?.id ?? dwTables.data?.find((t) => t.name === card.name)?.id;
    const page = card.layer === "staging" ? "mappings" : "model";
    params = { folder: `dw/${card.layer}/${page}`, ...(id ? { table: id } : {}) };
    dest = `${LAYER_LABELS[card.layer]} › ${card.layer === "staging" ? "Mappings" : "Model"}`;
  }
  return { dest, href: `${pathname}?${new URLSearchParams(params)}`, systemName: system?.name };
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
  workspaceId,
  layout,
  nodeId,
  kind,
}: {
  workspaceId: string;
  layout: LineageLayout;
  nodeId: string;
  kind: LineageEdge["kind"];
}) {
  const router = useRouter();
  const card = layout.slots.get(nodeId)!.card;
  const target = useCardTarget(workspaceId, card);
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
  workspaceId,
  layout,
  adj,
  pickedId,
  focusId,
}: {
  title: string;
  head: string;
  rows: Row[];
  workspaceId: string;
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
        <NodeLink key={e.id} workspaceId={workspaceId} layout={layout} nodeId={e[end]} kind={e.kind} />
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
  const target = useCardTarget(workspaceId, card);
  const kpi = card.kind === "kpi";
  const n = card.rows.length;
  const props = { workspaceId, layout, adj, pickedId, focusId };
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
