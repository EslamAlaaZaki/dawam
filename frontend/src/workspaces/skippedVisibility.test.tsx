// The Skipped lists are read only by members who may act on them (#702).
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it } from "vitest";

import { createApiClient } from "../api/client";
import { ApiClientContext } from "../api/context";
import { TooltipProvider } from "../components/ui/tooltip";
import { LinkSuggestionsTab } from "./AutoLink";
import { MappingSuggestedTab } from "./MappingSuggestedTab";

const WORKSPACE_ID = "11111111-1111-4111-8111-111111111111";
const SKIP = {
  action: "branch",
  target: "core.dim_customer: Shop",
  reason: "No column",
};

function mount(ui: ReactNode): string[] {
  const paths: string[] = [];
  const fetch = async (input: RequestInfo | URL) => {
    const request = input instanceof Request ? input : new Request(input);
    const url = new URL(request.url);
    paths.push(url.pathname);
    const body = url.pathname.endsWith("/skipped-actions")
      ? { items: [SKIP] }
      : url.pathname.endsWith("/kpi-auto-link")
        ? { job: null, blocked: null }
        : {};
    return new Response(JSON.stringify(body), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  };
  const client = createApiClient({ baseUrl: "http://localhost", fetch });
  const queries = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <ApiClientContext.Provider value={client}>
      <QueryClientProvider client={queries}>
        <TooltipProvider>{ui}</TooltipProvider>
      </QueryClientProvider>
    </ApiClientContext.Provider>,
  );
  return paths;
}

const skippedRead = (paths: string[]) =>
  paths.some((p) => p.endsWith("/skipped-actions"));

describe("Skipped for members who can't edit", () => {
  const mappings = (editable: boolean) => (
    <MappingSuggestedTab
      workspaceId={WORKSPACE_ID}
      layer="core"
      suggestions={{ data: [], isPending: false, error: null }}
      filter="all"
      search=""
      lastRun={null}
      lastTable={null}
      canDecide
      editable={editable}
    />
  );
  const links = (canEdit: boolean) => (
    <LinkSuggestionsTab
      workspaceId={WORKSPACE_ID}
      canEdit={canEdit}
      suggestions={[]}
      systems={[]}
      onEdit={() => {}}
    />
  );

  it("the Mappings tab reads Skipped only for a member who edits the DW schema", async () => {
    const paths = mount(mappings(true));
    expect(await screen.findByText("Skipped (1)")).toBeInTheDocument();
    expect(skippedRead(paths)).toBe(true);
  });

  it("the Mappings tab never reads Skipped for a member who can't edit", async () => {
    const paths = mount(mappings(false));
    await screen.findByText(/No mapping suggestions|No suggestions/);
    expect(skippedRead(paths)).toBe(false);
  });

  it("Link suggestions reads and shows Skipped for a member who edits KPIs", async () => {
    const paths = mount(links(true));
    expect(await screen.findByText("Skipped (1)")).toBeInTheDocument();
    expect(skippedRead(paths)).toBe(true);
  });

  it("Link suggestions neither reads nor shows Skipped for a member who can't edit KPIs", async () => {
    const paths = mount(links(false));
    await screen.findByText("No link suggestions");
    await waitFor(() => expect(skippedRead(paths)).toBe(false));
    expect(screen.queryByText(/Skipped/)).not.toBeInTheDocument();
  });
});
