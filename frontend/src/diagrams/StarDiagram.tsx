"use client";

import { CalendarDays, Table2 } from "lucide-react";
import { useState } from "react";
import {
  Background,
  Controls,
  MarkerType,
  ReactFlow,
  type Edge,
  type Node,
  type NodeChange,
  type XYPosition,
} from "@xyflow/react";
import "@xyflow/react/dist/style.css";

import type { DwTable } from "../api/dwModel";
import { NO_PII, piiMarkLabel, type PiiMarks } from "../api/piiView";
import { Badge } from "../components/ui/badge";
import { typeText } from "../lib/typeText";
import { PiiMarker } from "./PiiMarker";
import { isFact, linksOf, ranks } from "./starModel";

const NODE_WIDTH = 236;
const COLUMN_GAP = 60;
const ROW_GAP = 90;
const ROW_HEIGHT = 170;
const HEAD = 33;
const LINE = 22;
const MAX_LINES = 6;

/** The columns drawn: the keys (surrogate, natural, foreign), and PII-derived ones so they
 * can be marked (``all``: every column). */
function keyColumns(t: DwTable, pii: PiiMarks, all = false) {
  return all
    ? t.columns
    : t.columns.filter((c) => ["sk", "nk", "fk"].includes(c.role) || pii.has(c.id));
}

/** React Flow draws the Layer's tables as nodes and its foreign keys as role-labelled edges.
 * Tables can be dragged, as on the ER diagram; where they were moved lasts until the page is
 * left (positions are not saved).
 * `pii` holds the PII view's marks by id: PII-derived columns are always drawn, marked, and a
 * table with marks (derived columns, or influenced by PII) carries a table-level marker. */
export function StarDiagram({
  tables,
  pii = NO_PII,
  allColumns = false,
  linesOnHover = false,
  query = "",
  external,
  onOpen,
}: {
  tables: DwTable[];
  pii?: PiiMarks;
  /** Draw every column, not only the keys and measures. */
  allColumns?: boolean;
  /** Draw only the hovered table's lines. */
  linesOnHover?: boolean;
  /** Tables whose name or columns do not match are faded. */
  query?: string;
  /** Tables of another Layer this one references: drawn dashed. */
  external?: ReadonlySet<string>;
  /** Opens a table's details (a click on its card). */
  onOpen?: (tableId: string) => void;
}) {
  const [hovered, setHovered] = useState<string | null>(null);
  const [moved, setMoved] = useState<ReadonlyMap<string, XYPosition>>(new Map());
  const needle = query.trim().toLowerCase();
  const matches = (t: DwTable) =>
    !needle ||
    t.name.toLowerCase().includes(needle) ||
    t.columns.some((c) => c.name.toLowerCase().includes(needle));
  const lines = allColumns ? MAX_LINES * 4 : MAX_LINES;
  const links = linksOf(tables);
  const rank = ranks(tables, links);
  const seen = new Map<number, number>();
  const nodes: Node[] = tables.map((t) => {
    const r = rank.get(t.id) ?? 0;
    const index = seen.get(r) ?? 0;
    seen.set(r, index + 1);
    return {
      id: t.id,
      position: moved.get(t.id) ?? {
        x: index * (NODE_WIDTH + COLUMN_GAP),
        y: r * (ROW_HEIGHT + ROW_GAP),
      },
      width: NODE_WIDTH,
      height: HEAD + LINE * Math.min(keyColumns(t, pii, allColumns).length, lines) + 6,
      data: {
        label: (
          <TableCard
            table={t}
            pii={pii}
            all={allColumns}
            lines={lines}
            external={external?.has(t.id) ?? false}
          />
        ),
      },
      className: [
        "star-node",
        isFact(t) ? "star-fact" : "star-dimension",
        external?.has(t.id) ? "star-external" : "",
        matches(t) ? "" : "star-faded",
        onOpen ? "star-openable" : "",
      ].join(" "),
      draggable: true,
    };
  });
  const touches = (l: (typeof links)[number]) => l.from.id === hovered || l.to.id === hovered;
  const edges: Edge[] = links
    .filter((l) => !linesOnHover || touches(l))
    .map((l) => {
      // Hovering a table brings its lines forward and dims the rest.
      const lit = hovered !== null && touches(l);
      const dim = hovered !== null && !lit && !linesOnHover;
      return {
        id: l.id,
        source: l.from.id,
        target: l.to.id,
        label: l.label,
        style: {
          stroke: "var(--info)",
          strokeWidth: lit ? 2.2 : 1.4,
          opacity: dim ? 0.12 : lit ? 1 : 0.75,
        },
        markerEnd: { type: MarkerType.ArrowClosed, color: "var(--info)" },
      };
    });

  return (
    <div className="dawam-flow" role="group" aria-label="Star diagram" style={{ height: 520 }}>
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodesConnectable={false}
        elementsSelectable={false}
        nodesDraggable
        onNodesChange={(changes: NodeChange[]) =>
          setMoved((current) => {
            let next: Map<string, XYPosition> | null = null;
            for (const change of changes) {
              if (change.type === "position" && change.position) {
                next ??= new Map(current);
                next.set(change.id, change.position);
              }
            }
            return next ?? current;
          })
        }
        onNodeClick={(_, node) => onOpen?.(node.id)}
        onNodeMouseEnter={(_, node) => setHovered(node.id)}
        onNodeMouseLeave={() => setHovered(null)}
        fitView
        proOptions={{ hideAttribution: true }}
      >
        <Background />
        <Controls showInteractive={false} />
      </ReactFlow>
    </div>
  );
}

