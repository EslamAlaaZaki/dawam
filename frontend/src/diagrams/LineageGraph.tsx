"use client";

import { Maximize, Minus, Plus } from "lucide-react";
import {
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type MouseEvent as ReactMouseEvent,
  type PointerEvent as ReactPointerEvent,
} from "react";

import { EDGE_KIND_LABELS, LAYER_LABELS, type LineageEdge, type LineageNode } from "../api/lineage";
import { NO_PII, piiMarkLabel, type PiiMarks } from "../api/piiView";
import { Button } from "../components/ui/button";
import { cn } from "../lib/utils";
import { fitView, zoomAt, type Point, type View } from "../workspaces/erLayout";
import { PiiMarker } from "./PiiMarker";
import {
  CARD_W,
  HEAD,
  ROW,
  adjacency,
  cardHeight,
  edgeShape,
  edgeStyle,
  layerBox,
  layoutLineage,
  reach,
  type LineageCard,
  type LineageLayout,
} from "./lineageLayout";

/** The lineage graph, laid out once per graph (the 500-node lineage stays quick). */
export function useLineageLayout(nodes: readonly LineageNode[]): LineageLayout {
  return useMemo(() => layoutLineage(nodes), [nodes]);
}

/** Search matches a card's name or one of its column names. */
function matches(card: LineageCard, layout: LineageLayout, q: string): boolean {
  return (
    q === "" ||
    card.name.toLowerCase().includes(q) ||
    card.rows.some((r) => layout.slots.get(r.id)!.name.toLowerCase().includes(q))
  );
}

/**
 * The lineage canvas (after the ER diagram): a dashed box per Layer, a card per table with
 * the lineage's columns as rows, edges from row to row. Pan (drag the background), zoom
 * (wheel or the buttons), fit, and cards that can be dragged (positions are not saved).
 * Hovering a column or KPI lights its path; hovering a link names its ends. A click opens a
 * card's details; a right-click on a column or KPI shows its lineage.
 */
