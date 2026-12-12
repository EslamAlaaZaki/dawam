import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { Me } from "../api/queries";
import {
  apiError,
  json,
  renderApp,
  setCsrfCookie,
  type ApiRequest,
} from "../test/renderApp";

const ID = "11111111-1111-4111-8111-111111111111";
const API = `/api/v1/workspaces/${ID}`;
const PATH = `/workspaces/${ID}?folder=dw%2Fddl`;

const ADA: Me = {
  id: "8d6f1c1e-1f43-4c1b-9b8f-5a1f2b3c4d5e",
  email: "ada@example.com",
  display_name: "Ada Lovelace",
  system_role: "user",
  must_change_password: false,
};

function workspace(role: "owner" | "editor" | "viewer") {
  return {
    id: ID,
    name: "Retail DW",
    description: "",
    domain: "",
    role,
    permissions:
      role === "owner"
        ? ["workspace.view", "workspace.edit", "ddl.reset"]
        : ["workspace.view"],
    status: "active",
    archived_at: null,
    version: 1,
    created_at: "2026-01-05T09:00:00Z",
    updated_at: "2026-01-05T09:00:00Z",
  };
}

function file(
  path: string,
  layer: string | null,
  step: number | null,
  line_count = 10,
) {
  return {
    path,
    layer,
    table: layer ? path.split("/")[1]!.replace(".sql", "") : null,
    step,
    updated_at: "2026-12-10T14:05:00Z",
    line_count,
  };
}

const LISTING = {
  platform: "postgresql",
  items: [
    file("run-all.sql", null, null, 40),
    file("staging/stg_orders.sql", "staging", 1),
    file("core/dim_customer.sql", "core", 2, 6),
    file("mart/fct_sales.sql", "mart", 3),
  ],
};

const SQL: Record<string, string> = {
  "run-all.sql": "-- run-all\n",
  "staging/stg_orders.sql": "-- staging.stg_orders\n",
  "core/dim_customer.sql":
    "-- core.dim_customer · DAWAM DDL for PostgreSQL\n-- Table\nCREATE TABLE IF NOT EXISTS core.dim_customer (\n    customer_key BIGINT NOT NULL\n);\n",
  "mart/fct_sales.sql": "-- mart.fct_sales\n",
};

function backend(role: "owner" | "editor" | "viewer", listing = LISTING) {
  return (r: ApiRequest) => {
    const route = `${r.method} ${r.path}`;
    switch (route) {
      case "GET /api/v1/me":
        return json(ADA);
      case `GET ${API}`:
        return json(workspace(role));
      case `GET ${API}/members`:
        return json({ items: [] });
      case `GET ${API}/data-warehouse`:
        return json({
          set_up: true,
          version: 1,
          target_platform: "postgresql",
        });
      case `GET ${API}/data-warehouse/ddl/files`:
        return json(listing);
      case `POST ${API}/data-warehouse/ddl/reset`:
        return json(
          {
            job_id: "j1",
            status: "queued",
            created_at: "2026-12-11T09:00:00Z",
          },
          202,
        );
    }
    const prefix = `GET ${API}/data-warehouse/ddl/files/`;
    if (route.startsWith(prefix)) {
      const text = SQL[route.slice(prefix.length)];
      return text === undefined
        ? undefined
        : new Response(text, {
            headers: { "Content-Type": "application/sql" },
          });
    }
    return undefined;
  };
}

let clearCookie: () => void;
beforeEach(() => {
  clearCookie = setCsrfCookie();
});
afterEach(() => clearCookie());

