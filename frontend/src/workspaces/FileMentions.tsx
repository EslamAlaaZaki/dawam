"use client";

// @mentioning Workspace files in the assistant's composer: the `@` trigger, the
// searchable list, and the chips a mention shows as, in the composer and in sent messages.
import { FileText, X } from "lucide-react";
import Link from "next/link";
import type { ReactNode } from "react";

import type { FoundFile, MentionedFile } from "../api/assistant";
import { cn } from "../lib/utils";
import { monoClasses } from "./parts";

/** The `@term` the caret is in, if any: where it starts and what was typed after the `@`. */
export function mentionAt(
  text: string,
  caret: number,
): { start: number; term: string } | null {
  const match = /(?:^|\s)@([^\s@]*)$/.exec(text.slice(0, caret));
  const term = match?.[1];
  return term === undefined ? null : { start: caret - term.length - 1, term };
}

/** Whether `text` mentions `path`: `@path` followed by whitespace, the end, or punctuation,
 * so `@a.md` is not found in `@a.md.bak`. */
export function mentionsPath(text: string, path: string): boolean {
  const token = `@${path}`;
  for (
    let at = text.indexOf(token);
    at >= 0;
    at = text.indexOf(token, at + 1)
  ) {
    // A full stop ends the mention only at the end of a sentence, not inside a longer path.
    const after = text.slice(at + token.length, at + token.length + 2);
    if (after === "" || /^([\s,;:!?)]|\.(\s|$))/.test(after)) {
      return true;
    }
  }
  return false;
}

/** Why a file cannot be picked yet, or null when it can. */
export function unavailable(file: FoundFile): string | null {
  if (file.mentionable) {
    return null;
  }
  if (file.index_status === "failed") {
    return "Failed";
  }
  if (file.index_status === "queued") {
    return "Queued…";
  }
  if (file.index_status === "indexed") {
    return "No text";
  }
  return "Indexing…";
}

/** "PDF", "XLSX": the file's extension, else its MIME subtype. */
function typeOf(file: FoundFile): string {
  const dot = file.path.lastIndexOf(".");
  const ext =
    dot > 0 ? file.path.slice(dot + 1) : (file.mime.split("/")[1] ?? "");
  return ext.toUpperCase().slice(0, 6);
}

/** The file's page: its folder in the Workspace, with the file picked. */
export function fileHref(workspaceId: string, file: MentionedFile): string {
  const folder =
    file.source.kind === "data_warehouse"
      ? "dw/files"
      : `systems/${file.source.id}/documents`;
  return `/workspaces/${workspaceId}?folder=${folder}&file=${file.file_id}`;
}

const chipClasses =
  "inline-flex max-w-full items-center gap-1 rounded-md bg-primary-subtle px-1.5 py-0.5 align-baseline text-primary";

/** A mention in a sent message: links to the file under its current name; a deleted file is
 * greyed out, unlinked. */
export function MentionChip({
  workspaceId,
  file,
}: {
  workspaceId: string;
  file: MentionedFile;
}) {
  const body = (
    <>
      <FileText aria-hidden className="size-3.5 shrink-0" />
      <span className={cn("truncate", monoClasses)}>{file.name}</span>
      {file.deleted && <span className="shrink-0 text-xs">(deleted)</span>}
    </>
  );
  return file.deleted ? (
    <span className={cn(chipClasses, "bg-muted text-subtle-foreground")}>
      {body}
    </span>
  ) : (
    <Link href={fileHref(workspaceId, file)} className={chipClasses}>
      {body}
    </Link>
  );
}

/** A member's message: the text with each mentioned file as a chip. A file's `@name` in the
 * text becomes its chip; a file renamed since (so no longer in the text) follows the text
 * as a chip. */
