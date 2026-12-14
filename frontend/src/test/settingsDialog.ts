import { fireEvent, screen, within } from "@testing-library/react";

/** Opens the Workspace Settings page and selects the requested tab, when given. */
export async function openSettings(
  tab?: "General" | "Members" | "AI models" | "AI privacy" | "RAG settings",
) {
  const management = await screen.findByRole("navigation", { name: "Workspace management" });
  fireEvent.click(
    within(management).getByRole("link", { name: "Settings" }),
  );
  const settings = await screen.findByRole("region", { name: "Settings" });
  if (tab) {
    const trigger = within(settings).getByRole("tab", { name: tab });
    // Radix tabs activate on mouse down, not click.
    fireEvent.mouseDown(trigger, { button: 0, ctrlKey: false });
  }
  return settings;
}
