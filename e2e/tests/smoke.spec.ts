import { expect, test, type Page } from "@playwright/test";

// The main path through DAWAM, in a browser, against the full Compose stack with the fake
// LLM provider and the seeded PostgreSQL source (compose.e2e.yaml):
//   sign in -> create Workspace -> add member -> extract -> generate staging ->
//   generate core (accept its suggestions) -> map -> view lineage.
// Steps that have no screen yet (the admin's model setup, staging generation) go through
// the API with the browser's own session.

const ADMIN = { email: "admin@example.com", password: "e2e-admin-Passw0rd-2026" };
const MEMBER = { email: "member@example.com", password: "e2e-member-Passw0rd-2026" };
const STAGING_CUSTOMERS = "stg_shop_sales_customers";

/** A state-changing call as the signed-in browser: its cookies plus the CSRF header. */
async function api(page: Page, method: "GET" | "POST" | "PUT", path: string, data?: unknown) {
  const cookies = await page.context().cookies();
  const csrf = cookies.find((c) => c.name === "dawam_csrf")?.value ?? "";
  const response = await page.request.fetch(`/api/v1${path}`, {
    method,
    data,
    headers: { "X-CSRF-Token": csrf },
  });
  expect(response.ok(), `${method} ${path}: ${await response.text()}`).toBeTruthy();
  return response.status() === 204 ? null : response.json();
}