function TableCard({
  table,
  pii,
  all = false,
  lines = MAX_LINES,
  external = false,
}: {
  table: DwTable;
  pii: PiiMarks;
  all?: boolean;
  lines?: number;
  external?: boolean;
}) {
  const derived = table.columns.filter((c) => pii.get(c.id)?.kind === "derived");
  const influenced = pii.get(table.id)?.kind === "influenced";
  const tableLabel = [
    derived.length > 0
      ? `${derived.length} PII-derived ${derived.length === 1 ? "column" : "columns"}: ${derived.map((c) => c.name).join(", ")}`
      : "",
    influenced ? "PII-influenced table" : "",
  ]
    .filter(Boolean)
    .join("; ");
  return (
    <div className="star-card">
      <div className="star-head">
        <span aria-hidden className="star-icon">
          {table.kind === "generated" ? <CalendarDays /> : <Table2 />}
        </span>
        <strong className="star-name font-mono text-mono">
          {external ? `${table.layer}.` : ""}
          {table.name}
        </strong>
        {tableLabel ? <PiiMarker label={tableLabel} /> : null}
        {external ? (
          <Badge variant="outline">{table.layer === "core" ? "Core" : "Mart"}</Badge>
        ) : isFact(table) ? (
          <Badge variant="accent">Fact</Badge>
        ) : null}
      </div>
      <ul>
        {keyColumns(table, pii, all)
          .slice(0, lines)
          .map((c) => (
            <li key={c.id} className="star-row">
              {c.role === "sk" || c.role === "nk" ? (
                <span className="star-tag star-tag-pk">PK</span>
              ) : c.role === "fk" ? (
                <span className="star-tag star-tag-fk">FK</span>
              ) : (
                <span aria-hidden className="star-tag-space" />
              )}
              <span className="star-column font-mono text-mono">{c.name}</span>
              {pii.get(c.id)?.kind === "derived" ? (
                <PiiMarker label={piiMarkLabel(pii.get(c.id)!)} />
              ) : null}
              <span className="star-type font-mono text-mono">{typeText(c.data_type)}</span>
            </li>
          ))}
      </ul>
    </div>
  );
}
