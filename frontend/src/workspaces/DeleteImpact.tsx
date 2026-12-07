"use client";

import { useDwDeleteImpact, type DownstreamItem } from "../api/dwModel";
import { Badge } from "../components/ui/badge";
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
  { label: string; variant: "warning" | "danger" | "neutral" | "info" }
> = {
  unmap: { label: "Unmap", variant: "warning" },
  not_linked: { label: "Not linked", variant: "danger" },
  delete: { label: "Delete", variant: "danger" },
  rename: { label: "Rename", variant: "info" },
  rewrite: { label: "Rewrite", variant: "info" },
  retype: { label: "Retype", variant: "info" },
  make_nullable: { label: "Make nullable", variant: "info" },
  flag: { label: "Flag", variant: "warning" },
  repoint: { label: "Re-point", variant: "info" },
};

/**
 * What a delete does at once downstream, by Layer (spec §6.10, #727): each item with its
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
    return <p className="m-0 text-sm text-muted-foreground">Checking what reads it…</p>;
  }
  const items = impact.data;
  return (
    <div className="flex flex-col gap-4">
      {items.length === 0 ? (
        <p className="m-0 text-sm text-muted-foreground">Nothing downstream reads it.</p>
      ) : (
        <>
          <p className="m-0 text-sm text-muted-foreground">
            Deleting it also changes what reads it, at once:
          </p>
          <div
            aria-label="What the delete changes"
            className="flex flex-col gap-3 rounded-lg border border-border bg-surface px-4 py-3"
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
                          <Badge variant={action.variant}>{action.label}</Badge>
                          <span className={cn(item.object_type !== "kpi" && monoClasses, "break-all")}>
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
        </>
      )}
      <p className="m-0 text-xs text-muted-foreground">
        Direct copies are kept, only their mapping is removed. Nothing is waiting for review
        afterwards.
      </p>
    </div>
  );
}
