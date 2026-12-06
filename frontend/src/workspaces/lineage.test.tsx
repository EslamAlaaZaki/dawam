import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { LineageNode, NodeLineage } from "../api/lineage";
import type { Me } from "../api/queries";
import { LineageGraph } from "../diagrams/LineageGraph";
import { edgeStyle, groupCards, layoutLineage, splitLabel } from "../diagrams/lineageLayout";
import { currentLocation, setLocation } from "../test/navigation";
import { json, renderApp, setCsrfCookie, type ApiRequest } from "../test/renderApp";

const WORKSPACE_ID = "11111111-1111-4111-8111-111111111111";
const PATH = `/workspaces/${WORKSPACE_ID}`;
const API = `/api/v1/workspaces/${WORKSPACE_ID}`;
const DW = `${API}/data-warehouse`;

const ADA: Me = {
  id: "8d6f1c1e-1f43-4c1b-9b8f-5a1f2b3c4d5e",
  email: "ada@example.com",
  display_name: "Ada Lovelace",
  system_role: "user",
  must_change_password: false,
};

const id = (n: number) => `a0000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const node = (n: number, type: LineageNode["type"], label: string, layer: LineageNode["layer"]) =>
  ({ id: id(n), type, label, layer }) satisfies LineageNode;

const SRC = node(1, "src_column", "crm.dbo.orders.amount", "source");
const STATUS = node(2, "src_column", "crm.dbo.orders.status", "source");
const STG = node(3, "dw_column", "stg_orders.amount", "staging");
const STG_STATUS = node(4, "dw_column", "stg_orders.status", "staging");
const CORE_TABLE = node(5, "dw_table", "fact_orders", "core");
const CORE = node(6, "dw_column", "fact_orders.amount_c", "core");
const MART = node(7, "dw_column", "mart_orders.amount_m", "mart");
const KPI = node(8, "kpi", "Revenue", "kpi");
const OTHER_KPI = node(9, "kpi", "Margin", "kpi");

const STG_TABLE_ID = id(40);
const SYSTEM_ID = id(41);
const ORDERS_ID = id(42);

const edge = (n: number, kind: NodeLineage["edges"][number]["kind"], from: LineageNode, to: LineageNode) => ({
  id: id(100 + n),
  kind,
  from_id: from.id,
  to_id: to.id,
});

const KPI_LINEAGE: NodeLineage = {
  start: KPI,
  nodes: [SRC, STATUS, STG, STG_STATUS, CORE_TABLE, CORE, MART, KPI],
  edges: [
    edge(1, "value", SRC, STG),
    edge(2, "value", STATUS, STG_STATUS),
    edge(3, "uses", STG_STATUS, CORE_TABLE),
    edge(4, "value", STG, CORE),
    edge(5, "value", CORE, MART),
    edge(6, "kpi", MART, KPI),
  ],
};

/** A source column's lineage reaches every KPI it feeds. */
const SRC_LINEAGE: NodeLineage = {
  start: SRC,
  nodes: [SRC, STG, CORE, MART, KPI, OTHER_KPI],
  edges: [
    edge(1, "value", SRC, STG),
    edge(4, "value", STG, CORE),
    edge(5, "value", CORE, MART),
    edge(6, "kpi", MART, KPI),
    edge(7, "kpi", MART, OTHER_KPI),
  ],
};

const kpi = (n: LineageNode, systemId: string | null = null) => ({
  id: n.id,
  name: n.label,
  owner: "",
  source_system_id: systemId,
});

function backend(seen: ApiRequest[] = []) {
  return (r: ApiRequest) => {
    seen.push(r);
    switch (`${r.method} ${r.path}`) {
      case "GET /api/v1/me":
        return json(ADA);
      case `GET ${API}`:
        return json({
          id: WORKSPACE_ID,
          name: "Retail DW",
          description: "",
          domain: "",
          role: "viewer",
          permissions: ["workspace.view"],
          status: "active",
          archived_at: null,
          version: 1,
          created_at: "2026-01-05T09:00:00Z",
          updated_at: "2026-01-05T09:00:00Z",
        });
      case `GET ${API}/progress`:
        return json({ source_analysis: [], kpis: { status: "not_started" }, dw_modeling: [] });
      case `GET ${API}/members`:
        return json({ items: [] });
      case `GET ${DW}`:
        return json({ set_up: true, version: 1 });
      case `GET ${API}/systems`:
        return json({
          items: [{ id: SYSTEM_ID, name: "CRM", code: "crm" }],
          next_cursor: null,
        });
      case `GET ${API}/systems/${SYSTEM_ID}/schema`:
        return json({
          tables: [
            {
              id: ORDERS_ID,
              db_schema: "dbo",
              name: "orders",
              columns: [
                { id: SRC.id, name: "amount" },
                { id: STATUS.id, name: "status" },
              ],
            },
          ],
        });
      case `GET ${API}/kpis`:
        return json({
          items: [kpi(KPI), kpi(OTHER_KPI, SYSTEM_ID)],
          rule_suggestions: [],
          rejected_rule_suggestions: [],
          next_cursor: null,
        });
      case `GET ${DW}/tables`:
        return json({
          items:
            r.query.layer === "staging"
              ? [{ id: STG_TABLE_ID, name: "stg_orders", layer: "staging", column_count: 2 }]
              : [],
        });
      case `GET ${DW}/pii`:
        return json({ columns: [], tables: [], source_columns: [], kpis: [] });
      case `GET ${DW}/lineage`:
        return json(r.query.node === SRC.id ? SRC_LINEAGE : KPI_LINEAGE);
    }
    return undefined;
  };
}

const params = () => new URL(currentLocation(), "http://localhost").searchParams;

let clearCookie: () => void;
beforeEach(() => {
  clearCookie = setCsrfCookie();
});
afterEach(() => clearCookie());

describe("the lineage page", () => {
  it("shows the filters and asks for a KPI or a column without a node", async () => {
    renderApp(backend(), `${PATH}?folder=dw/lineage`);

    expect(await screen.findByText("Pick a KPI or a column to see its lineage")).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Show lineage of" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "KPI: Choose…" })).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Lineage canvas" })).not.toBeInTheDocument();
  });

  it("picks a KPI from its list, which puts it in the URL and shows its whole lineage", async () => {
    const seen: ApiRequest[] = [];
    renderApp(backend(seen), `${PATH}?folder=dw/lineage`);

    fireEvent.click(await screen.findByRole("button", { name: "KPI: Choose…" }));
    const list = await screen.findByRole("listbox", { name: "KPI" });
    fireEvent.click(await within(list).findByRole("option", { name: "Revenue" }));

    expect(params().get("node")).toBe(KPI.id);
    const canvas = await screen.findByRole("group", { name: "Lineage canvas" });
    expect(within(canvas).getByText("crm.dbo.orders")).toBeInTheDocument();
    expect(screen.getByText("8 nodes · 6 links")).toBeInTheDocument();
    const request = seen.find((r) => r.path === `${DW}/lineage`);
    expect(request?.query).toMatchObject({ node: KPI.id, direction: "both" });
    // Every KPI of the Workspace, a Source System's too, not only the Data Warehouse's.
    const kpis = seen.find((r) => r.path === `${API}/kpis`);
    expect(kpis?.query).not.toHaveProperty("data_warehouse");
    expect(kpis?.query).not.toHaveProperty("source_system_id");
  });

  it("groups the columns into a card per table, in a box per Layer", async () => {
    renderApp(backend(), `${PATH}?folder=dw/lineage&node=${KPI.id}`);
    const canvas = await screen.findByRole("group", { name: "Lineage canvas" });

    for (const layer of ["Source", "Staging", "Core", "Mart", "KPI"]) {
      expect(within(canvas).getAllByText(layer).length).toBeGreaterThan(0);
    }
    const orders = cardOf(canvas, "crm.dbo.orders");
    expect(within(orders).getByRole("button", { name: "amount" })).toBeInTheDocument();
    expect(within(orders).getByRole("button", { name: "status" })).toBeInTheDocument();
    // The table node is the card's header, its column a row.
    const fact = cardOf(canvas, "fact_orders");
    expect(within(fact).getByRole("button", { name: "amount_c" })).toBeInTheDocument();
    // The KPI shown for is marked: its card holds the picked node.
    expect(cardOf(canvas, "Revenue")).toHaveClass("border-primary");
  });

  it("shows a source column's lineage down to every KPI it feeds, its filters on Source", async () => {
    renderApp(backend(), `${PATH}?folder=dw/lineage&node=${SRC.id}`);
    const canvas = await screen.findByRole("group", { name: "Lineage canvas" });

    expect(within(canvas).getByText("Revenue")).toBeInTheDocument();
    expect(within(canvas).getByText("Margin")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Column" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "Source" })).toHaveAttribute("aria-pressed", "true");
    expect(await screen.findByRole("button", { name: "Source System: CRM" })).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Table: dbo.orders" })).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "Column: amount" })).toBeInTheDocument();
  });

  it("switches to a column's lineage on a right-click, but not on a table header's", async () => {
    renderApp(backend(), `${PATH}?folder=dw/lineage&node=${KPI.id}`);
    const canvas = await screen.findByRole("group", { name: "Lineage canvas" });

    fireEvent.contextMenu(within(cardOf(canvas, "fact_orders")).getByRole("button", { name: /^fact_orders/ }));
    expect(params().get("node")).toBe(KPI.id);

    fireEvent.contextMenu(within(cardOf(canvas, "crm.dbo.orders")).getByRole("button", { name: "amount" }));
    expect(params().get("node")).toBe(SRC.id);
    expect(screen.getByRole("button", { name: "Source" })).toHaveAttribute("aria-pressed", "true");
    const next = await screen.findByRole("group", { name: "Lineage canvas" });
    expect(await within(next).findByText("Margin")).toBeInTheDocument();
  });

  it("opens a card's details: each column's Comes from and Feeds into, linked to its page", async () => {
    renderApp(backend(), `${PATH}?folder=dw/lineage&node=${KPI.id}`);
    const canvas = await screen.findByRole("group", { name: "Lineage canvas" });

    fireEvent.click(within(cardOf(canvas, "fact_orders")).getByRole("button", { name: "amount_c" }));
    const dialog = await screen.findByRole("dialog", { name: "fact_orders" });
    expect(within(dialog).getByText("1 column in this lineage")).toBeInTheDocument();
    const columns = within(dialog).getByRole("table", { name: "Columns in this lineage" });
    const row = within(columns).getByRole("row", { current: true });
    expect(within(row).getByText("amount_c")).toBeInTheDocument();
    expect(within(row).getByRole("link", { name: /stg_orders\.amount/ })).toHaveTextContent(
      "Staging › Mappings",
    );
    expect(within(row).getByRole("link", { name: /mart_orders\.amount_m/ })).toBeInTheDocument();
    const steer = within(dialog).getByRole("table", {
      name: "Joins, filters, GROUP BY and lookups that steer this table",
    });
    expect(within(steer).getByText("whole table")).toBeInTheDocument();
    expect(within(steer).getByRole("link", { name: /stg_orders\.status/ })).toBeInTheDocument();
    expect(within(dialog).getByRole("link", { name: "Open in Core › Model" })).toHaveAttribute(
      "href",
      expect.stringContaining(`table=${CORE_TABLE.id}`),
    );

    const staged = within(row).getByRole("link", { name: /stg_orders\.amount/ });
    await waitFor(() => expect(staged).toHaveAttribute("href", expect.stringContaining(STG_TABLE_ID)));
    fireEvent.click(staged);
    expect(params().get("folder")).toBe("dw/staging/mappings");
    expect(params().get("table")).toBe(STG_TABLE_ID);
  });

  it("closes the details when another node is shown, by Back or the URL", async () => {
    renderApp(backend(), `${PATH}?folder=dw/lineage&node=${KPI.id}`);
    const canvas = await screen.findByRole("group", { name: "Lineage canvas" });
    fireEvent.click(within(cardOf(canvas, "fact_orders")).getByRole("button", { name: "amount_c" }));
    expect(await screen.findByRole("dialog", { name: "fact_orders" })).toBeInTheDocument();

    // The source column's lineage has a fact_orders card too: its dialog must not reopen.
    act(() => setLocation(`${PATH}?folder=dw/lineage&node=${SRC.id}`));
    const next = await screen.findByRole("group", { name: "Lineage canvas" });
    expect(await within(next).findByText("Margin")).toBeInTheDocument();
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("opens a source table at its Source schema, and marks the column shown", async () => {
    renderApp(backend(), `${PATH}?folder=dw/lineage&node=${SRC.id}`);
    const canvas = await screen.findByRole("group", { name: "Lineage canvas" });

    fireEvent.click(within(cardOf(canvas, "crm.dbo.orders")).getByRole("button", { name: /^crm\.dbo\.orders/ }));
    const dialog = await screen.findByRole("dialog", { name: "crm.dbo.orders" });
    expect(within(dialog).getByText("Shown")).toBeInTheDocument();
    expect(within(dialog).getByText("Source column")).toBeInTheDocument();
    const open = await within(dialog).findByRole("link", { name: "Open in CRM › Source schema" });
    expect(await within(dialog).findByText("CRM · 1 column in this lineage")).toBeInTheDocument();
    await waitFor(() => expect(open).toHaveAttribute("href", expect.stringContaining(ORDERS_ID)));
    fireEvent.click(open);
    expect(params().get("folder")).toBe(`systems/${SYSTEM_ID}/source-schema`);
    expect(params().get("table")).toBe(ORDERS_ID);
  });

  it("opens a KPI at the KPIs page", async () => {
    renderApp(backend(), `${PATH}?folder=dw/lineage&node=${KPI.id}`);
    const canvas = await screen.findByRole("group", { name: "Lineage canvas" });

    fireEvent.click(within(cardOf(canvas, "Revenue")).getByRole("button", { name: /^Revenue/ }));
    const dialog = await screen.findByRole("dialog", { name: "Revenue" });
    expect(within(dialog).getByText("Nothing: KPIs are the end of the lineage.")).toBeInTheDocument();
    // Checked on the link: the KPIs page itself needs a full KPI, which this mock leaves out.
    const target = hrefParams(within(dialog).getByRole("link", { name: "Open in KPIs" }));
    expect(target.get("folder")).toBe("dw/kpis");
    expect(target.get("kpi")).toBe(KPI.id);
  });

  it("opens a Source System's KPI at that system's KPIs page", async () => {
    renderApp(backend(), `${PATH}?folder=dw/lineage&node=${SRC.id}`);
    const canvas = await screen.findByRole("group", { name: "Lineage canvas" });

    fireEvent.click(within(cardOf(canvas, "Margin")).getByRole("button", { name: /^Margin/ }));
    const dialog = await screen.findByRole("dialog", { name: "Margin" });
    const target = hrefParams(await within(dialog).findByRole("link", { name: "Open in CRM › KPIs" }));
    expect(target.get("folder")).toBe(`systems/${SYSTEM_ID}/kpis`);
    expect(target.get("kpi")).toBe(OTHER_KPI.id);
  });
});

/** The query of a link's target. */
function hrefParams(link: HTMLElement): URLSearchParams {
  return new URL(link.getAttribute("href")!, "http://localhost").searchParams;
}

/** The card a table or KPI name heads. */
function cardOf(canvas: HTMLElement, name: string): HTMLElement {
  const card = within(canvas)
    .getAllByText(name)
    .map((el) => el.closest<HTMLElement>("[data-lineage-card]"))
    .find((el) => el !== null);
  if (!card) throw new Error(`No card ${name}`);
  return card;
}

describe("the lineage layout", () => {
  it("splits a node's label at the last dot into table and column", () => {
    expect(splitLabel("crm.dbo.orders.amount")).toEqual(["crm.dbo.orders", "amount"]);
    expect(splitLabel("fact_orders.amount_c")).toEqual(["fact_orders", "amount_c"]);
  });

  it("makes a card per table, a table node its header and a KPI its own card", () => {
    const { cards } = groupCards(KPI_LINEAGE.nodes);

    expect(cards.map((c) => [c.name, c.rows.length, c.head?.id ?? null])).toEqual([
      ["crm.dbo.orders", 2, null],
      ["stg_orders", 2, null],
      ["fact_orders", 1, CORE_TABLE.id],
      ["mart_orders", 1, null],
      ["Revenue", 0, KPI.id],
    ]);
  });

  it("puts each Layer in its own column, source first", () => {
    const layout = layoutLineage([KPI, MART, SRC, STG]);

    expect(layout.layers).toEqual(["source", "staging", "mart", "kpi"]);
    const xs = layout.cards.map((c) => layout.pos.get(c.id)!.x);
    expect(new Set(xs).size).toBe(4);
  });

  it("draws every edge kind in a theme token, uses and lookup dashed apart", () => {
    for (const kind of ["value", "kpi", "uses", "lookup"] as const) {
      expect(edgeStyle(kind).stroke).toMatch(/^var\(--[a-z0-9-]+\)$/);
    }
    expect(edgeStyle("value").strokeDasharray).toBeUndefined();
    expect(edgeStyle("uses").strokeDasharray).not.toEqual(edgeStyle("lookup").strokeDasharray);
  });
});

describe("the lineage canvas", () => {
  const draw = (nodes: LineageNode[], edges: NodeLineage["edges"], pii = new Map()) =>
    render(
      <LineageGraph
        layout={layoutLineage(nodes)}
        edges={edges}
        pickedId={nodes[0]!.id}
        pii={pii}
        onOpen={() => {}}
        onPick={() => {}}
      />,
    );

  it("marks the nodes the PII view lists, matched by id and not by label", () => {
    const twin = node(50, "dw_column", "mart_twins.amount_m", "mart");
    draw([SRC, MART, twin, STG, KPI], [], new Map([
      [SRC.id, { kind: "protected" as const, pseudonymised: false }],
      [MART.id, { kind: "derived" as const, pseudonymised: true }],
      [KPI.id, { kind: "influenced" as const, pseudonymised: false }],
    ]));
    const canvas = within(screen.getByRole("group", { name: "Lineage canvas" }));
    expect(canvas.getByRole("img", { name: "Protected Column" })).toBeInTheDocument();
    expect(canvas.getByRole("img", { name: "PII-influenced KPI" })).toBeInTheDocument();
    expect(canvas.getByRole("img", { name: "PII-derived, pseudonymised" })).toBeInTheDocument();
    expect(canvas.getAllByRole("img")).toHaveLength(3);
  });

  it("labels a KPI that links PII-derived columns as depending on them", () => {
    draw([KPI], [], new Map([[KPI.id, { kind: "dependent" as const, pseudonymised: false }]]));
    expect(screen.getByRole("img", { name: "Depends on PII-derived columns" })).toBeInTheDocument();
  });

  it("renders a 500-node lineage in under 2 s", () => {
    const layers: LineageNode["layer"][] = ["source", "staging", "core", "mart", "kpi"];
    const nodes = Array.from({ length: 500 }, (_, i) => {
      const layer = layers[i % layers.length] as LineageNode["layer"];
      return layer === "kpi"
        ? node(1000 + i, "kpi", `KPI ${i}`, layer)
        : node(1000 + i, "dw_column", `t${i % 40}.c${i}`, layer);
    });
    const edges = nodes.slice(1).map((n, i) => edge(1000 + i, "value", nodes[i] as LineageNode, n));

    const started = performance.now();
    draw(nodes, edges);
    // Time the render only: queries over 500 nodes are slow in jsdom, not in a browser.
    const elapsed = performance.now() - started;
    expect(screen.getByRole("group", { name: "Lineage canvas" })).toBeInTheDocument();

    expect(elapsed).toBeLessThan(2000);
  });
});
