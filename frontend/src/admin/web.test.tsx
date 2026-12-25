import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";

import type { Me } from "../api/queries";
import type { WebProvider, WebSettings } from "../api/web";
import {
  CSRF_TOKEN,
  json,
  renderApp,
  setCsrfCookie,
  type ApiRequest,
} from "../test/renderApp";
import { selectOption } from "../test/selectOption";

const ROOT: Me = {
  id: "0b6c1f0e-1f43-4c1b-9b8f-5a1f2b3c4d5e",
  email: "root@example.com",
  display_name: "Root Admin",
  system_role: "admin",
  must_change_password: false,
};

const SEARXNG: WebProvider = {
  kind: "searxng",
  label: "SearXNG",
  internal: true,
  base_url: "http://searxng:8080",
  has_api_key: false,
  config: null,
  test_warning: null,
  test_ok: null,
  test_error: null,
  last_tested_at: null,
  updated_at: "2026-01-05T09:00:00Z",
};

const LANGSEARCH: WebProvider = {
  kind: "langsearch",
  label: "LangSearch",
  internal: false,
  base_url: "https://api.langsearch.com/v1/web-search",
  has_api_key: true,
  config: null,
  test_warning: null,
  test_ok: null,
  test_error: null,
  last_tested_at: null,
  updated_at: "2026-01-05T09:00:00Z",
};

const OFF: WebSettings = {
  enabled: false,
  normal_provider: null,
  internal_provider: null,
  providers: [],
  presets: [],
  internal_backups: [],
  normal_backups: [],
  updated_at: null,
};

function as(handle: (r: ApiRequest) => Response | undefined) {
  return (request: ApiRequest) =>
    request.path === "/api/v1/me" ? json(ROOT) : handle(request);
}

let clearCookie: () => void;
beforeEach(() => {
  clearCookie = setCsrfCookie();
});
afterEach(() => clearCookie());

describe("web access admin page", () => {
  it("is linked from the admin navigation and says web access is off", async () => {
    renderApp(
      as((r) => (r.path === "/api/v1/admin/web" ? json(OFF) : undefined)),
      "/admin/web",
    );

    expect(await screen.findByText("Off: the assistant has no web access.")).toBeInTheDocument();
    const nav = screen.getByRole("navigation", { name: "Administration" });
    expect(
      within(nav).getByRole("link", { name: "Web access" }),
    ).toHaveAttribute("href", "/admin/web");
  });

  it("registers SearXNG and LangSearch", async () => {
    const requests = renderApp(
      as((r) => {
        if (r.path === "/api/v1/admin/web") return json(OFF);
        if (r.path === "/api/v1/admin/web/providers/searxng")
          return json({ ...OFF, providers: [SEARXNG] });
        if (r.path === "/api/v1/admin/web/providers/langsearch")
          return json({ ...OFF, providers: [LANGSEARCH, SEARXNG] });
        return undefined;
      }),
      "/admin/web",
    );

    fireEvent.click(await screen.findByRole("button", { name: "Add provider" }));
    fireEvent.click(screen.getByRole("button", { name: /SearXNG/ }));
    const searxDialog = within(await screen.findByRole("dialog", { name: "Set up SearXNG" }));
    fireEvent.change(searxDialog.getByLabelText("SearXNG URL"), {
      target: { value: "http://searxng:8080" },
    });
    fireEvent.click(searxDialog.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(requests).toContainEqual({
        method: "PUT",
        path: "/api/v1/admin/web/providers/searxng",
        query: {},
        csrf: CSRF_TOKEN,
        body: { base_url: "http://searxng:8080" },
      }),
    );

    await waitFor(() => expect(screen.queryByRole("dialog")).not.toBeInTheDocument());
    fireEvent.click(screen.getByRole("button", { name: "Add provider" }));
    await waitFor(() => expect(screen.getByRole("button", {name:/SearXNG/})).toBeDisabled());
    expect(screen.getByText("Added")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /LangSearch/ }));
    const langDialog = within(await screen.findByRole("dialog", { name: "Set up LangSearch" }));
    fireEvent.change(langDialog.getByLabelText("API key"), {
      target: { value: "sk-lang" },
    });
    fireEvent.click(langDialog.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(requests).toContainEqual({
        method: "PUT",
        path: "/api/v1/admin/web/providers/langsearch",
        query: {},
        csrf: CSRF_TOKEN,
        body: { api_key: "sk-lang" },
      }),
    );
  });

  it("tests a provider and shows why it failed", async () => {
    let tested = false;
    renderApp(
      as((r) => {
        if (r.path === "/api/v1/admin/web")
          return json({
            ...OFF,
            providers: [
              tested
                ? {
                    ...LANGSEARCH,
                    test_ok: false,
                    test_error: "LangSearch rejected the API key.",
                  }
                : LANGSEARCH,
            ],
          });
        if (r.path === "/api/v1/admin/web/providers/langsearch/test") {
          tested = true;
          return json({ ...LANGSEARCH, test_ok: false });
        }
        return undefined;
      }),
      "/admin/web",
    );

    const lang = await screen.findByRole("region", { name: "LangSearch" });
    fireEvent.click(within(lang).getByRole("button", { name: "Test" }));

    expect(
      await screen.findByText("LangSearch rejected the API key."),
    ).toBeInTheDocument();
    expect(screen.getByText("Test failed")).toBeInTheDocument();
  });

  it("turns web access on and picks the provider of each kind of Workspace", async () => {
    const both = { ...OFF, providers: [LANGSEARCH, SEARXNG] };
    const requests = renderApp(
      as((r) => {
        if (r.path !== "/api/v1/admin/web") return undefined;
        return r.method === "PUT"
          ? json({ ...both, ...(r.body as object), updated_at: "2026-01-06T09:00:00Z" })
          : json(both);
      }),
      "/admin/web",
    );

    const form = await screen.findByRole("form", { name: "Web access" });
    const internalGroup = within(form).getByRole("region",{name:"Search for internal-only Workspaces"});
    const internalOnly = within(internalGroup).getByRole("combobox",{name:"Pick a provider"});
    fireEvent.click(within(form).getByRole("switch"));
    // Internal-only Workspaces are offered internal providers only.
    fireEvent.click(internalOnly);
    expect(screen.queryByRole("option", { name: /LangSearch/ })).toBeNull();
    selectOption(internalOnly, "SearXNG (internal)");
    const normal = within(form).getByRole("combobox",{name:"Pick a provider"});
    selectOption(normal, "LangSearch (external)");
    fireEvent.click(within(form).getByLabelText("Take LangSearch out"));
    expect(within(form).getByText("None: no web search")).toBeInTheDocument();
    selectOption(normal,"SearXNG (internal)");
    selectOption(within(form).getByRole("combobox",{name:"Add a backup"}),"LangSearch (external)");
    fireEvent.click(within(form).getByLabelText("Move LangSearch up"));
    fireEvent.click(within(form).getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(requests).toContainEqual({
        method: "PUT",
        path: "/api/v1/admin/web",
        query: {},
        csrf: CSRF_TOKEN,
        body: {
          enabled: true,
          normal_provider: "langsearch",
          normal_backups: ["searxng"],
          internal_backups: [],
          internal_provider: "searxng",
        },
      }),
    );
    expect(
      await screen.findByText(/may search the web/),
    ).toBeInTheDocument();
  });
});

