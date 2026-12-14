"use client";

import { Check, ChevronDown, Download, X } from "lucide-react";

import {
  isMarkdown,
  pdfName,
  suggestedFileDownloadUrl,
  useAcceptSuggestedFile,
  useRejectSuggestedFile,
  type SuggestedFile,
} from "../api/files";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "../components/ui/dropdown-menu";
import { toast } from "../components/ui/sonner";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "../components/ui/table";
import { EmptyState, ErrorText, Hint, TableCard } from "./parts";
import { Loading } from "../shell/Loading";
import { formatSize, originLabel, typeLabel } from "./fileLabels";
import { FileName, FileTypeTile } from "./FileName";

const ACTION: Record<
  string,
  { label: string; variant: "success" | "accent" | "warning" }
> = {
  added: { label: "Added", variant: "success" },
  updated: { label: "Updated", variant: "accent" },
  out_of_date: { label: "Out of date", variant: "warning" },
};

const shortDate = (iso: string) =>
  new Date(iso).toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
  });

/** The one-line note under a suggestion's name: what accepting does, or why it cannot. */
function note(suggestion: SuggestedFile): string {
  const updated = suggestion.current_updated_at
    ? shortDate(suggestion.current_updated_at)
    : "";
  if (suggestion.action === "added") {
    return `A new file in ${suggestion.source.name}.`;
  }
  if (suggestion.action === "out_of_date") {
    return suggestion.current_updated_at
      ? `The file was changed on ${updated} after this was suggested. Reject it and ask again.`
      : "The file was deleted after this was suggested. Reject it and ask again.";
  }
  if (suggestion.was_new) {
    return "Suggested as new; a file with this name was added since. Accepting replaces it.";
  }
  return `Replaces the current file (${originLabel(suggestion.current_kind ?? "uploaded")}, updated ${updated}).`;
}

/** One suggestion's row; it owns the decisions so a failure shows under the name. */
function SuggestionRow({
  workspaceId,
  suggestion,
  showSource,
  canEdit,
}: {
  workspaceId: string;
  suggestion: SuggestedFile;
  showSource: boolean;
  canEdit: boolean;
}) {
  const accept = useAcceptSuggestedFile(workspaceId);
  const reject = useRejectSuggestedFile(workspaceId);
  const action = ACTION[suggestion.action] ?? ACTION.updated!;
  const busy = accept.isPending || reject.isPending;
  const failure = accept.error ?? reject.error;
  return (
    <TableRow>
      <TableCell>
        <Badge variant={action.variant}>{action.label}</Badge>
      </TableCell>
      <TableCell className="py-2.5">
        <div className="flex items-center gap-2.5">
          <FileTypeTile mime={suggestion.mime} />
          <div className="flex min-w-0 flex-col gap-0.5 whitespace-normal">
            <FileName name={suggestion.name} />
            <span className="text-xs text-subtle-foreground">
              {note(suggestion)}
            </span>
            {failure && <ErrorText>{failure.message}</ErrorText>}
          </div>
        </div>
      </TableCell>
      {showSource && (
        <TableCell className="truncate text-muted-foreground">
          {suggestion.source.name}
        </TableCell>
      )}
      <TableCell>
        <Badge>{typeLabel(suggestion.mime)}</Badge>
      </TableCell>
      <TableCell className="text-right text-muted-foreground tabular-nums">
        {formatSize(suggestion.size)}
      </TableCell>
      <TableCell>
        <div className="flex flex-col gap-0.5 text-xs text-muted-foreground">
          <span className="tabular-nums">
            {new Date(suggestion.created_at).toLocaleString(undefined, {
              day: "numeric",
              month: "short",
              hour: "2-digit",
              minute: "2-digit",
            })}
          </span>
          <span>
            {suggestion.origin === "job"
              ? "From a background job"
              : "From chat"}
          </span>
        </div>
      </TableCell>
      <TableCell>
        <div className="flex justify-end gap-1.5">
          {isMarkdown(suggestion) ? (
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button
                  type="button"
                  variant="ghost"
                  aria-label={`Download suggested ${suggestion.name}`}
                >
                  <Download aria-hidden />
                  Download
                  <ChevronDown aria-hidden className="size-3.5" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem asChild>
                  <a
                    href={suggestedFileDownloadUrl(
                      workspaceId,
                      suggestion.id,
                      "pdf",
                    )}
                    download={pdfName(suggestion.name)}
                  >
                    Download as PDF
                  </a>
                </DropdownMenuItem>
                <DropdownMenuItem asChild>
                  <a
                    href={suggestedFileDownloadUrl(workspaceId, suggestion.id)}
                    download={suggestion.name}
                  >
                    Download as Markdown
                  </a>
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          ) : (
            <Button variant="ghost" asChild>
              <a
                href={suggestedFileDownloadUrl(workspaceId, suggestion.id)}
                download={suggestion.name}
                aria-label={`Download suggested ${suggestion.name}`}
              >
                <Download aria-hidden />
                Download
              </a>
            </Button>
          )}
          {canEdit && suggestion.action !== "out_of_date" && (
            <Button
              type="button"
              disabled={busy}
              onClick={() =>
                accept.mutate(suggestion.id, {
                  onSuccess: () =>
                    toast.success(
                      `${suggestion.name} accepted. It is now in Files.`,
                    ),
                })
              }
            >
              <Check aria-hidden className="text-success-strong" />
              Accept
            </Button>
          )}
          {canEdit && (
            <Button
              type="button"
              disabled={busy}
              onClick={() =>
                reject.mutate(suggestion.id, {
                  onSuccess: () =>
                    toast.success(`${suggestion.name} rejected.`),
                })
              }
            >
              <X aria-hidden className="text-danger-strong" />
              Reject
            </Button>
          )}
        </div>
      </TableCell>
    </TableRow>
  );
}

