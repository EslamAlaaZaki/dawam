import { CircleAlert } from "lucide-react";
import type { FormEvent, ReactNode } from "react";

import { ErrorText } from "../../admin/parts";
import { Button } from "../ui/button";
import { useReturnFocus } from "./useReturnFocus";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "../ui/dialog";

/**
 * The popup form for creating or editing an entity: the fields are the children, the
 * values arrive as FormData. It unmounts on close, so the next open starts fresh, and
 * Radix returns focus to the control that opened it.
 */
export function EntityFormDialog({
  open,
  onOpenChange,
  title,
  description,
  submitLabel,
  onSubmit,
  pending,
  error,
  wide = false,
  sectioned = false,
  meta,
  children,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description: ReactNode;
  submitLabel: string;
  onSubmit: (form: FormData) => void;
  pending?: boolean;
  error?: Error | null;
  /** A wider popup, for forms with sections. */
  wide?: boolean;
  /**
   * A sectioned layout: header and footer stay in view while the sections scroll, and
   * the error sits above the footer. Its children bring their own padding.
   */
  sectioned?: boolean;
  /** A line under the description in the sectioned header. */
  meta?: ReactNode;
  children: ReactNode;
}) {
  const returnFocus = useReturnFocus(open);

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    onSubmit(new FormData(event.currentTarget));
  }

  if (sectioned) {
    return (
      <Dialog open={open} onOpenChange={onOpenChange}>
        <DialogContent
          onCloseAutoFocus={returnFocus}
          className="w-[min(880px,calc(100%-2rem))] gap-0 overflow-hidden p-0"
        >
          <DialogHeader className="gap-1 px-6 py-5">
            <DialogTitle className="text-xl">{title}</DialogTitle>
            <DialogDescription className="text-base">{description}</DialogDescription>
            {meta && <div className="mt-2">{meta}</div>}
          </DialogHeader>
          <form className="flex min-h-0 flex-1 flex-col" onSubmit={submit}>
            <div className="min-h-0 flex-1 overflow-y-auto">{children}</div>
            {error && (
              <div
                role="alert"
                className="mx-6 mt-4 mb-4 flex items-start gap-2 rounded-md bg-danger-subtle px-3 py-2.5 text-sm text-danger-strong"
              >
                <CircleAlert className="mt-px size-4 shrink-0" aria-hidden />
                <span>{error.message}</span>
              </div>
            )}
            <DialogFooter className="items-center border-t border-border bg-surface px-6 py-4">
              <DialogClose asChild>
                <Button type="button" variant="ghost">
                  Cancel
                </Button>
              </DialogClose>
              <Button type="submit" variant="primary" disabled={pending}>
                {submitLabel}
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    );
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        onCloseAutoFocus={returnFocus}
        className={wide ? "w-[min(640px,calc(100%-2rem))]" : undefined}
      >
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>
        <form className="flex flex-col gap-3.5" onSubmit={submit}>
          {children}
          {error && <ErrorText>{error.message}</ErrorText>}
          <DialogFooter>
            <DialogClose asChild>
              <Button type="button" variant="ghost">
                Cancel
              </Button>
            </DialogClose>
            <Button type="submit" variant="primary" disabled={pending}>
              {submitLabel}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}