export function LineageGraph({
  layout,
  edges,
  pickedId,
  openCardId = null,
  query = "",
  pii = NO_PII,
  onOpen,
  onPick,
}: {
  layout: LineageLayout;
  edges: readonly LineageEdge[];
  /** The column or KPI the lineage is shown for. */
  pickedId: string;
  /** The card whose details are open. */
  openCardId?: string | null;
  query?: string;
  /** The PII view's marks, matched to nodes by id. */
  pii?: PiiMarks;
  /** Open a card's details, with the clicked column (or the KPI) marked. */
  onOpen: (cardId: string, focusId: string | null) => void;
  /** Show the lineage of a column or KPI. */
  onPick: (node: LineageNode) => void;
}) {
  const adj = useMemo(() => adjacency(edges), [edges]);
  const shown = useMemo(
    () => edges.filter((e) => layout.slots.has(e.from_id) && layout.slots.has(e.to_id)),
    [edges, layout],
  );

  // Dragged positions and a zoomed or panned view last until the layout changes.
  const [dragged, setDragged] = useState<{ layout: LineageLayout; pos: Map<string, Point> } | null>(
    null,
  );
  const [manual, setManual] = useState<{ layout: LineageLayout; view: View } | null>(null);
  const [size, setSize] = useState({ w: 0, h: 0 });
  const [hoverId, setHoverId] = useState<string | null>(null);
  const [hoverEdge, setHoverEdge] = useState<string | null>(null);
  const [panning, setPanning] = useState(false);

  const pos = dragged?.layout === layout ? dragged.pos : layout.pos;
  const byLayer = useMemo(
    () => layout.layers.map((l) => ({ layer: l, cards: layout.cards.filter((c) => c.layer === l) })),
    [layout],
  );
  const fitted = useMemo(
    () => fitView(byLayer.map((b) => layerBox(b.cards, layout.pos)), size.w, size.h),
    [byLayer, layout, size],
  );
  const view = manual?.layout === layout ? manual.view : fitted;

  const canvasRef = useRef<HTMLDivElement>(null);
  const latest = useRef({ layout, pos, view, size });
  const suppressClick = useRef(false);
  const stopDrag = useRef<(() => void) | null>(null);
  useLayoutEffect(() => {
    latest.current = { layout, pos, view, size };
  });

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(([entry]) => {
      if (entry) setSize({ w: entry.contentRect.width, h: entry.contentRect.height });
    });
    observer.observe(canvas);
    return () => observer.disconnect();
  }, []);

  /** Change the view from the latest one (several wheel events may land between renders). */
  const updateView = (change: (view: View) => View) =>
    setManual((current) => {
      const now = latest.current;
      const base = current?.layout === now.layout ? current.view : now.view;
      return { layout: now.layout, view: change(base) };
    });

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const onWheel = (event: WheelEvent) => {
      event.preventDefault();
      const box = canvas.getBoundingClientRect();
      const factor = Math.exp(-event.deltaY * (event.ctrlKey ? 0.01 : 0.0015));
      updateView((v) => zoomAt(v, factor, event.clientX - box.left, event.clientY - box.top));
    };
    canvas.addEventListener("wheel", onWheel, { passive: false });
    return () => canvas.removeEventListener("wheel", onWheel);
  }, []);

  // A drag in progress when the canvas goes away leaves no window listeners behind.
  useEffect(() => () => stopDrag.current?.(), []);

  const zoomBy = (factor: number) =>
    updateView((v) => zoomAt(v, factor, latest.current.size.w / 2, latest.current.size.h / 2));

  function onPointerDown(event: ReactPointerEvent<HTMLDivElement>) {
    if (event.button !== 0) return;
    suppressClick.current = false;
    const card = (event.target as Element).closest<HTMLElement>("[data-lineage-card]");
    const id = card?.dataset.lineageCard;
    const now = latest.current;
    const start = { x: event.clientX, y: event.clientY };
    const origin = id ? now.pos.get(id)! : { x: now.view.x, y: now.view.y };
    const k = now.view.k;
    if (!id) setPanning(true);
    let moved = false;
    const move = (e: PointerEvent) => {
      const dx = e.clientX - start.x;
      const dy = e.clientY - start.y;
      if (!moved && Math.abs(dx) + Math.abs(dy) <= 3) return;
      if (!moved) {
        // Pin the view once something moves, so dragging a card does not refit around it.
        setManual({ layout: now.layout, view: now.view });
      }
      moved = true;
      if (id) {
        setDragged((current) => {
          const base = current?.layout === now.layout ? current.pos : now.layout.pos;
          const next = new Map(base);
          next.set(id, { x: origin.x + dx / k, y: origin.y + dy / k });
          return { layout: now.layout, pos: next };
        });
      } else {
        setManual({ layout: now.layout, view: { k, x: origin.x + dx, y: origin.y + dy } });
      }
    };
    const detach = () => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", end);
      window.removeEventListener("pointercancel", end);
      stopDrag.current = null;
    };
    const end = () => {
      detach();
      setPanning(false);
      // Swallow the click that ends a drag, but not a later one (the drag may end off the card).
      suppressClick.current = moved;
      setTimeout(() => {
        suppressClick.current = false;
      }, 0);
    };
    stopDrag.current?.();
    stopDrag.current = detach;
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", end);
    window.addEventListener("pointercancel", end);
  }

  // Stable handlers, so a hover re-renders only the cards it changes.
  const handlers = useRef({ onOpen, onPick });
  useLayoutEffect(() => {
    handlers.current = { onOpen, onPick };
  });
  const open = useCallback((cardId: string, focusId: string | null) => {
    if (suppressClick.current) {
      suppressClick.current = false;
      return;
    }
    handlers.current.onOpen(cardId, focusId);
  }, []);
  const pick = useCallback((event: ReactMouseEvent, node: LineageNode) => {
    event.preventDefault();
    setHoverId(null);
    handlers.current.onPick(node);
  }, []);

  const q = query.trim().toLowerCase();
  // A hovered node another lineage no longer has lights nothing.
  const hovered = hoverId !== null && layout.slots.has(hoverId) ? hoverId : null;
  const lit = useMemo(() => (hovered ? reach(hovered, adj) : null), [hovered, adj]);
  const edgeOn = hoverEdge !== null && shown.some((e) => e.id === hoverEdge) ? hoverEdge : null;

  const shapes = shown.map((e) => {
    const from = layout.slots.get(e.from_id)!;
    const to = layout.slots.get(e.to_id)!;
    const shape = edgeShape(from, pos.get(from.card.id)!, to, pos.get(to.card.id)!);
    const isHover = edgeOn === e.id;
    const on = edgeOn !== null ? isHover : !lit || (lit.has(e.from_id) && lit.has(e.to_id));
    return { e, shape, style: edgeStyle(e.kind), isHover, on };
  });
  const hoverShape = shapes.find((s) => s.isHover);
  const edgeLabel = hoverShape && {
    x: hoverShape.shape.label.x,
    y: hoverShape.shape.label.y,
    line1: `${fullName(hoverShape.e.from_id, layout)} → ${fullName(hoverShape.e.to_id, layout)}`,
    line2: EDGE_KIND_LABELS[hoverShape.e.kind],
    color: hoverShape.style.stroke,
  };

  return (
    <div className="lineage-diagram relative h-150 overflow-hidden rounded-b-lg">
      <div
        ref={canvasRef}
        role="group"
        aria-label="Lineage canvas"
        className="lineage-canvas absolute inset-0 overflow-hidden"
        data-panning={panning || undefined}
        style={{
          backgroundSize: `${20 * view.k}px ${20 * view.k}px`,
          backgroundPosition: `${view.x}px ${view.y}px`,
        }}
        onPointerDown={onPointerDown}
      >
        <div
          className="absolute top-0 left-0 origin-top-left"
          style={{ transform: `translate(${view.x}px, ${view.y}px) scale(${view.k})` }}
        >
          {byLayer.map(({ layer, cards }) => {
            const rect = layerBox(cards, pos);
            return (
              <div
                key={layer}
                className="lineage-box absolute"
                style={{ left: rect.x, top: rect.y, width: rect.w, height: rect.h }}
              >
                <span className="absolute top-2 left-3.5 text-sm font-semibold text-primary">
                  {LAYER_LABELS[layer]}
                </span>
              </div>
            );
          })}
          <svg className="absolute top-0 left-0 overflow-visible" width="1" height="1" aria-hidden>
            {shapes.map(({ e, shape, style, isHover, on }) => (
              <g key={e.id} className="lineage-edge" data-kind={e.kind} opacity={on ? 1 : 0.15}>
                <path
                  d={shape.path}
                  fill="none"
                  stroke={style.stroke}
                  strokeWidth={isHover ? 2.5 : 1.5}
                  strokeDasharray={style.strokeDasharray}
                />
                <path d={shape.head} fill={style.stroke} />
                <path
                  className="lineage-edge-hit"
                  d={shape.path}
                  onMouseEnter={() => setHoverEdge(e.id)}
                  onMouseLeave={() => setHoverEdge(null)}
                />
              </g>
            ))}
          </svg>
          {layout.cards.map((card) => (
            <Card
              key={card.id}
              card={card}
              layout={layout}
              at={pos.get(card.id)!}
              pickedId={pickedId}
              open={card.id === openCardId}
              lit={lit}
              dim={!matches(card, layout, q)}
              pii={pii}
              onHover={setHoverId}
              onOpen={open}
              onPick={pick}
            />
          ))}
          {edgeLabel && (
            <svg
              className="pointer-events-none absolute top-0 left-0 overflow-visible"
              width="1"
              height="1"
              aria-hidden
            >
              <text
                className="lineage-edge-label"
                x={edgeLabel.x}
                y={edgeLabel.y - 8}
                textAnchor="middle"
              >
                {edgeLabel.line1}
              </text>
              <text
                className="lineage-edge-kind"
                x={edgeLabel.x}
                y={edgeLabel.y + 8}
                textAnchor="middle"
                style={{ fill: edgeLabel.color }}
              >
                {edgeLabel.line2}
              </text>
            </svg>
          )}
        </div>
      </div>

      <div
        className="absolute top-3 left-3 rounded-md border border-border bg-surface-raised px-2.5 py-1 text-xs text-muted-foreground tabular-nums"
      >
        {layout.slots.size} nodes · {shown.length} links
      </div>

      <div
        className="absolute top-3 right-3 flex flex-wrap gap-3 rounded-md border border-border bg-surface-raised px-2.5 py-1.5 text-xs text-muted-foreground"
      >
        <span className="inline-flex items-center gap-1.5">
          <MouseIcon button="left" />
          <strong className="font-medium text-foreground">Click</strong> a card for its details
        </span>
        <span className="inline-flex items-center gap-1.5">
          <MouseIcon button="right" />
          <strong className="font-medium text-foreground">Right-click</strong> a column or KPI to
          show its lineage
        </span>
      </div>

      <Legend />

      <div
        className="absolute right-3 bottom-3 flex flex-col overflow-hidden rounded-lg border border-border bg-surface-raised shadow-overlay"
      >
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className="rounded-none"
          aria-label="Zoom in"
          onClick={() => zoomBy(1.25)}
        >
          <Plus aria-hidden />
        </Button>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className="rounded-none border-t-border"
          aria-label="Zoom out"
          onClick={() => zoomBy(0.8)}
        >
          <Minus aria-hidden />
        </Button>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          className="rounded-none border-t-border"
          aria-label="Fit to screen"
          onClick={() => {
            setManual(null);
            setDragged(null);
          }}
        >
          <Maximize aria-hidden />
        </Button>
      </div>
    </div>
  );
}

