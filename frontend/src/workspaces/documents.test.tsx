import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { openMenu } from "../test/menus";
import type { SourcedFile, SuggestedFile, WorkspaceFile } from "../api/files";
import type { Me } from "../api/queries";
import type { SourceSystem } from "../api/systems";
import type { Workspace, WorkspaceRole } from "../api/workspaces";
import {
  apiError,
  json,
  renderApp,
  setCsrfCookie,
  type ApiRequest,
} from "../test/renderApp";

const WORKSPACE_ID = "11111111-1111-4111-8111-111111111111";
const SYSTEM_ID = "33333333-3333-4333-8333-333333333333";
const FOLDER = `/workspaces/${WORKSPACE_ID}?folder=systems/${SYSTEM_ID}/documents`;
const WAREHOUSE = {
  set_up: true,
  id: "22222222-2222-4222-8222-222222222222",
  target_platform: "postgresql",
  layer_schemas: { staging: "stg", core: "core", mart: "mart" },
  naming_rules: {
    case_style: "snake",
    dimension_prefix: "dim_",
    fact_prefix: "fact_",
    bridge_prefix: "bridge_",
  },
  date_dimension: {
    start_year: 2010,
    end_year: 2030,
    weekend_days: ["friday", "saturday"],
    include_hijri: false,
    fiscal_year_start_month: 1,
    include_time_dimension: false,
  },
  set_up_at: "2026-01-05T09:00:00Z",
  updated_at: "2026-01-05T09:00:00Z",
  version: 1,
};
const NOTES_ID = "55555555-5555-4555-8555-555555555555";
const FILES = `/api/v1/workspaces/${WORKSPACE_ID}/systems/${SYSTEM_ID}/files`;

const ADA: Me = {
  id: "8d6f1c1e-1f43-4c1b-9b8f-5a1f2b3c4d5e",
  email: "ada@example.com",
  display_name: "Ada Lovelace",
  system_role: "user",
  must_change_password: false,
};

const PERMISSIONS: Record<WorkspaceRole, Workspace["permissions"]> = {
  owner: ["file.upload", "workspace.view"],
  editor: ["file.upload", "workspace.view"],
  viewer: ["workspace.view"],
};

function workspace(role: WorkspaceRole): Workspace {
  return {
    id: WORKSPACE_ID,
    name: "Retail DW",
    description: "",
    domain: "",
    role,
    permissions: PERMISSIONS[role],
    status: "active",
    archived_at: null,
    version: 1,
    created_at: "2026-01-05T09:00:00Z",
    updated_at: "2026-01-05T09:00:00Z",
  };
}

const CBS: SourceSystem = {
  id: SYSTEM_ID,
  workspace_id: WORKSPACE_ID,
  name: "Core Banking",
  code: "cbs",
  description: "",
  business_owner: "",
  technical_owner: "",
  version: 1,
  code_locked: false,
  created_at: "2026-01-05T09:00:00Z",
  updated_at: "2026-01-05T09:00:00Z",
};

const SAD: WorkspaceFile = {
  id: "44444444-4444-4444-8444-444444444444",
  workspace_id: WORKSPACE_ID,
  owner_kind: "source_system",
  owner_id: SYSTEM_ID,
  name: "sad.pdf",
  kind: "uploaded",
  mime: "application/pdf",
  size: 2048,
  text_status: "no_text_found",
  index_status: "indexed",
  index_error: null,
  embedding_error: null,
  text_only: false,
  updated_by: ADA.id,
  updated_at: "2026-01-05T09:00:00Z",
};

function backend(
  role: WorkspaceRole,
  files: WorkspaceFile[],
  handle: (r: ApiRequest) => Response | undefined = () => undefined,
) {
  return (r: ApiRequest) => {
    switch (`${r.method} ${r.path}`) {
      case "GET /api/v1/me":
        return json(ADA);
      case `GET /api/v1/workspaces/${WORKSPACE_ID}`:
        return json(workspace(role));
      case `GET /api/v1/workspaces/${WORKSPACE_ID}/progress`:
        return json({
          source_analysis: [],
          kpis: { status: "not_started" },
          dw_modeling: [],
        });
      case `GET /api/v1/workspaces/${WORKSPACE_ID}/members`:
        return json({ items: [] });
      case `GET /api/v1/workspaces/${WORKSPACE_ID}/systems`:
        return json({ items: [CBS], next_cursor: null });
      case `GET ${FILES}`:
        return json({ items: files, next_cursor: null });
      default:
        return (
          handle(r) ??
          (`${r.method} ${r.path}` === `GET ${FILES}/suggestions`
            ? json({ items: [] })
            : undefined)
        );
    }
  };
}

