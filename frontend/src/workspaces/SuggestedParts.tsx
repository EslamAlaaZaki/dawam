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
import { Tooltip, TooltipContent, TooltipTrigger } from "../components/ui/tooltip";
import { cn } from "../lib/utils";
import { ErrorText, monoClasses } from "./parts";

/** The ⚠ after an object's name: what accepting overwrites, on hover. */
export function Overwrites({ text }: { text: string }) {
  // A removal's text already says what accepting discards.
  const said = text.includes("removing it") ? `${text}.` : `${text}. Accepting overwrites it.`;
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <button
          type="button"
          aria-label={said}
          className="inline-flex cursor-help text-warning-strong [&_svg]:size-3.5"
        >
          <TriangleAlert aria-hidden />
        </button>
      </TooltipTrigger>
      <TooltipContent className="border border-border bg-surface-raised p-3 leading-normal text-foreground shadow-overlay">
        {said}
      </TooltipContent>
    </Tooltip>
  );
}

/**
 * Skipped (N): what the Layer's latest run wanted but failed DAWAM's checks, collapsed at the
 * top of a Suggested tab. Nothing to accept; the X hides it for every member until a later run skips
 * something.
 */
export function SkippedSection({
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
  const [open, setOpen] = useState(false);
  const items = skipped.data ?? [];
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
          <TriangleAlert aria-hidden className="size-4 shrink-0 text-warning-strong" />
          <span className="font-semibold">Skipped ({items.length})</span>
          <span className="text-muted-foreground">
            The AI wanted these, but they failed DAWAM&apos;s checks. Nothing to accept.
          </span>
          <span className="ms-auto text-xs text-muted-foreground">{open ? "Hide" : "Show"}</span>
        </button>
        <Button
          type="button"
          variant="ghost"
          size="icon"
          aria-label="Dismiss skipped"
          title="Hide this list for everyone"
          disabled={!canDismiss || dismiss.isPending}
          onClick={() => dismiss.mutate()}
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
              <span
                className={cn(
                  monoClasses,
                  "col-span-2 justify-self-start rounded-md bg-muted px-1.5",
                )}
              >
                {item.action}
              </span>
              <span className={cn(monoClasses, "col-span-3 break-all")}>{item.target}</span>
              <span className="col-span-7 text-muted-foreground">{item.reason}</span>
            </li>
          ))}
        </ul>
      )}
      {dismiss.isError && <ErrorText>{dismiss.error.message}</ErrorText>}
    </section>
  );
}
