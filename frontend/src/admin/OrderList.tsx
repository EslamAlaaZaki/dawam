import { ArrowDown, ArrowUp, X } from "lucide-react";
import type { ReactNode } from "react";

import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { FieldSelect } from "../components/ui/field-select";
import { cn } from "../lib/utils";

type Entry = {
  id: string;
  label: string;
  internal?: boolean;
  title?: string;
  skipped?: boolean;
};

/** A settings row with a draft order and a picker that appends to it. */
export function OrderList({
  title,
  regionLabel,
  description,
  entries,
  candidates,
  setOrder,
  emptyText,
  placeholder,
  pickerLabel,
  noOptions,
  first,
  notes,
  mono,
  disabled,
  className,
}: {
  title: string;
  regionLabel?: string;
  description: string;
  entries: Entry[];
  candidates: Entry[];
  setOrder: (order: string[]) => void;
  emptyText: string;
  placeholder: string;
  pickerLabel?: string;
  noOptions?: string;
  first?: string;
  notes?: ReactNode;
  mono?: boolean;
  disabled?: boolean;
  className?: string;
}) {
  const order = entries.map((entry) => entry.id);
  const backups = first ? entries.length : entries.length - 1;

  function move(index: number, delta: -1 | 1) {
    const next = [...order];
    const id = next[index];
    if (id === undefined) return;
    next.splice(index, 1);
    next.splice(index + delta, 0, id);
    setOrder(next);
  }

  return (
    <section aria-label={regionLabel ?? title} className={cn("flex items-start gap-6 px-5 py-4", first && "flex-wrap")}>
      <div className={cn("min-w-0 flex-1", first && "basis-40")}>
        <h3 className="font-medium">{title}</h3>
        <p className="mt-0.5 text-sm text-muted-foreground">{description}</p>
      </div>
      <div className={cn("flex w-85 min-w-0 max-w-full shrink-0 flex-col gap-2", className)}>
        {(first || entries.length > 0) && (
          <ol className="divide-y divide-border overflow-hidden rounded-md border border-border">
            {first && (
              <li className="flex min-h-10 items-center gap-2 bg-surface px-2.5 py-1.5 text-sm text-muted-foreground">
                <span className="w-15 shrink-0 text-xs whitespace-nowrap text-subtle-foreground">First</span>
                <span>{first}</span>
              </li>
            )}
            {entries.map(({ id, label, title, internal, skipped }, index) => {
              const position = first ? index + 1 : index;
              return (
                <li key={id} className="flex min-h-10 items-center gap-2 py-1.5 ps-2.5 pe-1.5">
                  <span className="w-15 shrink-0 text-xs whitespace-nowrap text-subtle-foreground">
                    {position === 0 ? "First" : backups > 1 ? `Backup ${position}` : "Backup"}
                  </span>
                  <span
                    className={cn("min-w-0 flex-1 wrap-anywhere", mono && "font-mono text-sm", skipped && "text-subtle-foreground line-through")}
                    title={title ?? label}
                  >
                    {label}
                  </span>
                  {internal !== undefined && (
                    <Badge variant="outline" className="shrink-0 bg-surface ring-border">
                      {internal ? "Internal" : "External"}
                    </Badge>
                  )}
                  <div className="flex shrink-0">
                    <Button type="button" variant="ghost" size="icon" className="h-7 w-6"
                      disabled={disabled || index === 0} aria-label={`Move ${label} up`}
                      onClick={() => move(index, -1)}><ArrowUp /></Button>
                    <Button type="button" variant="ghost" size="icon" className="h-7 w-6"
                      disabled={disabled || index === entries.length - 1} aria-label={`Move ${label} down`}
                      onClick={() => move(index, 1)}><ArrowDown /></Button>
                    <Button type="button" variant="ghost" size="icon" className="h-7 w-6"
                      disabled={disabled} aria-label={`Take ${label} out`}
                      onClick={() => setOrder(order.filter((entry) => entry !== id))}><X /></Button>
                  </div>
                </li>
              );
            })}
          </ol>
        )}
        {entries.length === 0 && (
          <p className="rounded-md border border-dashed border-border-strong p-2.5 text-sm text-muted-foreground">
            {emptyText}
          </p>
        )}
        {notes}
        {candidates.length > 0 ? (
          <FieldSelect
            aria-label={pickerLabel ?? placeholder}
            placeholder={placeholder}
            value=""
            className="h-8 w-full"
            disabled={disabled}
            onValueChange={(id) => { if (id) setOrder([...order, id]); }}
            options={candidates.map(({ id, label, internal }) => ({
              value: id,
              label: `${label} (${internal ? "internal" : "external"})`,
            }))}
          />
        ) : noOptions && <p className="text-sm text-muted-foreground">{noOptions}</p>}
      </div>
    </section>
  );
}
