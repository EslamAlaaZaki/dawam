"use client";

import { TriangleAlert, X } from "lucide-react";
import { useState } from "react";

import {
  useDismissSkippedActions,
  useSkippedActions,
  type ModelLayer,
  type SkipSource,
} from "../api/dwGeneration";
import { Button } from "../components/ui/button";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "../components/ui/tooltip";
import { cn } from "../lib/utils";
import { ErrorText, monoClasses } from "./parts";

/** The ⚠ after an object's name: what accepting overwrites, on hover. */
export function Overwrites({ text }: { text: string }) {
  // A removal's text already says what accepting discards.
  const said = text.includes("removing it")
    ? `${text}.`
    : `${text}. Accepting overwrites it.`;
  return <SuggestionWarning reasons={[said]} />;
}

export function SuggestionWarning({ reasons }: { reasons: string[] }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <button
          type="button"
          aria-label={reasons.join(" ")}
          className="inline-flex cursor-help text-warning-strong [&_svg]:size-3.5"
        >
          <TriangleAlert aria-hidden />
        </button>
      </TooltipTrigger>
      <TooltipContent className="max-h-80 max-w-sm overflow-y-auto border border-border bg-surface-raised p-3 leading-normal text-foreground shadow-overlay">
        <div className="space-y-1">
          {reasons.map((reason) => (
            <p key={reason}>{reason}</p>
          ))}
        </div>
      </TooltipContent>
    </Tooltip>
  );
}

/** One row of a Skipped list: what was skipped, its object and why. */
export type SkippedItem = { action: string; target: string; reason: string };

/**
 * Skipped (N): what a run wanted but failed DAWAM's checks, collapsed at the top of a
 * Suggested tab (DW, Mappings, Link suggestions). Nothing to accept; the X hides it for every
 * member until a later run skips something. Hidden while empty.
 */
export function SkippedSection({
  items,
  intro = "The AI wanted these, but they failed DAWAM's checks. Nothing to accept.",
  showAction = true,
  canDismiss,
  dismissing,
  dismissError,
  onDismiss,
}: {
  items: readonly SkippedItem[];
  intro?: string;
  /** Show each row's action (off where every row is the same action). */
  showAction?: boolean;
  canDismiss: boolean;
  dismissing: boolean;
  dismissError: Error | null;
  onDismiss: () => void;
}) {
  const [open, setOpen] = useState(false);
  if (items.length === 0) {
    return null;
  }
  return (
    <section
      aria-label="Skipped"
      className="rounded-pill border border-warning bg-warning-subtle text-sm"
    >
      <div className="flex items-center gap-2.5 px-3.5 py-3">
        <button
          type="button"
          aria-expanded={open}
          onClick={() => setOpen((o) => !o)}
          className="flex min-w-0 flex-1 cursor-pointer items-center gap-2.5 text-start"
        >
          <TriangleAlert
            aria-hidden
            className="size-4 shrink-0 text-warning-strong"
          />
          <span className="font-semibold">Skipped ({items.length})</span>
          <span className="text-muted-foreground">{intro}</span>
          <span className="ms-auto text-xs text-muted-foreground">
            {open ? "Hide" : "Show"}
          </span>
        </button>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          aria-label="Dismiss skipped"
          title="Hide this list for everyone"
          disabled={!canDismiss || dismissing}
          onClick={onDismiss}
        >
          <X aria-hidden />
        </Button>
      </div>
      {open && (
        <ul className="m-0 flex list-none flex-col border-t border-warning p-0">
          {items.map((item, i) => (
            <li
              key={i}
              className={cn(
                "grid grid-cols-12 items-start gap-3 px-3.5 py-3 text-sm",
                i > 0 && "border-t border-warning",
              )}
            >
              {showAction && (
                <span
                  className={cn(
                    monoClasses,
                    "col-span-2 justify-self-start rounded-md bg-muted px-1.5 py-0.5",
                  )}
                >
                  {item.action}
                </span>
              )}
              <span
                className={cn(
                  monoClasses,
                  showAction ? "col-span-3" : "col-span-4",
                  "break-all",
                )}
              >
                {item.target}
              </span>
              <span
                className={cn(
                  showAction ? "col-span-7" : "col-span-8",
                  "text-muted-foreground",
                )}
              >
                {item.reason}
              </span>
            </li>
          ))}
        </ul>
      )}
      {dismissError && <ErrorText>{dismissError.message}</ErrorText>}
    </section>
  );
}

/** The DW or Mappings tab's Skipped section: the Layer's latest run of `source`. */
export function LayerSkippedSection({
  workspaceId,
  layer,
  source,
  run,
  enabled = true,
  canDismiss,
}: {
  workspaceId: string;
  layer: ModelLayer;
  /** Whose run's skips: the DW generation's or the mapping job's. */
  source: SkipSource;
  run: string | null;
  enabled?: boolean;
  canDismiss: boolean;
}) {
  const skipped = useSkippedActions(workspaceId, layer, run, enabled, source);
  const dismiss = useDismissSkippedActions(workspaceId, layer, source);
  return (
    <SkippedSection
      items={skipped.data ?? []}
      canDismiss={canDismiss}
      dismissing={dismiss.isPending}
      dismissError={dismiss.error}
      onDismiss={() => dismiss.mutate()}
    />
  );
}
