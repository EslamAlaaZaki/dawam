import { fireEvent, screen, within } from "@testing-library/react";

/** Choose an option in the Select's portaled listbox. */
export function selectOption(combobox: HTMLElement, name: string | RegExp) {
  if (combobox.getAttribute("aria-expanded") !== "true") fireEvent.click(combobox);
  fireEvent.click(within(screen.getByRole("listbox")).getByRole("option", { name }));
}
