import { fileTypeIcon } from "./fileLabels";

export function FileTypeTile({ mime }: { mime: string }) {
  return (
    <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-muted text-muted-foreground">
      {fileTypeIcon(mime)}
    </span>
  );
}

export function FileName({ name }: { name: string }) {
  const dot = name.lastIndexOf(".");
  const stem = dot === -1 ? name : name.slice(0, dot);
  const extension = dot === -1 ? "" : name.slice(dot);

  return (
    <span className="flex min-w-0 font-sans font-medium text-foreground">
      <span className="truncate underline-offset-2 group-hover/file-link:underline group-focus/file-link:underline">
        {stem}
      </span>
      {extension && (
        <span className="max-w-full shrink-0 truncate font-normal text-subtle-foreground">
          {extension}
        </span>
      )}
    </span>
  );
}
