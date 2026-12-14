import type { ReactNode } from "react";

/** Heading above a card's fields or divided rows. */
export function SettingsCardHeading({
  id,
  title,
  description,
}: {
  id?: string;
  title: string;
  description?: string;
}) {
  return (
    <div className="border-b border-border px-5 py-4">
      <h3 id={id} className="text-sm font-semibold">{title}</h3>
      {description && <p className="mt-0.5 text-muted-foreground">{description}</p>}
    </div>
  );
}

/** One save for a form whose settings span several cards. */
export function SettingsSaveBar({ children, summary }: { children: ReactNode; summary: string }) {
  return (
    <div className="flex items-center justify-between gap-3 rounded-pill border border-border bg-surface px-5 py-3">
      <p className="text-xs text-muted-foreground">{summary}</p>
      {children}
    </div>
  );
}