let clearCookie: () => void;
beforeEach(() => {
  clearCookie = setCsrfCookie();
});
afterEach(() => clearCookie());

describe("a Source System's Documents folder", () => {
  it("lists documents with a download link; a viewer cannot upload", async () => {
    renderApp(backend("viewer", [SAD]), FOLDER);

    const link = await screen.findByRole("link", { name: "sad.pdf" });
    expect(link).toHaveAttribute(
      "href",
      `/api/v1/workspaces/${WORKSPACE_ID}/files/${SAD.id}/download`,
    );
    const row = screen.getByRole("row", { name: /sad\.pdf/ });
    expect(row).toHaveTextContent("2.0 KB");
    expect(row).toHaveTextContent("No text found");
    expect(
      screen.queryByRole("form", { name: "Upload document" }),
    ).not.toBeInTheDocument();
    expect(
      screen.getByText("Only owners and editors can upload documents."),
    ).toBeInTheDocument();
  });

  it("shows each file's indexing status, with the error of a failed one", async () => {
    renderApp(
      backend("viewer", [
        SAD,
        {
          ...SAD,
          id: NOTES_ID,
          name: "queued.md",
          index_status: "queued",
        },
        {
          ...SAD,
          id: "55555555-5555-4555-8555-555555555555",
          name: "broken.pdf",
          index_status: "failed",
          index_error: "parser exploded",
        },
      ]),
      FOLDER,
    );

    await screen.findByRole("link", { name: "sad.pdf" });
    expect(screen.getByRole("row", { name: /sad\.pdf/ })).toHaveTextContent(
      "Indexed",
    );
    expect(screen.getByRole("row", { name: /queued\.md/ })).toHaveTextContent(
      "Queued",
    );
    const failed = screen.getByRole("row", { name: /broken\.pdf/ });
    expect(failed).toHaveTextContent("Failed");
    expect(failed).toHaveTextContent("parser exploded");
  });

  it("shows the note of an indexed file, e.g. which OCR engine read its scans", async () => {
    renderApp(
      backend("viewer", [
        {
          ...SAD,
          index_note: "The self-hosted OCR engine read the scanned pages.",
        },
      ]),
      FOLDER,
    );

    await screen.findByRole("link", { name: "sad.pdf" });
    const row = screen.getByRole("row", { name: /sad\.pdf/ });
    expect(row).toHaveTextContent("Indexed");
    expect(row).toHaveTextContent("self-hosted OCR engine read");
  });

  it("marks an indexed file whose passages were not embedded, with the reason", async () => {
    renderApp(
      backend("viewer", [
        {
          ...SAD,
          embedding_error: "Embedding failed: input rejected",
          text_only: true,
        },
        {
          ...SAD,
          id: NOTES_ID,
          name: "partly.md",
          embedding_error:
            "3 of 80 passages could not be embedded: input rejected",
        },
      ]),
      FOLDER,
    );

    await screen.findByRole("link", { name: "sad.pdf" });
    const textOnly = screen.getByRole("row", { name: /sad\.pdf/ });
    expect(textOnly).toHaveTextContent("Text only");
    expect(textOnly).not.toHaveTextContent("Indexed");
    expect(
      within(textOnly).getByRole("img", {
        name: "Embedding failed: input rejected",
      }),
    ).toBeInTheDocument();
    const partly = screen.getByRole("row", { name: /partly\.md/ });
    expect(partly).toHaveTextContent("Indexed");
    expect(
      within(partly).getByRole("img", { name: /3 of 80 passages/ }),
    ).toBeInTheDocument();
  });

  it("lets an editor upload a document", async () => {
    // Node's fetch cannot serialise jsdom's File (it goes as "[object File]"), so watch
    // what the app puts into the form instead of what reaches the wire.
    const appended: [string, FormDataEntryValue][] = [];
    const append = FormData.prototype.append;
    vi.spyOn(FormData.prototype, "append").mockImplementation(function (
      this: FormData,
      name: string,
      value: string | Blob,
      filename?: string,
    ) {
      appended.push([name, value as FormDataEntryValue]);
      return append.call(this, name, value as Blob, filename);
    } as typeof FormData.prototype.append);
    const files: WorkspaceFile[] = [];
    const requests = renderApp(
      backend("editor", files, (r) => {
        if (r.method === "POST" && r.path === FILES) {
          files.push(SAD);
          return json(SAD, 201);
        }
      }),
      FOLDER,
    );

    fireEvent.click(await screen.findByRole("button", { name: "Upload" }));
    const form = await screen.findByRole("form", { name: "Upload document" });
    const input = within(form).getByLabelText("File");
    fireEvent.change(input, {
      target: {
        files: [new File(["%PDF-1.4"], "sad.pdf", { type: "application/pdf" })],
      },
    });
    fireEvent.click(within(form).getByRole("button", { name: "Upload" }));

    expect(
      await screen.findByRole("link", { name: "sad.pdf" }),
    ).toBeInTheDocument();
    const post = requests.find((r) => r.method === "POST" && r.path === FILES);
    expect(post?.csrf).toBeTruthy();
    // The file goes as multipart form data, under the name "file", with its bytes.
    expect(String(post?.body)).toMatch(/name="file"/);
    const [name, sent] = appended.find(([key]) => key === "file") ?? [];
    expect(name).toBe("file");
    expect((sent as File).name).toBe("sad.pdf");
    const bytes = await new Promise<string>((resolve) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result));
      reader.readAsText(sent as File);
    });
    expect(bytes).toBe("%PDF-1.4");
    vi.restoreAllMocks();
  });

  it("shows why an upload is refused", async () => {
    renderApp(
      backend("editor", [], (r) =>
        r.method === "POST" && r.path === FILES
          ? apiError(
              415,
              "unsupported_file_type",
              "That file type is not allowed.",
            )
          : undefined,
      ),
      FOLDER,
    );

    fireEvent.click(await screen.findByRole("button", { name: "Upload" }));
    const form = await screen.findByRole("form", { name: "Upload document" });
    fireEvent.change(within(form).getByLabelText("File"), {
      target: { files: [new File(["x"], "run.exe")] },
    });
    fireEvent.click(within(form).getByRole("button", { name: "Upload" }));

    await waitFor(() =>
      expect(within(form).getByRole("alert")).toHaveTextContent(
        "That file type is not allowed.",
      ),
    );
  });

  it("offers the whole area as a zip, with the author of each file", async () => {
    renderApp(backend("viewer", [{ ...SAD, updated_by: ADA.id }]), FOLDER);

    const zip = await screen.findByRole("link", {
      name: "Download all as zip",
    });
    expect(zip).toHaveAttribute("href", `${FILES}/download`);
    expect(screen.getByRole("row", { name: /sad\.pdf/ })).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /Edit/ }),
    ).not.toBeInTheDocument();
  });

  it("lets an editor edit a text file in the browser and replace a binary one", async () => {
    const NOTES: WorkspaceFile = {
      ...SAD,
      id: NOTES_ID,
      name: "notes.md",
      mime: "text/markdown",
    };
    const requests = renderApp(
      backend("editor", [SAD, NOTES], (r) => {
        if (
          r.path ===
          `/api/v1/workspaces/${WORKSPACE_ID}/files/${NOTES_ID}/content`
        ) {
          return r.method === "PUT"
            ? json(NOTES)
            : json({ file: NOTES, content: "# Old" });
        }
      }),
      FOLDER,
    );

    openMenu(
      await screen.findByRole("button", { name: "Actions for notes.md" }),
    );
    fireEvent.click(
      await screen.findByRole("menuitem", { name: "Edit notes.md" }),
    );
    const editor = await screen.findByRole("form", { name: "Edit notes.md" });
    const box = await within(editor).findByLabelText("Content");
    expect(box).toHaveValue("# Old");
    fireEvent.change(box, { target: { value: "# New" } });
    fireEvent.click(within(editor).getByRole("button", { name: "Save" }));

    await waitFor(() =>
      expect(
        screen.queryByRole("form", { name: "Edit notes.md" }),
      ).not.toBeInTheDocument(),
    );
    const put = requests.find((r) => r.method === "PUT");
    expect(put?.body).toEqual({ content: "# New" });
    expect(screen.getByLabelText("Replace sad.pdf")).toBeInTheDocument();
  });
});