test("the main path: sign in to lineage", async ({ page }) => {
  let workspaceId = "";

  await test.step("sign in as the first admin", async () => {
    await page.goto("/login");
    await page.getByLabel("Email").fill(ADMIN.email);
    await page.getByLabel("Password").fill(ADMIN.password);
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByRole("heading", { name: "Workspaces" })).toBeVisible();
  });

  await test.step("set up the fake model and a colleague (admin tasks with no screen here)", async () => {
    const provider = await api(page, "POST", "/admin/llm/providers", {
      name: "Fake",
      base_url: "http://llm.test/v1",
      internal: true,
    });
    const model = await api(page, "POST", `/admin/llm/providers/${provider.id}/models`, {
      name: "fake-model",
      roles: ["agent"],
    });
    const tested = await api(page, "POST", `/admin/llm/models/${model.id}/test`);
    expect(tested.test_ok).toBe(true);
    await api(page, "POST", "/admin/users", {
      email: MEMBER.email,
      display_name: "Mona Member",
      temporary_password: MEMBER.password,
    });
  });

  await test.step("create a Workspace", async () => {
    await page.goto("/");
    await page.getByRole("button", { name: "New workspace" }).first().click();
    const dialog = page.getByRole("dialog", { name: "New workspace" });
    await dialog.getByLabel("Name").fill("Smoke Shop");
    await dialog.getByLabel("Business domain").fill("Retail");
    // The only agent model is pre-selected as the Workspace's default.
    await expect(dialog.getByLabel("Default agent model")).toHaveValue(/[0-9a-f-]{36}/);
    await dialog.getByRole("button", { name: "Create Workspace" }).click();
    await page.waitForURL(/\/workspaces\/[0-9a-f-]{36}$/);
    workspaceId = page.url().split("/").pop() ?? "";
    await expect(page.getByRole("heading", { name: "Smoke Shop" })).toBeVisible();
    await expect(page.getByLabel("Your role: Owner")).toBeVisible();
  });

  await test.step("add a member", async () => {
    await page.getByRole("button", { name: "Add member" }).click();
    const dialog = page.getByRole("dialog", { name: "Add member" });
    await dialog.getByLabel("Email").fill(MEMBER.email);
    await dialog.getByRole("button", { name: "Add member" }).click();
    await expect(page.getByText("Mona Member is now")).toBeVisible();
    await expect(page.getByRole("row", { name: "Mona Member" })).toBeVisible();
  });

  await test.step("set up the Data Warehouse", async () => {
    await page.goto(`/workspaces/${workspaceId}?folder=dw/setup`);
    const setup = page.getByRole("dialog");
    await setup.getByRole("button", { name: "Set up Data Warehouse" }).click();
    await expect(setup.getByRole("heading", { name: "Data Warehouse setup" })).toBeVisible();
  });

  await test.step("add the Source System and its Connection to the seeded database", async () => {
    await page.goto(`/workspaces/${workspaceId}?folder=systems`);
    await page.getByRole("button", { name: "Add system" }).click();
    const dialog = page.getByRole("dialog", { name: "Add Source System" });
    await dialog.getByLabel("Name").fill("Shop");
    await dialog.getByLabel("System Code").fill("shop");
    await dialog.getByRole("button", { name: "Add Source System" }).click();
    await page.waitForURL(/folder=systems%2F/);
    const systemFolder = new URL(page.url()).searchParams.get("folder");

    await page.goto(`/workspaces/${workspaceId}?folder=${systemFolder}/connection`);
    const connection = page.getByRole("form", { name: "Connection" });
    await connection.getByLabel("Host").fill("source-db");
    await connection.getByLabel("Database", { exact: true }).fill("shop");
    await connection.getByLabel("Username").fill("reader");
    await connection.getByLabel("Password").fill("reader");
    // Allowed Database Schemas are chips: type a name, press Enter.
    await connection.getByLabel("Add a Database Schema").fill("sales");
    await connection.getByLabel("Add a Database Schema").press("Enter");
    await connection.getByRole("button", { name: "Test connection" }).click();
    await expect(page.getByText(/Connection works/)).toBeVisible();
    await connection.getByRole("button", { name: "Save connection" }).click();
    await expect(page.getByText("Connection saved.")).toBeVisible();

    await test.step("extract its metadata", async () => {
      await page.goto(`/workspaces/${workspaceId}?folder=${systemFolder}/source-schema`);
      await page.getByRole("button", { name: "Extract metadata" }).click();
      // A background job on the worker; the latest-Snapshot line under the heading
      // refreshes with its counts when it finishes.
      await expect(page.getByText("2 tables and views").first()).toBeVisible({
        timeout: 90_000,
      });
    });
  });

  await test.step("generate the staging layer", async () => {
    // No screen starts this yet: the API does, as the same signed-in owner.
    await api(page, "POST", `/workspaces/${workspaceId}/data-warehouse/staging/generate`);
    await page.goto(`/workspaces/${workspaceId}?folder=dw/staging/mappings`);
    await expect(page.getByRole("button", { name: STAGING_CUSTOMERS, exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "stg_shop_sales_orders", exact: true })).toBeVisible();
  });

  await test.step("generate the core layer and accept its suggestions", async () => {
    await page.goto(`/workspaces/${workspaceId}?folder=dw/core/model`);
    await page.getByRole("button", { name: "Generate Core layer" }).click();

    // A background job on the worker; its design lands in Core > Model > Suggested (the fake
    // model designs a customer dimension and a sales fact, with the built-in date dimension).
    const pending = async () =>
      (await api(page, "GET", `/workspaces/${workspaceId}/data-warehouse/suggestions?layer=core`))
        .items.length;
    await expect.poll(pending, { timeout: 120_000, intervals: [2_000] }).toBeGreaterThan(0);

    await page.goto(`/workspaces/${workspaceId}?folder=dw/core/model&tab=suggested`);
    const table = page.getByRole("table", { name: "Suggested changes" });
    await expect(table).toBeVisible();
    // Accept what can be accepted (dimensions before the facts that need them) until none waits.
    for (let left = await pending(); left > 0; left = await pending()) {
      const accept = table.locator('button:not([aria-disabled="true"])', { hasText: "Accept" });
      const accepted = page.waitForResponse(
        (r) => /\/suggestions\/[^/]+\/accept$/.test(r.url()) && r.request().method() === "POST",
      );
      await accept.first().click();
      expect((await accepted).ok()).toBeTruthy();
      await expect.poll(pending).toBeLessThan(left);
    }
    await expect(page.getByText("No suggestions waiting")).toBeVisible();

    await page.goto(`/workspaces/${workspaceId}?folder=dw/core/model`);
    await expect(page.getByRole("button", { name: "dim_customer", exact: true })).toBeVisible();
    await expect(page.getByRole("button", { name: "fact_sales", exact: true })).toBeVisible();
  });

  await test.step("map a core column to staging", async () => {
    await page.goto(`/workspaces/${workspaceId}?folder=dw/core/mappings`);
    await page.getByRole("list", { name: "Core tables" }).getByRole("button", { name: /dim_customer/ }).click();
    await page.getByRole("button", { name: "Edit mapping of name", exact: true }).click();
    const form = page.getByRole("form", { name: "Mapping of name", exact: true });
    await form.getByRole("radio", { name: "Direct", exact: true }).click();
    await form.getByLabel("SQL expression").fill(`${STAGING_CUSTOMERS}.name`);
    await form.getByRole("button", { name: "Save mapping", exact: true }).click();
    // The dialog closes and the row shows the saved SQL.
    await expect(form).toBeHidden();
    await expect(
      page.getByRole("list", { name: "Column mappings" }).getByText(`${STAGING_CUSTOMERS}.name`),
    ).toBeVisible();
  });

  await test.step("view the lineage of the mapped column", async () => {
    const tables = await api(page, "GET", `/workspaces/${workspaceId}/data-warehouse/tables`);
    const dim = tables.items.find((t: { name: string }) => t.name === "dim_customer");
    const detail = await api(page, "GET", `/workspaces/${workspaceId}/data-warehouse/tables/${dim.id}`);
    const column = detail.columns.find((c: { name: string }) => c.name === "name");

    await page.goto(`/workspaces/${workspaceId}?folder=dw/lineage&node=${column.id}`);
    await expect(page.getByRole("heading", { name: "Lineage", exact: true })).toBeVisible();
    // The staging table the column is mapped from shows as a card on the graph.
    await expect(page.getByRole("group", { name: "Lineage canvas" })).toContainText(
      STAGING_CUSTOMERS,
    );
  });
});
