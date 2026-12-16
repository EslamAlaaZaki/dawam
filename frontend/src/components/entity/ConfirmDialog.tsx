import type { ReactNode } from "react";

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

/** Asks before a destructive action; Cancel, Escape and the close button all back out. */
export function ConfirmDialog({
  open,
  onOpenChange,
  title,
  description,
  cancelLabel = "Cancel",
  confirmLabel,
  onConfirm,
  pending,
  error,
  confirmDisabled,
  destructive = false,
  children,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description: ReactNode;
  cancelLabel?: string;
  confirmLabel: string;
  onConfirm: () => void;
  pending?: boolean;
  error?: Error | null;
  /** Keeps Confirm off until e.g. a typed name matches. */
  confirmDisabled?: boolean;
  destructive?: boolean;
  /** Extra content between the description and the buttons, e.g. a typed-name field. */
  children?: ReactNode;
}) {
  const returnFocus = useReturnFocus(open);

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className={destructive ? "w-[min(30rem,calc(100%-2rem))] rounded-pill p-5" : undefined}
        onCloseAutoFocus={returnFocus}
      >
        <DialogHeader className={destructive ? "gap-0.5" : undefined}>
          <DialogTitle className={destructive ? "text-base" : undefined}>{title}</DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>
        {children}
        {error && <ErrorText>{error.message}</ErrorText>}
        <DialogFooter>
          <DialogClose asChild>
            <Button type="button" variant={destructive ? "secondary" : "ghost"}>
              {cancelLabel}
            </Button>
          </DialogClose>
          <Button
            type="button"
            variant={destructive ? "destructive" : "primary"}
            className={destructive ? "border-danger bg-danger text-background" : undefined}
            disabled={pending || confirmDisabled}
            onClick={onConfirm}
          >
            {confirmLabel}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