describe("downloading a Markdown file", () => {
  const NOTES: WorkspaceFile = {
    ...SAD,
    id: NOTES_ID,
    name: "notes.md",
    mime: "text/markdown",
  };
  const URL = `/api/v1/workspaces/${WORKSPACE_ID}/files/${NOTES_ID}/download`;

  it("links the name to the PDF", async () => {
    renderApp(backend("viewer", [SAD, NOTES]), FOLDER);

    const link = await screen.findByRole("link", { name: "notes.md" });

    expect(link).toHaveAttribute("href", `${URL}?format=pdf`);
    expect(link).toHaveAttribute("download", "notes.pdf");
    expect(screen.getByRole("link", { name: "sad.pdf" })).toHaveAttribute(
      "href",
      `/api/v1/workspaces/${WORKSPACE_ID}/files/${SAD.id}/download`,
    );
  });

  it("offers PDF and Markdown in the menu, for a viewer too", async () => {
    renderApp(backend("viewer", [NOTES]), FOLDER);

    openMenu(
      await screen.findByRole("button", { name: "Actions for notes.md" }),
    );

    const pdf = await screen.findByRole("menuitem", {
      name: "Download as PDF",
    });
    expect(pdf).toHaveAttribute("href", `${URL}?format=pdf`);
    expect(
      screen.getByRole("menuitem", { name: "Download as Markdown" }),
    ).toHaveAttribute("href", URL);
    expect(screen.getAllByRole("menuitem")).toHaveLength(2);
  });

  it("keeps Edit and Delete after the downloads for an editor", async () => {
    renderApp(backend("editor", [NOTES]), FOLDER);

    openMenu(
      await screen.findByRole("button", { name: "Actions for notes.md" }),
    );

    await screen.findByRole("menuitem", { name: "Download as PDF" });
    expect(
      screen.getAllByRole("menuitem").map((item) => item.textContent),
    ).toEqual(["Download as PDF", "Download as Markdown", "Edit", "Delete…"]);
  });

  it("keeps Download for the other types", async () => {
    renderApp(backend("editor", [SAD]), FOLDER);

    openMenu(
      await screen.findByRole("button", { name: "Actions for sad.pdf" }),
    );

    await screen.findByRole("menuitem", { name: "Download" });
    expect(
      screen.queryByRole("menuitem", { name: /Download as/ }),
    ).not.toBeInTheDocument();
  });
});

