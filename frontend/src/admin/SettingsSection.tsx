import { useId, type FormEventHandler, type ReactNode } from "react";

import { Badge } from "../components/ui/badge";

export function SettingsPageHeading({
  title,
  description,
  enabled,
}: {
  title: string;
  description: string;
  enabled?: boolean;
}) {
  return (
    <div>
      <div className="flex items-center gap-2.5">
        <h1 className="text-2xl leading-7 font-semibold">{title}</h1>
        {enabled && (
          <Badge variant="success" dot>
            On
          </Badge>
        )}
      </div>
      <p className="mt-0.5 text-muted-foreground">{description}</p>
    </div>
  );
}

/** A settings row with an optional title and description beside its controls. */
export function SettingsSection({
  title,
  description,
  onSubmit,
  formLabel,
  children,
}: {
  title?: string;
  description?: string;
  onSubmit?: FormEventHandler<HTMLFormElement>;
  formLabel?: string;
  children: ReactNode;
}) {
  const headingId = useId();
  const Section = onSubmit ? "form" : "section";

  return (
    <Section
      aria-label={formLabel}
      aria-labelledby={!formLabel && title ? headingId : undefined}
      onSubmit={onSubmit}
      className="flex flex-wrap gap-x-8 gap-y-4 border-t border-border pt-6"
    >
      {title && (
        <div className="max-w-70 flex-[1_1_220px]">
          <h2 id={headingId} className="text-md font-semibold">
            {title}
          </h2>
          {description && (
            <p className="mt-1 text-muted-foreground">{description}</p>
          )}
        </div>
      )}
      <div className="min-w-0 flex-[999_1_420px]">{children}</div>
    </Section>
  );
}

export function SettingsCard({
  children,
  footer,
}: {
  children: ReactNode;
  footer?: ReactNode;
}) {
  return (
    <div className="overflow-hidden rounded-pill border border-border bg-surface-raised">
      {children}
      {footer && (
        <div className="flex items-center gap-2 border-t border-border bg-surface px-5 py-3">
          {footer}
        </div>
      )}
    </div>
  );
}