/**
 * The Suggested tab of Documents: the files the Assistant wrote, from chat or a background
 * job. Any member downloads one to check it; owners and editors accept (it is saved,
 * overwriting a file of that name) or reject it.
 */
export function SuggestedFilesTab({
  workspaceId,
  suggestions,
  showSource,
  canEdit,
}: {
  workspaceId: string;
  suggestions: {
    data?: SuggestedFile[];
    isPending: boolean;
    isError: boolean;
    error: Error | null;
  };
  showSource: boolean;
  canEdit: boolean;
}) {
  return (
    <div className="flex flex-col gap-3">
      <Hint>
        Files the AI wrote, from chat or a background job. Download one to check
        it, then accept or reject. Nothing is saved until you accept; an update
        replaces the current file.
      </Hint>
      {suggestions.isPending ? (
        <Loading className="p-0" />
      ) : suggestions.isError ? (
        <ErrorText>
          Could not load the suggestions: {suggestions.error?.message}
        </ErrorText>
      ) : (suggestions.data ?? []).length === 0 ? (
        <EmptyState>
          Nothing to review. Files the Assistant writes show up here.
        </EmptyState>
      ) : (
        <TableCard>
          <Table className="table-fixed">
            <TableHeader>
              <TableRow>
                <TableHead scope="col" className="w-28">
                  Action
                </TableHead>
                <TableHead scope="col">Name</TableHead>
                {showSource && (
                  <TableHead scope="col" className="w-36">
                    Source
                  </TableHead>
                )}
                <TableHead scope="col" className="w-24">
                  Type
                </TableHead>
                <TableHead scope="col" className="w-24 text-right">
                  Size
                </TableHead>
                <TableHead scope="col" className="w-40">
                  Suggested
                </TableHead>
                <TableHead scope="col" className="w-64">
                  <span className="sr-only">Actions</span>
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {(suggestions.data ?? []).map((suggestion) => (
                <SuggestionRow
                  key={suggestion.id}
                  workspaceId={workspaceId}
                  suggestion={suggestion}
                  showSource={showSource}
                  canEdit={canEdit}
                />
              ))}
            </TableBody>
          </Table>
        </TableCard>
      )}
    </div>
  );
}
