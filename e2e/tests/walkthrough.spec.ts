import { expect, test, type Locator, type Page } from "@playwright/test";

// The core flows with the keyboard only (spec #231: WCAG AA, keyboard navigation):
// sign in, open the New workspace popup, open a Workspace, browse its folders, manage users.
// Nothing here clicks. It is a Playwright project that depends on smoke.spec.ts
// (playwright.config.ts) and uses the Workspace that journey leaves behind.

const ADMIN = { email: "admin@example.com", password: "e2e-admin-Passw0rd-2026" };
// A fresh address each run, so a rerun on the same stack still creates a user.
const EMAIL = `keyboard-${Date.now()}@example.com`;

/** Describe the focused element and check where its outline is drawn. */
async function focused(page: Page) {
  return page.evaluate(() => {
    const el = document.activeElement as HTMLElement | null;
    if (!el || el === document.body) {
      return null;
    }
    const role = el.getAttribute("role") ?? el.tagName.toLowerCase();
    // Tree items outline the label; workspace card links outline their ::after overlay.
    const target = role === "treeitem" ? el.querySelector(":scope > .folder-label") ?? el : el;
    const style = getComputedStyle(target, el.matches("article a") ? "::after" : undefined);
    return {
      role,
      name: (el.getAttribute("aria-label") ?? el.textContent ?? "").trim(),
      ring: style.outlineStyle !== "none" && parseFloat(style.outlineWidth) >= 2,
    };
  });
}

/** Reach a control by Tab and verify the focus indicator at every stop. */
async function tabTo(page: Page, target: Locator) {
  await expect(target).toBeVisible();
  const focusedTarget = target.and(page.locator(":focus"));
  for (let i = 0; i < 60; i += 1) {
    await page.keyboard.press("Tab");
    const now = await focused(page);
    if (!now) {
      continue;
    }
    // The skip link uses a shadow as its focus indicator.
    expect(now.ring || now.name === "Skip to the page", `focus ring on ${now.role} "${now.name.slice(0, 40)}"`).toBe(true);
    if (await focusedTarget.count()) {
      return;
    }
  }
  throw new Error(`Tab never reached ${target} within 60 stops`);
}

