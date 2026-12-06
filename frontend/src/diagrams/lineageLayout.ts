// The lineage graph's geometry (after the ER diagram, spec §6.14): one card per table with
// the lineage's columns as its rows, a KPI its own card, the cards in a dashed box per
// Layer, edges from row to row. Pure, and linear in the size of the graph.
import type { LineageEdge, LineageNode } from "../api/lineage";
import type { Point, Rect } from "../workspaces/erLayout";

export type Layer = LineageNode["layer"];

export const LAYER_ORDER: Layer[] = ["source", "staging", "core", "mart", "kpi"];

/** A card's width, header and row heights, and the step from one Layer to the next. */
export const CARD_W = 180;
export const HEAD = 30;
export const ROW = 20;
const STEP = 284;
const GAP = 24;

/** A table (its lineage columns as rows, a table node as its header) or a KPI. */
export interface LineageCard {
  id: string;
  layer: Layer;
  /** The table's label (`crm.dbo.orders`, `fact_orders`) or the KPI's name. */
  name: string;
  kind: "table" | "kpi";
  /** The node the header stands for: the table node (`uses` and `lookup` point at it) or the KPI. */
  head: LineageNode | null;
  rows: LineageNode[];
}

/** Where a node sits: its card, and its row (`-1` for the header). */
export interface Slot {
  card: LineageCard;
  row: number;
  /** The column's own name (the label after the last dot); the label for a header. */
  name: string;
}

export interface LineageLayout {
  cards: LineageCard[];
  slots: Map<string, Slot>;
  layers: Layer[];
  pos: Map<string, Point>;
}

/** `crm.dbo.orders.amount` → [`crm.dbo.orders`, `amount`]; a label with no dot is its own table. */
export function splitLabel(label: string): [string, string] {
  const i = label.lastIndexOf(".");
  return i < 0 ? [label, label] : [label.slice(0, i), label.slice(i + 1)];
}

/** Group the nodes into cards, in the order they come (the API sorts them by Layer and label). */
export function groupCards(nodes: readonly LineageNode[]): {
  cards: LineageCard[];
  slots: Map<string, Slot>;
} {
  const byKey = new Map<string, LineageCard>();
  const slots = new Map<string, Slot>();
  for (const node of nodes) {
    if (node.type === "kpi") {
      const card: LineageCard = {
        id: node.id,
        layer: node.layer,
        name: node.label,
        kind: "kpi",
        head: node,
        rows: [],
      };
      byKey.set(`kpi:${node.id}`, card);
      slots.set(node.id, { card, row: -1, name: node.label });
      continue;
    }
    const [table, column] = node.type === "dw_table" ? [node.label, node.label] : splitLabel(node.label);
    const key = `${node.layer}:${table}`;
    let card = byKey.get(key);
    if (!card) {
      card = { id: key, layer: node.layer, name: table, kind: "table", head: null, rows: [] };
      byKey.set(key, card);
    }
    if (node.type === "dw_table") {
      card.head = node;
      slots.set(node.id, { card, row: -1, name: node.label });
    } else {
      slots.set(node.id, { card, row: card.rows.length, name: column });
      card.rows.push(node);
    }
  }
  return { cards: [...byKey.values()], slots };
}

export function cardHeight(card: LineageCard): number {
  return card.rows.length ? HEAD + 8 + card.rows.length * ROW : HEAD;
}

/** A column of cards per Layer, source on the left and KPIs on the right. */
export function layoutLineage(nodes: readonly LineageNode[]): LineageLayout {
  const { cards, slots } = groupCards(nodes);
  const layers = LAYER_ORDER.filter((l) => cards.some((c) => c.layer === l));
  const pos = new Map<string, Point>();
  layers.forEach((layer, li) => {
    let y = 40;
    for (const card of cards) {
      if (card.layer !== layer) continue;
      pos.set(card.id, { x: li * STEP + 20, y });
      y += cardHeight(card) + GAP;
    }
  });
  return { cards, slots, layers, pos };
}

