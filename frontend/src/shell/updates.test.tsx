import { cleanup, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { Me } from "../api/queries";
import { openMenu } from "../test/menus";
import { json, renderApp, setCsrfCookie, type ApiRequest } from "../test/renderApp";

const ADA: Me = {
  id: "8d6f1c1e-1f43-4c1b-9b8f-5a1f2b3c4d5e",
  email: "ada@example.com",
  display_name: "Ada Lovelace",
  system_role: "user",
  must_change_password: false,
};
const RELEASES = "https://github.com/EslamAlaaZaki/dawam/releases";

type Updates = Record<string, unknown>;
const AVAILABLE: Updates = {
  status: "ok",
  current: "1.4.0",
  latest: "1.9.0",
  newer_count: 5,
  includes_major: false,
  releases_url: RELEASES,
  checked_at: "2026-12-12T09:00:00Z",
};
const MAJOR: Updates = {
  ...AVAILABLE,
  latest: "2.1.0",
  newer_count: 7,
  includes_major: true,
};
const UP_TO_DATE: Updates = { ...AVAILABLE, latest: "1.4.0", newer_count: 0 };
const UNREACHABLE: Updates = {
  status: "unreachable",
  current: "1.4.0",
  releases_url: RELEASES,
};

/** The API: `first` answers the check when the app opens, `refreshed` the ↻ button's. */
function backend(first: Updates | number, refreshed: Updates | number = first) {
  const calls: ApiRequest[] = [];
  const handler = (r: ApiRequest) => {
    switch (`${r.method} ${r.path}`) {
      case "GET /api/v1/me":
        return json(ADA);
      case "GET /api/v1/version":
        return json({ name: "DAWAM", version: "1.4.0" });
      case "GET /api/v1/version/updates": {
        calls.push(r);
        const answer = r.query.refresh === "true" ? refreshed : first;
        return typeof answer === "number" ? json({}, answer) : json(answer);
      }
      case "GET /api/v1/workspaces":
        return json({ items: [], next_cursor: null });
      case "GET /api/v1/notifications":
        return json({ items: [], unread_count: 0, next_cursor: null });
      case "GET /api/v1/admin/llm/setup":
        return json({ complete: true });
    }
  };
  return { handler, calls };
}

let clearCookie: () => void;
beforeEach(() => {
  clearCookie = setCsrfCookie();
});
afterEach(() => clearCookie());

async function openUserMenu(name: string | RegExp = "Ada Lovelace") {
  const header = await screen.findByRole("banner");
  openMenu(await within(header).findByRole("button", { name }));
  return screen.findByRole("menu");
}

const refresh = () => screen.getByRole("menuitem", { name: "Check for updates" });

describe("the update check in the user menu", () => {
  it("asks once when the app opens and shows a dot and a link when a newer version is out", async () => {
    const api = backend(AVAILABLE);
    renderApp(api.handler, "/");

    const menu = await openUserMenu("User menu, update available");

    expect(await within(menu).findByText("DAWAM 1.9.0 is available ↗")).toBeInTheDocument();
    expect(within(menu).getByText("5 newer versions")).toBeInTheDocument();
    expect(within(menu).queryByText("Includes a major update")).not.toBeInTheDocument();
    const link = within(menu).getByRole("menuitem", {
      name: /DAWAM 1.9.0 is available/,
    });
    expect(link).toHaveAttribute("href", RELEASES);
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener");
    expect(api.calls).toHaveLength(1);
    expect(api.calls[0]!.query.refresh).toBe("false");
  });

  it("flags a major update", async () => {
    renderApp(backend(MAJOR).handler, "/");

    const menu = await openUserMenu("User menu, update available");

    expect(await within(menu).findByText("DAWAM 2.1.0 is available ↗")).toBeInTheDocument();
    expect(within(menu).getByText("7 newer versions")).toBeInTheDocument();
    expect(within(menu).getByText("Includes a major update")).toBeInTheDocument();
  });

  it("says 1 newer version in the singular", async () => {
    renderApp(backend({ ...AVAILABLE, newer_count: 1, latest: "1.5.0" }).handler, "/");

    const menu = await openUserMenu("User menu, update available");

    expect(await within(menu).findByText("1 newer version")).toBeInTheDocument();
  });

  it("shows no dot and says up to date when nothing newer is out", async () => {
    renderApp(backend(UP_TO_DATE).handler, "/");

    const menu = await openUserMenu();

    expect(await within(menu).findByText("DAWAM 1.4.0 is up to date")).toBeInTheDocument();
    expect(within(menu).getByText("Checked when you opened DAWAM")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /update available/ })).not.toBeInTheDocument();
  });

  it("shows nothing alarming and no dot when GitHub could not be reached on open", async () => {
    renderApp(backend(UNREACHABLE).handler, "/");

    const menu = await openUserMenu();

    expect(await within(menu).findByText("DAWAM 1.4.0")).toBeInTheDocument();
    expect(within(menu).getByText("Not checked for updates")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /update available/ })).not.toBeInTheDocument();
  });

  it("treats a failing check like an unreachable GitHub", async () => {
    renderApp(backend(500).handler, "/");

    const menu = await openUserMenu();

    expect(await within(menu).findByText("Not checked for updates")).toBeInTheDocument();
  });

  it("refreshes with refresh=true, shows Checking, and keeps the menu open", async () => {
    const api = backend(UP_TO_DATE, AVAILABLE);
    renderApp(api.handler, "/");
    const menu = await openUserMenu();
    await within(menu).findByText("DAWAM 1.4.0 is up to date");

    fireEvent.click(refresh());

    expect(await screen.findByText("DAWAM 1.9.0 is available ↗")).toBeInTheDocument();
    expect(screen.getByRole("menu")).toBeInTheDocument();
    expect(api.calls.map((c) => c.query.refresh)).toEqual(["false", "true"]);
    expect(
      screen.getByRole("button", {
        name: "User menu, update available",
        hidden: true,
      }),
    ).toBeInTheDocument();
  });

  it("shows Checking for updates… while it asks, with the button disabled", async () => {
    let release: () => void = () => {};
    const gate = new Promise<void>((resolve) => (release = resolve));
    const api = backend(UP_TO_DATE, UP_TO_DATE);
    renderApp(async (r) => {
      if (r.path === "/api/v1/version/updates" && r.query.refresh === "true") {
        await gate;
      }
      return api.handler(r);
    }, "/");
    const menu = await openUserMenu();
    await within(menu).findByText("DAWAM 1.4.0 is up to date");

    fireEvent.click(refresh());

    expect(await screen.findByText("Checking for updates…")).toBeInTheDocument();
    expect(screen.getByText("Asking GitHub")).toBeInTheDocument();
    expect(refresh()).toHaveAttribute("aria-disabled", "true");
    release();
    expect(await screen.findByText("Checked just now")).toBeInTheDocument();
  });

  it("says it could not reach GitHub after a refresh that failed", async () => {
    renderApp(backend(UP_TO_DATE, UNREACHABLE).handler, "/");
    const menu = await openUserMenu();
    await within(menu).findByText("DAWAM 1.4.0 is up to date");

    fireEvent.click(refresh());

    expect(
      await within(screen.getByRole("menu")).findByText("Couldn't reach GitHub. Try again later."),
    ).toBeInTheDocument();
    expect(screen.getByText("DAWAM 1.4.0")).toBeInTheDocument();
    await waitFor(() => expect(refresh()).not.toHaveAttribute("aria-disabled", "true"));
  });

  it("shows Not checked for updates, never Checking, while the first check is still loading", async () => {
    let release: () => void = () => {};
    const gate = new Promise<void>((resolve) => (release = resolve));
    const api = backend(AVAILABLE);
    renderApp(async (r) => {
      if (r.path === "/api/v1/version/updates") {
        await gate;
      }
      return api.handler(r);
    }, "/");

    const menu = await openUserMenu();

    expect(await within(menu).findByText("Not checked for updates")).toBeInTheDocument();
    expect(await within(menu).findByText(/^DAWAM \d+\.\d+\.\d+$/)).toBeInTheDocument();
    expect(within(menu).queryByText("Checking for updates…")).not.toBeInTheDocument();
    release();
  });

  it("says it could not reach GitHub after a ↻ that failed, never Checked just now", async () => {
    renderApp(backend(UP_TO_DATE, 500).handler, "/");
    const menu = await openUserMenu();
    await within(menu).findByText("DAWAM 1.4.0 is up to date");

    fireEvent.click(refresh());

    expect(
      await within(menu).findByText("Couldn't reach GitHub. Try again later."),
    ).toBeInTheDocument();
    expect(within(menu).queryByText("Checked just now")).not.toBeInTheDocument();
    expect(within(menu).queryByText("DAWAM 1.4.0 is up to date")).not.toBeInTheDocument();
  });

  it("also does so when the earlier status was unreachable, and not after a good ↻", async () => {
    renderApp(backend(UNREACHABLE, 500).handler, "/");
    const menu = await openUserMenu();
    await within(menu).findByText("Not checked for updates");

    fireEvent.click(refresh());

    expect(
      await within(menu).findByText("Couldn't reach GitHub. Try again later."),
    ).toBeInTheDocument();
    expect(within(menu).queryByText("Checked just now")).not.toBeInTheDocument();
  });

  it("does not ask again when the menu is closed and opened", async () => {
    const api = backend(AVAILABLE);
    renderApp(api.handler, "/");
    await openUserMenu("User menu, update available");
    fireEvent.keyDown(screen.getByRole("menu"), { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("menu")).not.toBeInTheDocument());
    await openUserMenu("User menu, update available");
    cleanup();

    expect(api.calls).toHaveLength(1);
  });
});
