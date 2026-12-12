"use client";

import { TriangleAlert } from "lucide-react";

import { useDwDeleteImpact, type DownstreamItem } from "../api/dwModel";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "../components/ui/dialog";
import { cn } from "../lib/utils";
import { ErrorText, monoClasses } from "./parts";

const LAYERS: { layer: DownstreamItem["layer"]; name: string }[] = [
  { layer: "staging", name: "Staging" },
  { layer: "core", name: "Core" },
  { layer: "mart", name: "Mart" },
  { layer: "kpi", name: "KPIs" },
];

const ACTIONS: Record<
  DownstreamItem["action"],
  {
    label: string;
    variant: "success" | "warning" | "danger" | "neutral" | "info";
  }
> = {
  unmap: { label: "Unmap", variant: "warning" },
  not_linked: { label: "Not linked", variant: "danger" },
  delete: { label: "Delete", variant: "danger" },
  add: { label: "Add", variant: "success" },
  rename: { label: "Rename", variant: "info" },
  rewrite: { label: "Rewrite", variant: "info" },
  retype: { label: "Retype", variant: "info" },
  make_nullable: { label: "Make nullable", variant: "info" },
  make_not_null: { label: "Make NOT NULL", variant: "info" },
  needs_review: { label: "Needs review", variant: "warning" },
  repoint: { label: "Re-point", variant: "info" },
};

/**
 * What a delete does at once downstream, by Layer (spec §6.10): each item with its
 * action, its object (table and column names in mono, KPIs by name) and the reason. Shown in
 * the delete confirm while it is open; nothing waits for review afterwards.
 */
export function DeleteImpact({
  workspaceId,
  tableId,
  columnId,
  open,
}: {
  workspaceId: string;
  tableId: string;
  columnId: string | null;
  open: boolean;
}) {
  const impact = useDwDeleteImpact(workspaceId, tableId, columnId, open);
  if (impact.isError) {
    return <ErrorText>{impact.error.message}</ErrorText>;
  }
  if (!impact.data) {
    return (
      <p className="m-0 text-sm text-muted-foreground">
        Checking what reads it…
      </p>
    );
  }
  const items = impact.data;
  return (
    <div className="flex flex-col gap-4">
      {items.length === 0 ? (
        <p className="m-0 text-sm text-muted-foreground">
          Nothing downstream reads it.
        </p>
      ) : (
        <>
          <p className="m-0 text-sm text-muted-foreground">
            Deleting it also changes what reads it, at once:
          </p>
          <ImpactList items={items} label="What the delete changes" />
        </>
      )}
      <p className="m-0 text-xs text-muted-foreground">
        Direct copies are kept, only their mapping is removed. Nothing is
        waiting for review afterwards.
      </p>
    </div>
  );
}

/**
 * Downstream items by Layer (Staging, Core, Mart, KPIs): each with its action badge, its
 * object (table and column names in mono, KPIs by name) and the reason. Shared by the delete
 * confirm and Staging > Mappings > Source changes.
 */
export function ImpactList({
  items,
  label,
  className,
}: {
  items: DownstreamItem[];
  label: string;
  className?: string;
}) {
  return (
    <div
      aria-label={label}
      className={cn(
        "flex min-h-0 shrink flex-col gap-3 overflow-y-auto rounded-lg border border-border bg-surface px-4 py-3",
        className,
      )}
    >
      {LAYERS.map(({ layer, name }) => {
        const inLayer = items.filter((i) => i.layer === layer);
        if (inLayer.length === 0) {
          return null;
        }
        return (
          <div key={layer} className="flex gap-3">
            <span className="w-14 shrink-0 pt-0.5 text-xs font-medium text-muted-foreground">
              {name}
            </span>
            <ul className="m-0 flex min-w-0 flex-col gap-1.5 p-0 text-sm">
              {inLayer.map((item) => {
                const action = ACTIONS[item.action];
                return (
                  <li
                    key={`${item.action}:${item.object_id}`}
                    className="flex flex-wrap items-center gap-2"
                  >
                    <Badge variant={action.variant}>
                      {item.action === "needs_review" && <TriangleAlert aria-hidden />}
                      {action.label}
                    </Badge>
                    <span
                      className={cn(
                        item.object_type !== "kpi" && monoClasses,
                        "break-all",
                      )}
                    >
                      {item.label}
                    </span>
                    <span className="text-muted-foreground">{item.reason}</span>
                  </li>
                );
              })}
            </ul>
          </div>
        );
      })}
    </div>
  );
}

/**
 * The confirm before an edit that reaches downstream (spec §6.10): what saving does at
 * once, in the same list as the delete confirm. Cancel keeps the form as it was; Save change
 * saves the edit and everything listed with it. Accepting a suggestion asks the same, with its
 * own title, line and button.
 */
export function EditImpactConfirm({
  items,
  pending,
  error,
  onCancel,
  onConfirm,
  title = "Save this change?",
  intro = "Saving this change also does this at once:",
  confirmLabel = "Save change",
}: {
  /** The preview's items; the confirm is open while there are some. */
  items: DownstreamItem[] | null;
  pending: boolean;
  error: string | null;
  onCancel: () => void;
  onConfirm: () => void;
  title?: string;
  intro?: string;
  confirmLabel?: string;
}) {
  return (
    <Dialog open={items !== null} onOpenChange={(open) => !open && onCancel()}>
      <DialogContent className="w-full max-w-xl">
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription className="sr-only">
            What saving the edit changes downstream
          </DialogDescription>
        </DialogHeader>
        <p className="m-0 text-sm text-muted-foreground">{intro}</p>
        <ImpactList items={items ?? []} label="What the edit changes" />
        {error && <ErrorText>{error}</ErrorText>}
        <DialogFooter>
          <DialogClose asChild>
            <Button type="button">Cancel</Button>
          </DialogClose>
          <Button type="button" variant="primary" disabled={pending} onClick={onConfirm}>
            {confirmLabel}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