/** A Layer's dashed box around its cards, wherever they were dragged. */
export function layerBox(
  cards: readonly LineageCard[],
  pos: ReadonlyMap<string, Point>,
): Rect {
  let x1 = Infinity;
  let y1 = Infinity;
  let x2 = -Infinity;
  let y2 = -Infinity;
  for (const card of cards) {
    const p = pos.get(card.id)!;
    x1 = Math.min(x1, p.x);
    y1 = Math.min(y1, p.y);
    x2 = Math.max(x2, p.x + CARD_W);
    y2 = Math.max(y2, p.y + cardHeight(card));
  }
  return { x: x1 - 20, y: y1 - 40, w: x2 - x1 + 40, h: y2 - y1 + 60 };
}

/** Where an edge meets a node: its row, or the middle of the header. */
function port(slot: Slot, p: Point, side: "out" | "in"): Point & { left: number } {
  const y = slot.row < 0 ? p.y + HEAD / 2 : p.y + HEAD + 4 + slot.row * ROW + ROW / 2;
  return { x: side === "out" ? p.x + CARD_W : p.x, y, left: p.x };
}

export interface EdgeShape {
  path: string;
  head: string;
  /** Where the hover label goes. */
  label: Point;
}

/** A curve from the right of one row to the left of the other, with an arrowhead; a target
 * left of its source is entered from its right. */
export function edgeShape(from: Slot, pFrom: Point, to: Slot, pTo: Point): EdgeShape {
  const p = port(from, pFrom, "out");
  const t = port(to, pTo, "in");
  const my = (p.y + t.y) / 2;
  if (t.x < p.x + 24) {
    const tx = t.left + CARD_W;
    return {
      path: `M${p.x} ${p.y}C${p.x + 48} ${p.y} ${tx + 48} ${t.y} ${tx + 6} ${t.y}`,
      head: `M${tx} ${t.y}L${tx + 8} ${t.y - 4}L${tx + 8} ${t.y + 4}Z`,
      label: { x: p.x + 40, y: my },
    };
  }
  const dx = Math.max(30, (t.x - p.x) / 2);
  return {
    path: `M${p.x} ${p.y}C${p.x + dx} ${p.y} ${t.x - dx} ${t.y} ${t.x - 6} ${t.y}`,
    head: `M${t.x} ${t.y}L${t.x - 8} ${t.y - 4}L${t.x - 8} ${t.y + 4}Z`,
    label: { x: (p.x + t.x) / 2, y: my },
  };
}

/** The edges by the node they leave and the node they enter. */
export function adjacency(edges: readonly LineageEdge[]): {
  out: Map<string, LineageEdge[]>;
  in: Map<string, LineageEdge[]>;
} {
  const out = new Map<string, LineageEdge[]>();
  const into = new Map<string, LineageEdge[]>();
  const add = (map: Map<string, LineageEdge[]>, id: string, e: LineageEdge) => {
    const list = map.get(id);
    if (list) list.push(e);
    else map.set(id, [e]);
  };
  for (const e of edges) {
    add(out, e.from_id, e);
    add(into, e.to_id, e);
  }
  return { out, in: into };
}

/** A node and everything on a path to or from it. */
export function reach(id: string, adj: ReturnType<typeof adjacency>): Set<string> {
  const seen = new Set([id]);
  for (const [map, end] of [
    [adj.out, "to_id"],
    [adj.in, "from_id"],
  ] as const) {
    const queue = [id];
    while (queue.length) {
      for (const e of map.get(queue.pop()!) ?? []) {
        if (!seen.has(e[end])) {
          seen.add(e[end]);
          queue.push(e[end]);
        }
      }
    }
  }
  return seen;
}

/** `value` and `kpi` edges are solid; `uses` dashed and `lookup` dotted (spec §6.14). */
export function edgeStyle(kind: LineageEdge["kind"]): {
  strokeDasharray?: string;
  stroke: string;
} {
  switch (kind) {
    case "uses":
      return { strokeDasharray: "6 4", stroke: "var(--warning-strong)" };
    case "lookup":
      return { strokeDasharray: "2 4", stroke: "var(--primary)" };
    case "kpi":
      return { stroke: "var(--success-strong)" };
    default:
      return { stroke: "var(--muted-foreground)" };
  }
}