/** A node's full name: `table.column` for a column, the name for a table or KPI. */
export function fullName(nodeId: string, layout: LineageLayout): string {
  const slot = layout.slots.get(nodeId);
  if (!slot) return "";
  return slot.row < 0 ? slot.card.name : `${slot.card.name}.${slot.name}`;
}

/** Whether focus came from the keyboard (a click's focus does not light a path). */
const keyboardFocus = (el: Element) => {
  try {
    return el.matches(":focus-visible");
  } catch {
    return false;
  }
};

/** A table's or a KPI's card: the header, then a row per column in the lineage. */
const Card = memo(function Card({
  card,
  layout,
  at,
  pickedId,
  open,
  lit,
  dim,
  pii,
  onHover,
  onOpen,
  onPick,
}: {
  card: LineageCard;
  layout: LineageLayout;
  at: Point;
  pickedId: string;
  open: boolean;
  lit: Set<string> | null;
  dim: boolean;
  pii: PiiMarks;
  onHover: (id: string | null) => void;
  onOpen: (cardId: string, focusId: string | null) => void;
  onPick: (event: ReactMouseEvent, node: LineageNode) => void;
}) {
  const kpi = card.kind === "kpi";
  const headPicked = card.head?.id === pickedId;
  const holds = headPicked || card.rows.some((r) => r.id === pickedId);
  const on = !lit || (card.head !== null && lit.has(card.head.id)) || card.rows.some((r) => lit.has(r.id));
  const headMark = card.head ? pii.get(card.head.id) : undefined;
  return (
    <div
      data-lineage-card={card.id}
      className={cn(
        "absolute box-border flex cursor-grab flex-col overflow-hidden rounded-lg bg-surface-raised transition-opacity",
        holds ? "border-2 border-primary" : cn("border", open ? "border-primary" : "border-border-strong"),
        dim ? "opacity-20" : on ? "opacity-100" : "opacity-35",
      )}
      style={{ left: at.x, top: at.y, width: CARD_W, height: cardHeight(card) }}
    >
      <div
        className={cn(
          "flex w-full shrink-0 items-center gap-1.5 px-2.5",
          card.rows.length > 0 && "border-b border-border",
          headPicked ? "bg-primary-subtle" : "bg-surface",
        )}
        style={{ height: holds && card.rows.length === 0 ? HEAD - 2 : HEAD }}
      >
        <button
          type="button"
          aria-haspopup="dialog"
          title={
            kpi
              ? "Click: details · Right-click: show the lineage of this KPI"
              : "Click: details of this table"
          }
          className="flex min-w-0 flex-1 cursor-grab items-center justify-between gap-1.5 rounded-sm text-left focus-visible:outline-2 focus-visible:outline-primary"
          onClick={() => onOpen(card.id, kpi ? card.head!.id : null)}
          onContextMenu={(event) => {
            if (kpi) onPick(event, card.head!);
          }}
          onMouseEnter={() => onHover(card.head?.id ?? null)}
          onMouseLeave={() => onHover(null)}
          onFocus={(event) => {
            if (keyboardFocus(event.currentTarget)) onHover(card.head?.id ?? null);
          }}
          onBlur={() => onHover(null)}
        >
          <span
            className={cn(
              "min-w-0 truncate text-xs font-semibold",
              !kpi && "font-mono",
              headPicked ? "text-primary" : "text-foreground",
            )}
          >
            {card.name}
          </span>
          <span
            className={cn(
              "shrink-0 text-2xs font-medium",
              kpi ? "text-success-strong" : "text-subtle-foreground",
            )}
          >
            {kpi ? "KPI" : "table"}
          </span>
        </button>
        {headMark && <PiiMarker label={piiMarkLabel(headMark, kpi ? "KPI" : "")} />}
      </div>
      {card.rows.length > 0 && (
        <div className="pt-1">
          {card.rows.map((row) => {
            const name = layout.slots.get(row.id)!.name;
            const picked = row.id === pickedId;
            const mark = pii.get(row.id);
            return (
              <div key={row.id} className="flex items-center pe-2" style={{ height: ROW }}>
                <button
                  type="button"
                  aria-haspopup="dialog"
                  title={`${card.name}.${name}\nClick: details · Right-click: show its lineage`}
                  className={cn(
                    "block h-full min-w-0 flex-1 cursor-grab truncate px-2.5 text-left font-mono text-xs focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-primary",
                    picked
                      ? "bg-primary-subtle font-semibold text-primary"
                      : cn(
                          "hover:bg-muted",
                          lit && !lit.has(row.id) ? "text-subtle-foreground" : "text-foreground",
                        ),
                  )}
                  onClick={() => onOpen(card.id, row.id)}
                  onContextMenu={(event) => onPick(event, row)}
                  onMouseEnter={() => onHover(row.id)}
                  onMouseLeave={() => onHover(null)}
                  onFocus={(event) => {
                    if (keyboardFocus(event.currentTarget)) onHover(row.id);
                  }}
                  onBlur={() => onHover(null)}
                >
                  {name}
                </button>
                {mark && <PiiMarker label={piiMarkLabel(mark)} />}
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
});

/** A mouse with its left or right button filled, for the hint. */
function MouseIcon({ button }: { button: "left" | "right" }) {
  return (
    <svg
      aria-hidden
      width="12"
      height="16"
      viewBox="0 0 12 16"
      fill="none"
      className="shrink-0 stroke-subtle-foreground"
      strokeWidth="1.2"
    >
      <rect x="0.6" y="0.6" width="10.8" height="14.8" rx="5.4" />
      <path d={button === "left" ? "M6 0.6V6.5H0.6" : "M6 0.6V6.5H11.4"} />
      <path
        className="fill-primary stroke-none"
        d={button === "left" ? "M1 6V3.5A5 5 0 0 1 5.5 1V6Z" : "M11 6V3.5A5 5 0 0 0 6.5 1V6Z"}
      />
    </svg>
  );
}

/** What the card border and the four kinds of link mean. */
function Legend() {
  const kinds: LineageEdge["kind"][] = ["value", "uses", "lookup", "kpi"];
  return (
    <ul
      aria-label="Legend"
      className="absolute bottom-3 left-3 m-0 flex list-none flex-col gap-1 rounded-lg border border-border bg-surface-raised px-3 py-2 text-xs text-muted-foreground"
    >
      <li className="flex items-center gap-2">
        <span aria-hidden className="box-border h-2.5 w-7 rounded-sm border-2 border-primary" />
        What the lineage is shown for
      </li>
      {kinds.map((kind) => {
        const style = edgeStyle(kind);
        return (
          <li key={kind} className="flex items-center gap-2">
            <svg aria-hidden width="28" height="8">
              <path
                d="M0 4H28"
                stroke={style.stroke}
                strokeWidth="1.5"
                strokeDasharray={style.strokeDasharray}
              />
            </svg>
            {EDGE_KIND_LABELS[kind]}
          </li>
        );
      })}
    </ul>
  );
}