describe("the DDL page", () => {
  it("lists run-all.sql first, then each Layer's files numbered by run step", async () => {
    renderApp(backend("viewer"), PATH);

    const nav = await screen.findByRole("list", {
      name: "Files, in run order",
    });
    const buttons = within(nav).getAllByRole("button");
    expect(buttons.map((b) => b.textContent)).toEqual([
      "run-all.sql",
      "Staging1",
      "stg_orders.sql",
      "Core1",
      "dim_customer.sql",
      "Mart1",
      "fct_sales.sql",
    ]);
    expect(within(nav).getByText("Staging")).toBeInTheDocument();
    expect(within(nav).getByText("Core")).toBeInTheDocument();
    expect(within(nav).getByText("Mart")).toBeInTheDocument();
    expect(
      screen.getByText(/Scripts for PostgreSQL, one per table/),
    ).toBeInTheDocument();
  });

  it("shows a file's full path on hover", async () => {
    renderApp(backend("viewer"), PATH);

    expect(
      await screen.findByRole("button", { name: /dim_customer/ }),
    ).toHaveAttribute("title", "core/dim_customer.sql");
  });

  it("filters the files by name and keeps the groups that match", async () => {
    renderApp(backend("viewer"), PATH);

    fireEvent.change(await screen.findByRole("searchbox"), {
      target: { value: "dim_" },
    });

    const nav = screen.getByRole("list", { name: "Files, in run order" });
    expect(
      within(nav)
        .getAllByRole("button")
        .map((b) => b.textContent),
    ).toEqual(["Core1", "dim_customer.sql"]);

    fireEvent.change(screen.getByRole("searchbox"), {
      target: { value: "nothing" },
    });
    expect(screen.getByText("No file matches.")).toBeInTheDocument();
  });

  it("collapses and expands a folder group", async () => {
    renderApp(backend("viewer"), PATH);

    const core = await screen.findByRole("button", { name: /^Core/ });
    fireEvent.click(core);
    expect(
      screen.queryByRole("button", { name: /dim_customer\.sql/ }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /run-all\.sql/ }),
    ).toBeInTheDocument();
    fireEvent.click(core);
    expect(
      screen.getByRole("button", { name: /dim_customer\.sql/ }),
    ).toBeInTheDocument();
  });

  it("opens on the first table file and shows another file's text when picked", async () => {
    renderApp(backend("viewer"), PATH);

    expect(
      await screen.findByText("stg_orders.sql", { selector: "span" }),
    ).toBeInTheDocument();
    const section = await screen.findByRole("region", { name: "File" });
    expect(
      await within(section).findByText("staging/stg_orders.sql"),
    ).toBeInTheDocument();
    expect(
      await within(section).findByText("-- staging.stg_orders"),
    ).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /dim_customer\.sql/ }));

    expect(
      await within(section).findByText(
        /CREATE TABLE IF NOT EXISTS core.dim_customer/,
      ),
    ).toBeInTheDocument();
    expect(
      within(section).getByText("core/dim_customer.sql"),
    ).toBeInTheDocument();
    expect(within(section).getByText(/6 lines/)).toBeInTheDocument();
    expect(within(section).getByText("-- Table")).toHaveClass("text-primary");
    expect(
      within(section).getByText(
        "-- core.dim_customer · DAWAM DDL for PostgreSQL",
      ),
    ).toHaveClass("text-subtle-foreground");
  });

  it("copies the file and links its download and the zip", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });
    renderApp(backend("viewer"), PATH);

    fireEvent.click(
      await screen.findByRole("button", { name: /dim_customer\.sql/ }),
    );
    await screen.findByText(/CREATE TABLE IF NOT EXISTS/);
    fireEvent.click(screen.getByRole("button", { name: "Copy" }));

    await waitFor(() =>
      expect(writeText).toHaveBeenCalledWith(SQL["core/dim_customer.sql"]),
    );
    expect(screen.getByRole("link", { name: "Download" })).toHaveAttribute(
      "href",
      `${API}/data-warehouse/ddl/files/core/dim_customer.sql`,
    );
    expect(
      screen.getByRole("link", { name: "Download all (.zip)" }),
    ).toHaveAttribute("href", `${API}/data-warehouse/ddl/zip`);
  });

  it("hides Reset DDL files from editors and viewers", async () => {
    renderApp(backend("viewer"), PATH);

    await screen.findByRole("link", { name: "Download all (.zip)" });
    expect(
      screen.queryByRole("button", { name: "Reset DDL files" }),
    ).not.toBeInTheDocument();
  });

  it("asks an owner to confirm, then starts the reset job", async () => {
    const requests = renderApp(backend("owner"), PATH);

    fireEvent.click(
      await screen.findByRole("button", { name: "Reset DDL files" }),
    );
    const dialog = await screen.findByRole("dialog", {
      name: "Reset DDL files?",
    });
    expect(dialog).toHaveTextContent("Runs as a job. Only owners can reset.");
    expect(requests.some((r) => r.method === "POST")).toBe(false);

    fireEvent.click(
      within(dialog).getByRole("button", { name: "Reset DDL files" }),
    );

    await waitFor(() =>
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument(),
    );
    const post = requests.find((r) => r.method === "POST");
    expect(post?.path).toBe(`${API}/data-warehouse/ddl/reset`);
    expect(
      await screen.findByText(/Resetting the DDL files/),
    ).toBeInTheDocument();
  });

  it("says so when a reset is already running", async () => {
    renderApp((r) => {
      if (r.method === "POST") {
        return apiError(409, "ddl_reset_running", "Running.");
      }
      return backend("owner")(r);
    }, PATH);

    fireEvent.click(
      await screen.findByRole("button", { name: "Reset DDL files" }),
    );
    const dialog = await screen.findByRole("dialog");
    fireEvent.click(
      within(dialog).getByRole("button", { name: "Reset DDL files" }),
    );

    expect(
      await screen.findByText("A reset is already running."),
    ).toBeInTheDocument();
  });

  it("shows the empty state when the model has no tables", async () => {
    renderApp(
      backend("owner", {
        platform: "postgresql",
        items: [file("run-all.sql", null, null, 3)],
      }),
      PATH,
    );

    expect(await screen.findByText("No DDL files yet")).toBeInTheDocument();
    expect(
      screen.getByText(/A file appears here for each table/),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("link", { name: "Download all (.zip)" }),
    ).not.toBeInTheDocument();
  });
});
