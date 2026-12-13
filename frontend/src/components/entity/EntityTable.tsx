import { MoreHorizontal, type LucideIcon } from "lucide-react";
import { Fragment, useRef, type ReactNode } from "react";

import { EmptyState, ErrorText, TableCard } from "../../admin/parts";
import { cn } from "../../lib/utils";
import { Loading } from "../../shell/Loading";
import { Button } from "../ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "../ui/dropdown-menu";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "../ui/table";

export interface EntityColumn<T> {
  header: string;
  cell: (row: T) => ReactNode;
  className?: string;
}

/**
 * The one table every entity list uses: columns, an Actions column per row, an empty
 * state that offers the create action, and Load more where the API pages.
 */
export function EntityTable<T>({
  rows,
  rowKey,
  rowLabel,
  columns,
  actions,
  isPending,
  error,
  loadErrorPrefix,
  emptyMessage,
  emptyAction,
  count,
  hasMore,
  isLoadingMore,
  onLoadMore,
}: {
  rows: T[] | undefined;
  rowKey: (row: T) => string;
  /** The row's accessible name. */
  rowLabel: (row: T) => string;
  columns: EntityColumn<T>[];
  actions?: (row: T) => ReactNode;
  isPending?: boolean;
  error?: Error | null;
  loadErrorPrefix?: string;
  emptyMessage: ReactNode;
  emptyAction?: ReactNode;
  /** What the footer counts, e.g. "users". */
  count?: string;
  hasMore?: boolean;
  isLoadingMore?: boolean;
  onLoadMore?: () => void;
}) {
  if (isPending) return <Loading />;
  if (error) {
    return (
      <ErrorText>
        {loadErrorPrefix ?? "Could not load the list:"} {error.message}
      </ErrorText>
    );
  }
  if (!rows || rows.length === 0) {
    return (
      <div className="flex flex-col items-start gap-3">
        <EmptyState>{emptyMessage}</EmptyState>
        {emptyAction}
      </div>
    );
  }
  return (
    <div className="flex flex-col gap-3">
      <TableCard>
        <Table>
          <TableHeader>
            <TableRow>
              {columns.map((column) => (
                <TableHead
                  key={column.header}
                  scope="col"
                  className={cn(column.className, "h-9 whitespace-nowrap text-xs font-medium text-muted-foreground")}
                >
                  {column.header}
                </TableHead>
              ))}
              {actions && (
                <TableHead scope="col" className="h-9">
                  <span className="sr-only">Actions</span>
                </TableHead>
              )}
            </TableRow>
          </TableHeader>
          <TableBody>
            {rows.map((row) => (
              <TableRow key={rowKey(row)} aria-label={rowLabel(row)}>
                {columns.map((column) => (
                  <TableCell key={column.header} className={cn("h-12", column.className)}>
                    {column.cell(row)}
                  </TableCell>
                ))}
                {actions && (
                  <TableCell className="h-12 whitespace-normal">{actions(row)}</TableCell>
                )}
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </TableCard>
      {(count || hasMore) && (
        <div className="flex items-center justify-between gap-3">
          {count && (
            <p className="text-sm text-subtle-foreground tabular-nums">
              {rows.length.toLocaleString()} {count}{hasMore && " so far"}
            </p>
          )}
          {hasMore && (
            <Button variant="secondary" className="ms-auto" onClick={onLoadMore} disabled={isLoadingMore}>
              Load more
            </Button>
          )}
        </div>
      )}
    </div>
  );
}

/** Give a dialog opened from the menu a persistent opener to return focus to. */
export function EntityRowMenu({
  name,
  items,
}: {
  name: string;
  items: (false | {
    label: string;
    icon: LucideIcon;
    onSelect: () => void;
    opensDialog?: boolean;
    disabled?: boolean;
    danger?: boolean;
  })[];
}) {
  const trigger = useRef<HTMLButtonElement>(null);
  const openingDialog = useRef(false);

  return (
    <DropdownMenu modal={false}>
      <DropdownMenuTrigger asChild>
        <Button type="button" ref={trigger} variant="ghost" size="icon" className="size-7 aria-expanded:bg-muted" aria-label={`Actions for ${name}`}>
          <MoreHorizontal aria-hidden />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="end"
        className="min-w-52 rounded-pill"
        sideOffset={0}
        onCloseAutoFocus={(event) => {
          if (openingDialog.current) {
            event.preventDefault();
            openingDialog.current = false;
          }
        }}
      >
        {items.filter((item) => item !== false).map(({ label, icon: Icon, onSelect, opensDialog, disabled, danger }, index) => (
          <Fragment key={label}>
            {danger && index > 0 && <DropdownMenuSeparator />}
            <DropdownMenuItem
              disabled={disabled}
              variant={danger ? "danger" : "default"}
              onSelect={() => {
                if (opensDialog) {
                  // The dialog remembers the opener before the menu closes.
                  openingDialog.current = true;
                  trigger.current?.focus();
                }
                onSelect();
              }}
            >
              <Icon aria-hidden />
              {label}
            </DropdownMenuItem>
          </Fragment>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