it("tests a custom POST before saving it and shows the service's answer on failure", async () => {
  const requests = renderApp(as(r => {
    if (r.path === "/api/v1/admin/web") return json(OFF);
    if (r.path === "/api/v1/admin/web/providers/test") return json({
      error:"No list of results at `items`.", answer:'{"data":[]}', results:[], warning:null, test_token:"proof",
    });
    if (r.path === "/api/v1/admin/web/providers") return json(OFF);
    return undefined;
  }),"/admin/web");
  fireEvent.click(await screen.findByRole("button",{name:"Add provider"}));
  fireEvent.click(screen.getByRole("button",{name:/Custom/}));
  const dialog = within(await screen.findByRole("dialog",{name:"Add a custom provider"}));
  selectOption(dialog.getByRole("combobox",{name:"Method"}),"POST");
  selectOption(dialog.getByRole("combobox",{name:"Send the key in"}),"Request body");
  fireEvent.click(dialog.getByRole("checkbox",{name:/as a list/}));
  fireEvent.click(dialog.getByRole("button",{name:"Add a fixed field"}));
  selectOption(dialog.getByLabelText("Where the field goes"),"Header");
  for (const [label,value] of Object.entries({
    "Name":"My API","Address":"https://lookup.example","API key":"fake","Body field":"secret",
    "Search text field":"q","List of results":"items","Link field":"url","Title field":"title",
    "Text field":"snippet","Extra field name":"X-Mode","Extra field value":"fast",
  })) {
    fireEvent.change(dialog.getByLabelText(label),{target:{value}});
  }
  fireEvent.click(dialog.getByRole("button",{name:"Test"}));
  expect((await dialog.findByText("Answer from the service")).closest("details")).toHaveAttribute("open");
  expect(dialog.getByText('{"data":[]}')).toBeVisible();
  expect(requests.at(-1)?.body).toMatchObject({kind:"custom",name:"My API",config:{
    method:"POST",key_place:"body",key_name:"secret",query_list:true,
    fixed:[{name:"X-Mode",place:"header",value:"fast"}],
  }});
  fireEvent.click(dialog.getByRole("button",{name:"Save"}));
  await waitFor(() => expect(requests.at(-1)).toMatchObject({
    method:"POST", path:"/api/v1/admin/web/providers", body:{test_token:"proof",name:"My API"},
  }));
});

it("shows a preset from the server and forgets the draft result when the key changes", async () => {
  const preset = {
    kind: "brave", label: "Brave", about: "Its own search index.", base_url: "https://example.org/search",
    config: {method: "GET", key_name: "X-Test-Key", query_field: "query", results_path: "web.results",
      title_path: "title", link_path: "url", text_path: "text"},
  };
  const requests = renderApp(as(r => {
    if (r.path === "/api/v1/admin/web") return json({...OFF, presets: [preset]});
    if (r.path === "/api/v1/admin/web/providers/test") return json({
      error: null, answer: null, warning: null, test_token: "receipt",
      results: [{title: "Example title", url: "https://example.org/", snippet: "Example snippet"}],
    });
    if (r.path === "/api/v1/admin/web/providers/brave") return json(OFF);
    return undefined;
  }), "/admin/web");
  fireEvent.click(await screen.findByRole("button", {name: "Add provider"}));
  fireEvent.click(screen.getByRole("button", {name: /Brave/}));
  const dialog = within(screen.getByRole("dialog"));
  expect(dialog.getByText("How DAWAM calls it").closest("details")).not.toHaveAttribute("open");
  expect(dialog.getByText("X-Test-Key")).toBeInTheDocument();
  const input = dialog.getByLabelText("API key");
  fireEvent.input(input, {target: {value: "first"}});
  fireEvent.click(dialog.getByRole("button", {name: "Test"}));
  expect(await dialog.findByText("Example title")).toBeVisible();
  fireEvent.input(input, {target: {value: "second"}});
  await waitFor(() => expect(dialog.queryByText("Example title")).toBeNull());
  fireEvent.click(dialog.getByRole("button", {name: "Save"}));
  await waitFor(() => expect(requests.at(-1)?.body).toEqual({api_key: "second"}));
});