describe("deleting a file", () => {
  it("lets an editor delete a file after confirming, and the list drops it", async () => {
    let files = [SAD];
    const requests = renderApp((r: ApiRequest) => {
      if (r.method === "GET" && r.path === FILES) {
        return json({ items: files, next_cursor: null });
      }
      if (
        r.method === "DELETE" &&
        r.path === `/api/v1/workspaces/${WORKSPACE_ID}/files/${SAD.id}`
      ) {
        files = [];
        return new Response(null, { status: 204 });
      }
      return backend("editor", files)(r);
    }, FOLDER);

    openMenu(
      await screen.findByRole("button", { name: "Actions for sad.pdf" }),
    );
    fireEvent.click(await screen.findByRole("menuitem", { name: "Delete…" }));
    const dialog = await screen.findByRole("dialog", {
      name: "Delete sad.pdf?",
    });
    expect(dialog).toHaveTextContent("search passages and embeddings");
    expect(requests.some((r) => r.method === "DELETE")).toBe(false);
    fireEvent.click(within(dialog).getByRole("button", { name: "Delete" }));

    expect(await screen.findByText("Deleted sad.pdf.")).toBeInTheDocument();
    await waitFor(() =>
      expect(
        screen.queryByRole("link", { name: "sad.pdf" }),
      ).not.toBeInTheDocument(),
    );
    expect(requests.filter((r) => r.method === "DELETE")).toHaveLength(1);
  });

  it("offers a viewer the download items only, no delete", async () => {
    renderApp(backend("viewer", [SAD]), FOLDER);

    openMenu(
      await screen.findByRole("button", { name: "Actions for sad.pdf" }),
    );

    expect(
      await screen.findByRole("menuitem", { name: "Download" }),
    ).toBeInTheDocument();
    expect(screen.getAllByRole("menuitem")).toHaveLength(1);
  });
});