export function MessageText({
  content,
  files,
  workspaceId,
}: {
  content: string;
  files: readonly MentionedFile[];
  workspaceId: string;
}) {
  const parts: ReactNode[] = [];
  const placed = new Set<string>();
  // Longest names first, so a path is not cut short by a shorter one that starts it.
  const byLength = [...files].sort((a, b) => b.name.length - a.name.length);
  let rest = content;
  while (rest) {
    let at = -1;
    let found: MentionedFile | undefined;
    for (const file of byLength) {
      const i = rest.indexOf(`@${file.name}`);
      if (i >= 0 && (at < 0 || i < at)) {
        at = i;
        found = file;
      }
    }
    if (!found) {
      break;
    }
    if (at > 0) {
      parts.push(rest.slice(0, at));
    }
    parts.push(
      <MentionChip key={parts.length} workspaceId={workspaceId} file={found} />,
    );
    placed.add(found.file_id);
    rest = rest.slice(at + found.name.length + 1);
  }
  parts.push(rest);
  const others = files.filter((f) => !placed.has(f.file_id));
  return (
    <>
      {parts}
      {others.length > 0 && (
        <span className="mt-1 flex flex-wrap gap-1">
          {others.map((file) => (
            <MentionChip
              key={file.file_id}
              workspaceId={workspaceId}
              file={file}
            />
          ))}
        </span>
      )}
    </>
  );
}

/** The files picked for the message being written, removable. */
export function PickedFiles({
  files,
  onRemove,
}: {
  files: readonly { id: string; path: string }[];
  onRemove: (id: string) => void;
}) {
  if (files.length === 0) {
    return null;
  }
  return (
    <ul
      aria-label="Mentioned files"
      className="flex flex-wrap gap-1 px-2.5 pt-2"
    >
      {files.map((file) => (
        <li key={file.id} className={chipClasses}>
          <FileText aria-hidden className="size-3.5 shrink-0" />
          <span className={cn("truncate", monoClasses)}>{file.path}</span>
          <button
            type="button"
            aria-label={`Remove ${file.path}`}
            className="shrink-0 rounded-sm hover:text-foreground"
            onClick={() => onRemove(file.id)}
          >
            <X aria-hidden className="size-3.5" />
          </button>
        </li>
      ))}
    </ul>
  );
}

export const optionId = (listId: string, index: number) => `${listId}-${index}`;

/** The searchable list of files under the composer's `@`. The input keeps focus; the
 * active row is announced through its `aria-activedescendant` (`optionId`). */
export function MentionList({
  items,
  searching,
  active,
  onActive,
  onPick,
  listId,
}: {
  items: readonly FoundFile[];
  searching: boolean;
  active: number;
  onActive: (index: number) => void;
  onPick: (file: FoundFile) => void;
  listId: string;
}) {
  return (
    <div className="absolute inset-x-0 bottom-full z-30 mb-1 max-h-64 overflow-y-auto rounded-xl border border-border-strong bg-surface-raised p-1 shadow-lg">
      {items.length === 0 ? (
        <p className="px-2.5 py-2 text-sm text-muted-foreground">
          {searching ? "Searching files…" : "No files match."}
        </p>
      ) : (
        <ul id={listId} role="listbox" aria-label="Workspace files">
          {items.map((file, index) => {
            const why = unavailable(file);
            return (
              <li
                key={file.id}
                id={optionId(listId, index)}
                role="option"
                aria-selected={index === active}
                aria-disabled={why !== null || undefined}
                onMouseEnter={() => onActive(index)}
                // Keep the input's focus and caret while picking with the mouse.
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => why === null && onPick(file)}
                className={cn(
                  "flex items-center gap-2 rounded-lg px-2.5 py-1.5 text-sm",
                  why === null ? "cursor-pointer" : "text-subtle-foreground",
                  index === active && "bg-muted",
                )}
              >
                <FileText aria-hidden className="size-4 shrink-0" />
                <span className="min-w-0 flex-1 truncate">
                  <span className={monoClasses}>{file.path}</span>
                  <span className="text-muted-foreground">
                    {" · "}
                    {file.source.name}
                  </span>
                </span>
                <span
                  className={cn(
                    "shrink-0 text-xs text-subtle-foreground",
                    monoClasses,
                  )}
                >
                  {typeOf(file)}
                </span>
                {why && <span className="shrink-0 text-xs">{why}</span>}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
