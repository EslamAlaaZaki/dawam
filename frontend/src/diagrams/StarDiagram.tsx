"use client";

import { KeyRound } from "lucide-react";
import { useState } from "react";
import { Background, Controls, MarkerType, ReactFlow, type Edge, type Node } from "@xyflow/react";
import "@xyflow/react/dist/style.css";

import type { DwTable } from "../api/dwModel";
import { NO_PII, piiMarkLabel, type PiiMarks } from "../api/piiView";
import { PiiMarker } from "./PiiMarker";
import { isFact, linksOf, ranks } from "./starModel";

const NODE_WIDTH = 220;
const COLUMN_GAP = 60;
const ROW_GAP = 90;
const ROW_HEIGHT = 170;
const HEAD = 34;
const LINE = 18;
const MAX_LINES = 6;

/** The columns worth drawing: keys, and a fact's measures (``all``: every column). */
function keyColumns(t: DwTable, pii: PiiMarks, all = false) {
  return all
    ? t.columns
    : t.columns.filter((c) => ["sk", "nk", "fk", "measure"].includes(c.role) || pii.has(c.id));
}

/** React Flow draws the Layer's tables as nodes and its foreign keys as role-labelled edges.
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
  /** Tables of another Layer this one references: drawn dashed, never opened. */
  external?: ReadonlySet<string>;
  /** Opens a table (a click on its card). */
  onOpen?: (tableId: string) => void;
}) {
  const [hovered, setHovered] = useState<string | null>(null);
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
      position: {
        x: index * (NODE_WIDTH + COLUMN_GAP),
        y: r * (ROW_HEIGHT + ROW_GAP),
      },
      width: NODE_WIDTH,
      height: HEAD + LINE * Math.min(keyColumns(t, pii, allColumns).length, lines),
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
        onOpen && !external?.has(t.id) ? "star-openable" : "",
      ].join(" "),
      draggable: false,
    };
  });
  const edges: Edge[] = links
    .filter((l) => !linesOnHover || l.from.id === hovered || l.to.id === hovered)
    .map((l) => ({
      id: l.id,
      source: l.from.id,
      target: l.to.id,
      label: l.label,
      style: { stroke: "var(--muted-foreground)" },
      markerEnd: { type: MarkerType.ArrowClosed, color: "var(--muted-foreground)" },
    }));

  return (
    <div className="dawam-flow" role="group" aria-label="Star diagram" style={{ height: 520 }}>
      <ReactFlow
        nodes={nodes}
        edges={edges}
        nodesConnectable={false}
        elementsSelectable={false}
        onNodeClick={(_, node) => {
          if (onOpen && !external?.has(node.id)) {
            onOpen(node.id);
          }
        }}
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
      <strong className="star-name font-mono text-mono">
        {external ? `${table.layer}.` : ""}
        {table.name}
      </strong>
      {tableLabel ? <PiiMarker label={tableLabel} /> : null}
      <small className="star-kind">
        {" "}
        {table.kind}
        {table.is_conformed ? " · conformed" : ""}
      </small>
      <ul>
        {keyColumns(table, pii, all)
          .slice(0, lines)
          .map((c) => (
            <li key={c.id} className="font-mono text-mono">
              {c.role === "sk" ? (
                <KeyRound aria-hidden className="star-key" />
              ) : null}
              {c.name}
              {pii.get(c.id)?.kind === "derived" ? (
                <PiiMarker label={piiMarkLabel(pii.get(c.id)!)} />
              ) : null}
              {c.role === "sk" ? " (SK)" : c.role === "fk" ? " (FK)" : ""}
            </li>
          ))}
      </ul>
    </div>
  );
}