describe("the Data Warehouse's file area", () => {
  it("lists its files", async () => {
    const DDL: SourcedFile = {
      ...SAD,
      id: NOTES_ID,
      owner_kind: "data_warehouse",
      kind: "ai_generated",
      name: "ddl.sql",
      mime: "application/sql",
      source: {
        kind: "data_warehouse",
        id: WAREHOUSE.id,
        name: "Data Warehouse",
      },
    };
    const CBS_FILE: SourcedFile = {
      ...SAD,
      source: { kind: "source_system", id: SYSTEM_ID, name: "Core Banking" },
    };
    renderApp((r) => {
      switch (`${r.method} ${r.path}`) {
        case `GET /api/v1/workspaces/${WORKSPACE_ID}/data-warehouse`:
          return json(WAREHOUSE);
        case `GET /api/v1/workspaces/${WORKSPACE_ID}/files`:
          return json({ items: [DDL, CBS_FILE], next_cursor: null });
        case `GET /api/v1/workspaces/${WORKSPACE_ID}/files/suggestions`:
          return json({ items: [] });
        default:
          return backend("viewer", [])(r);
      }
    }, `/workspaces/${WORKSPACE_ID}?folder=dw/files`);

    expect(
      await screen.findByRole("link", { name: "ddl.sql" }),
    ).toBeInTheDocument();
    // Every file of the Workspace, with its Source and Origin.
    expect(screen.getByRole("row", { name: /ddl\.sql/ })).toHaveTextContent(
      "Data Warehouse",
    );
    expect(screen.getByRole("row", { name: /ddl\.sql/ })).toHaveTextContent(
      "AI generated",
    );
    expect(screen.getByRole("row", { name: /sad\.pdf/ })).toHaveTextContent(
      "Core Banking",
    );
    expect(screen.getByRole("row", { name: /sad\.pdf/ })).toHaveTextContent(
      "Uploaded",
    );
    expect(
      screen.getByRole("link", { name: "Download all as zip" }),
    ).toHaveAttribute(
      "href",
      `/api/v1/workspaces/${WORKSPACE_ID}/data-warehouse/files/download`,
    );
  });
});

const SUGGESTION: SuggestedFile = {
  id: "66666666-6666-4666-8666-666666666666",
  source: { kind: "source_system", id: SYSTEM_ID, name: "Core Banking" },
  name: "gaps.md",
  mime: "text/markdown",
  size: 4096,
  action: "added",
  was_new: true,
  current_kind: null,
  current_updated_at: null,
  origin: "chat",
  conversation_id: null,
  created_at: "2026-12-07T10:14:00Z",
};

function suggested(
  role: WorkspaceRole,
  items: SuggestedFile[],
  handle: (r: ApiRequest) => Response | undefined = () => undefined,
) {
  return backend(role, [SAD], (r) =>
    r.method === "GET" && r.path === `${FILES}/suggestions`
      ? json({ items })
      : handle(r),
  );
}