test("the core flows by keyboard alone", async ({ page }) => {
  await test.step("sign in", async () => {
    await page.goto("/login");
    await tabTo(page, page.getByRole("textbox", { name: "Email", exact: true }));
    await page.keyboard.type(ADMIN.email);
    // The password field follows the "Forgot your password?" link.
    await tabTo(page, page.getByLabel("Password", { exact: true }));
    await page.keyboard.type(ADMIN.password);
    await page.keyboard.press("Enter");
    await expect(page.getByRole("heading", { level: 1, name: "Workspaces", exact: true })).toBeVisible();
  });

  await test.step("the first Tab on a signed-in page is the skip link, which reaches the page", async () => {
    await page.keyboard.press("Tab");
    await expect(page.getByRole("link", { name: "Skip to the page", exact: true })).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page.getByRole("main")).toBeFocused();
  });

  await test.step("the New workspace popup opens by keyboard, takes focus, and gives it back on Escape", async () => {
    const opener = page.getByRole("button", { name: "New workspace", exact: true });
    await tabTo(page, opener);
    await page.keyboard.press("Enter");
    const dialog = page.getByRole("dialog", { name: "New workspace", exact: true });
    await expect(dialog).toBeVisible();
    await expect(dialog.getByLabel("Name", { exact: true })).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(dialog).toBeHidden();
    await expect(opener).toBeFocused();
  });

  await test.step("open a Workspace", async () => {
    const card = page.getByRole("article", { name: "Smoke Shop", exact: true });
    await tabTo(page, card.getByRole("link", { name: "Smoke Shop", exact: true }));
    await page.keyboard.press("Enter");
    await expect(page.getByRole("heading", { level: 2, name: "Smoke Shop", exact: true })).toBeVisible();
  });

  await test.step("browse folders in the tree with the arrow keys", async () => {
    const tree = page.getByRole("tree", { name: "Workspace folders", exact: true });
    const systems = tree.getByRole("treeitem", { name: "Systems", exact: true });
    const shop = tree.getByRole("treeitem", { name: "Shop", exact: true });
    const sourceSchema = tree.getByRole("treeitem", { name: "Source schema", exact: true });
    // Wait for the Source Systems to load so Systems can be expanded.
    await expect(systems).toHaveAttribute("aria-expanded", "false");
    await tabTo(page, tree.getByRole("treeitem", { name: "Smoke Shop", exact: true }));
    await page.keyboard.press("ArrowDown");
    await expect(systems).toBeFocused();
    await page.keyboard.press("ArrowRight");
    await expect(systems).toHaveAttribute("aria-expanded", "true");
    await page.keyboard.press("ArrowDown");
    await expect(shop).toBeFocused();
    await page.keyboard.press("ArrowRight");
    await expect(shop).toHaveAttribute("aria-expanded", "true");
    await page.keyboard.press("ArrowDown");
    await expect(sourceSchema).toBeFocused();
    await page.keyboard.press("Enter");
    await expect(page).toHaveURL(/folder=systems%2F[^&]+%2Fsource-schema$/);
    // Focus stays in the tree and still shows where it is.
    await expect(sourceSchema).toBeFocused();
    expect((await focused(page))?.ring).toBe(true);
  });

  await test.step("the Assistant opens, takes focus, and gives it back on Escape", async () => {
    const opener = page.getByRole("button", { name: "Assistant", exact: true });
    await tabTo(page, opener);
    await page.keyboard.press("Enter");
    const assistant = page.getByRole("region", { name: "Assistant", exact: true });
    await expect(assistant).toBeVisible();
    await expect(page.locator("#assistant-panel")).toBeFocused();
    // The Conversation list beside the chat collapses and comes back from its toggle.
    const conversations = assistant.getByRole("navigation", { name: "Conversations", exact: true });
    await tabTo(page, assistant.getByRole("button", { name: "Hide conversations", exact: true }));
    await page.keyboard.press("Enter");
    await expect(conversations).toBeHidden();
    await page.keyboard.press("Enter");
    await expect(conversations).toBeVisible();
    // Shift+Enter adds a line; Enter alone would send.
    const composer = assistant.getByRole("combobox", { name: "Ask the assistant", exact: true });
    await tabTo(page, composer);
    await page.keyboard.type("First line");
    await page.keyboard.press("Shift+Enter");
    await page.keyboard.type("second line");
    await expect(composer).toHaveValue("First line\nsecond line");
    await page.keyboard.press("Escape");
    await expect(page.locator("#assistant-panel")).toBeHidden();
    await expect(opener).toBeFocused();
  });

  await test.step("manage users: create one, find it, reach its actions", async () => {
    await page.goto("/admin/users");
    const main = page.getByRole("main");
    await expect(main.getByRole("heading", { name: "Users", exact: true })).toBeVisible();
    const opener = main.getByRole("button", { name: "Create user", exact: true });
    await tabTo(page, opener);
    await page.keyboard.press("Enter");
    const dialog = page.getByRole("dialog", { name: "Create user", exact: true });
    await expect(dialog).toBeVisible();

    // The popup takes focus into its first field.
    await expect(dialog.getByLabel("Email", { exact: true })).toBeFocused();
    await page.keyboard.type(EMAIL);
    await page.keyboard.press("Tab");
    await expect(dialog.getByRole("textbox", { name: "Display name", exact: true })).toBeFocused();
    await page.keyboard.type("Kay Board");
    await page.keyboard.press("Tab");
    const role = dialog.getByRole("combobox", { name: "System role", exact: true });
    await expect(role).toBeFocused();
    await expect(role).toHaveText("User");
    await page.keyboard.press("Tab");
    await expect(dialog.getByRole("textbox", { name: "Temporary password", exact: true })).toBeFocused();
    await page.keyboard.type("keyboard-Passw0rd-2026");
    await page.keyboard.press("Enter");
    await expect(dialog).toBeHidden();
    await expect(page.getByText(`${EMAIL} created.`, { exact: true })).toBeVisible();
    // Closing the popup gives focus back to the button that opened it.
    await expect(opener).toBeFocused();

    await tabTo(page, main.getByRole("searchbox", { name: "Search name or email", exact: true }));
    await page.keyboard.type(EMAIL);
    const row = main.getByRole("row", { name: EMAIL, exact: true });
    await expect(row).toBeVisible();
    await expect(main.getByRole("row", { name: ADMIN.email, exact: true })).toBeHidden();

    const actions = row.getByRole("button", { name: "Actions for Kay Board", exact: true });
    await tabTo(page, actions);
    await page.keyboard.press("Enter");
    const menu = page.getByRole("menu");
    await expect(menu.getByRole("menuitem", { name: "Edit", exact: true })).toBeFocused();
    await page.keyboard.press("ArrowDown");
    await expect(menu.getByRole("menuitem", { name: "Make admin", exact: true })).toBeFocused();
    await page.keyboard.press("End");
    await expect(menu.getByRole("menuitem", { name: "Deactivate", exact: true })).toBeFocused();
    await page.keyboard.press("Escape");
    await expect(actions).toBeFocused();
  });
});
