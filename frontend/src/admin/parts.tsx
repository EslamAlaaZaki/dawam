import type { ComponentProps, FormEventHandler, ReactNode } from "react";

export { EmptyState } from "../components/EmptyState";
import { useReturnFocus } from "../components/entity/useReturnFocus";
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
import { fieldClasses } from "../components/ui/input";
import { cn } from "../lib/utils";

/** The page title with its one-line description and the page's main actions. */
export function PageHead({
  title,
  description,
  actions,
}: {
  title: string;
  description: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-end gap-x-6 gap-y-3">
      <div>
        <h2 className="text-2xl font-semibold tracking-tight text-balance">
          {title}
        </h2>
        <p className="mt-0.5 text-muted-foreground">{description}</p>
      </div>
      {actions && <div className="ms-auto flex flex-wrap gap-2">{actions}</div>}
    </div>
  );
}

/** A native select in the text-field look (the pages' forms and tests drive it as a plain select). */
export function NativeSelect({
  className,
  ...props
}: ComponentProps<"select">) {
  return (
    <select className={cn(fieldClasses, "h-[34px]", className)} {...props} />
  );
}

/** The label above a form control. */
export const labelClasses = "flex flex-col gap-1.5 text-sm font-medium";

/** Compact edit dialog with the admin settings card's footer treatment. */
export function AdminFormDialog({
  title,
  description,
  saveLabel = "Save",
  pending,
  error,
  onClose,
  onSubmit,
  children,
}: {
  title: string;
  description: ReactNode;
  saveLabel?: string;
  pending: boolean;
  error: Error | null;
  onClose: () => void;
  onSubmit: FormEventHandler<HTMLFormElement>;
  children: ReactNode;
}) {
  const returnFocus = useReturnFocus(true);

  return (
    <Dialog open onOpenChange={(open) => { if (!open && !pending) onClose(); }}>
      <DialogContent className="w-full max-w-sm gap-0 p-0" onCloseAutoFocus={returnFocus}>
        <DialogHeader className="px-5 pt-5">
          <DialogTitle className="text-base">{title}</DialogTitle>
          <DialogDescription className="text-sm">{description}</DialogDescription>
        </DialogHeader>
        <form onSubmit={onSubmit}>
          <fieldset disabled={pending} className="flex min-w-0 flex-col gap-3.5 px-5 py-4">
            {children}
            {error && <ErrorText>{error.message}</ErrorText>}
          </fieldset>
          <DialogFooter className="border-t border-border bg-surface px-5 py-3">
            <DialogClose asChild>
              <Button type="button" disabled={pending}>Cancel</Button>
            </DialogClose>
            <Button type="submit" variant="primary" disabled={pending}>{saveLabel}</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

/** The card around a table (prototype "card-table"). */
export function TableCard({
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
        <div className="flex flex-wrap justify-between gap-2 border-t border-border px-3 py-2 text-xs text-muted-foreground">
          {footer}
        </div>
      )}
    </div>
  );
}

/** A card of fields: the panel's form, one control per row. */
export const formCardClasses =
  "flex max-w-xl flex-col gap-3.5 rounded-pill border border-border bg-surface-raised p-5";

/** Headings inside a panel; the reset leaves them unstyled. */
export const h3Classes = "text-md font-semibold tracking-tight";

/** A non-blocking caution about a model (e.g. a context window too small for a role). */
export function WarningNote({ children }: { children: ReactNode }) {
  return (
    <p role="note" className="text-sm text-warning-strong">
      {children}
    </p>
  );
}

export function ErrorText({ children }: { children: ReactNode }) {
  return (
    <p className="text-sm text-danger-strong" role="alert">
      {children}
    </p>
  );
}