describe("the Suggested tab of Documents", () => {
  it("counts the suggestions, marks the tab while any waits and tells the three actions apart", async () => {
    renderApp(
      suggested("editor", [
        SUGGESTION,
        {
          ...SUGGESTION,
          id: "a",
          name: "notes.md",
          action: "updated",
          was_new: false,
          current_kind: "uploaded",
          current_updated_at: "2026-12-01T09:00:00Z",
          origin: "job",
        },
        {
          ...SUGGESTION,
          id: "b",
          name: "old.md",
          action: "out_of_date",
          was_new: false,
          current_kind: "uploaded",
          current_updated_at: "2026-12-07T09:00:00Z",
        },
      ]),
      FOLDER,
    );

    const tab = await screen.findByRole("tab", { name: /Suggested/ });
    await waitFor(() => expect(tab).toHaveTextContent("3"));
    fireEvent.mouseDown(tab);

    const added = await screen.findByRole("row", { name: /gaps\.md/ });
    expect(added).toHaveTextContent("Added");
    expect(added).toHaveTextContent("From chat");
    expect(screen.getByRole("row", { name: /notes\.md/ })).toHaveTextContent(
      "Updated",
    );
    expect(screen.getByRole("row", { name: /notes\.md/ })).toHaveTextContent(
      "From a background job",
    );
    const stale = screen.getByRole("row", { name: /old\.md/ });
    expect(stale).toHaveTextContent("Out of date");
    // An out-of-date suggestion can only be rejected.
    expect(
      within(stale).queryByRole("button", { name: /Accept/ }),
    ).not.toBeInTheDocument();
    expect(
      within(stale).getByRole("button", { name: /Reject/ }),
    ).toBeInTheDocument();
  });

  it("offers a Markdown suggestion as PDF or Markdown, and other types as a plain download", async () => {
    const URL = `/api/v1/workspaces/${WORKSPACE_ID}/files/suggestions/${SUGGESTION.id}/download`;
    renderApp(
      suggested("viewer", [
        SUGGESTION,
        {
          ...SUGGESTION,
          id: "c",
          name: "ddl.sql",
          mime: "application/sql",
        },
      ]),
      FOLDER,
    );
    fireEvent.mouseDown(await screen.findByRole("tab", { name: /Suggested/ }));

    const markdown = await screen.findByRole("row", { name: /gaps\.md/ });
    const sql = screen.getByRole("row", { name: /ddl\.sql/ });
    openMenu(
      within(markdown).getByRole("button", {
        name: /Download suggested gaps\.md/,
      }),
    );
    expect(
      await screen.findByRole("menuitem", { name: "Download as PDF" }),
    ).toHaveAttribute("href", `${URL}?format=pdf`);
    expect(
      screen.getByRole("menuitem", { name: "Download as Markdown" }),
    ).toHaveAttribute("href", URL);

    expect(
      within(sql).getByRole("link", {
        name: /Download suggested ddl\.sql/,
        hidden: true,
      }),
    ).toHaveAttribute(
      "href",
      `/api/v1/workspaces/${WORKSPACE_ID}/files/suggestions/c/download`,
    );
  });

  it("accepts and rejects a suggestion through the API", async () => {
    const calls: string[] = [];
    renderApp(
      suggested(
        "editor",
        [SUGGESTION, { ...SUGGESTION, id: "a", name: "b.md" }],
        (r) => {
          if (r.method === "POST" || r.method === "DELETE") {
            calls.push(`${r.method} ${r.path}`);
            return r.method === "POST"
              ? json(SAD)
              : new Response(null, { status: 204 });
          }
          return undefined;
        },
      ),
      FOLDER,
    );
    fireEvent.mouseDown(await screen.findByRole("tab", { name: /Suggested/ }));

    fireEvent.click(
      within(await screen.findByRole("row", { name: /gaps\.md/ })).getByRole(
        "button",
        { name: /Accept/ },
      ),
    );
    await waitFor(() =>
      expect(calls).toContain(
        `POST /api/v1/workspaces/${WORKSPACE_ID}/files/suggestions/${SUGGESTION.id}/accept`,
      ),
    );
    fireEvent.click(
      within(screen.getByRole("row", { name: /b\.md/ })).getByRole("button", {
        name: /Reject/,
      }),
    );
    await waitFor(() =>
      expect(calls).toContain(
        `DELETE /api/v1/workspaces/${WORKSPACE_ID}/files/suggestions/a`,
      ),
    );
  });

  it("lets a viewer download but not decide", async () => {
    renderApp(suggested("viewer", [SUGGESTION]), FOLDER);
    fireEvent.mouseDown(await screen.findByRole("tab", { name: /Suggested/ }));

    const row = await screen.findByRole("row", { name: /gaps\.md/ });
    expect(
      within(row).getByRole("button", { name: /Download/ }),
    ).toBeInTheDocument();
    expect(
      within(row).queryByRole("button", { name: /Accept/ }),
    ).not.toBeInTheDocument();
    expect(
      within(row).queryByRole("button", { name: /Reject/ }),
    ).not.toBeInTheDocument();
  });
});
