"use client";

import {
  Copy,
  Download,
  FileCode,
  Info,
  RotateCcw,
  TriangleAlert,
} from "lucide-react";
import { useState } from "react";

import { ApiError } from "../api/client";
import { PLATFORM_LABELS } from "../api/dataWarehouse";
import {
  ddlFileUrl,
  ddlZipUrl,
  useDdlFiles,
  useDdlFileText,
  useResetDdlFiles,
  type DdlFile,
  type DdlFileList,
} from "../api/ddl";
import { allows, type Workspace } from "../api/workspaces";
import { EmptyState } from "../components/EmptyState";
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
import { toast } from "../components/ui/sonner";
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from "../components/ui/tooltip";
import { cn } from "../lib/utils";
import { Loading } from "../shell/Loading";
import { ErrorText, monoClasses } from "./parts";

const GROUPS = [
  { layer: "staging", label: "Staging" },
  { layer: "core", label: "Core" },
  { layer: "mart", label: "Mart" },
] as const;

/** The section names a file's `-- <name>` lines head. */
const SECTIONS = new Set([
  "Renames",
  "Table",
  "Columns",
  "Types and nullability",
  "Unknown row",
  "Rows",
  "Not null",
  "Foreign keys",
  "Indexes",
  "Comments",
]);

const dateTime = new Intl.DateTimeFormat("en-GB", {
  day: "numeric",
  month: "short",
  year: "numeric",
  hour: "2-digit",
  minute: "2-digit",
});

function fileName(file: DdlFile): string {
  return file.path.split("/").pop() ?? file.path;
}

function meta(file: DdlFile, platform: string, count: number): string {
  const joined =
    file.layer === null ? ` · all ${count} files joined in run order` : "";
  return `${platform}${joined} · Updated ${dateTime.format(new Date(file.updated_at)).replace(" at ", ", ")} · ${file.line_count} lines`;
}

function lineKind(text: string): "head" | "note" | "code" {
  if (!text.startsWith("--")) {
    return "code";
  }
  return SECTIONS.has(text.slice(3)) && text.startsWith("-- ")
    ? "head"
    : "note";
}

/**
 * Data Warehouse > DDL (spec §6.10): the per-table scripts for the target platform, in run
 * order, with `run-all.sql` first. Any member reads, copies and downloads them; only owners
 * reset them.
 */
export function DdlPanel({ workspace }: { workspace: Workspace }) {
  const files = useDdlFiles(workspace.id);

  if (files.isPending) {
    return <Loading />;
  }
  if (files.isError) {
    return (
      <ErrorText>Could not load the DDL files: {files.error.message}</ErrorText>
    );
  }
  return <Files workspace={workspace} list={files.data} />;
}

function Files({
  workspace,
  list,
}: {
  workspace: Workspace;
  list: DdlFileList;
}) {
  const platform = PLATFORM_LABELS[list.platform];
  const tables = list.items.filter((f) => f.layer !== null);
  const [chosen, setChosen] = useState<string | null>(null);
  const [resetting, setResetting] = useState(false);
  const reset = useResetDdlFiles(workspace.id);
  const canReset = allows(workspace, "ddl.reset");

  // Opens on the first table's file; a file removed since falls back to it too.
  const selected =
    list.items.find((f) => f.path === chosen) ?? tables[0] ?? list.items[0];
  const text = useDdlFileText(workspace.id, selected?.path ?? null);

  const header = (
    <section className="flex flex-wrap items-start gap-3 border-b border-border pb-5">
      <div className="flex min-w-0 flex-[1_1_26rem] flex-col gap-1.5">
        <h2 id="folder-title" className="text-md font-medium text-foreground">
          DDL
        </h2>
        <p className="text-muted-foreground">
          Scripts for {platform}, one per table. They update with every change
          to the model, and each one is safe to run any number of times.
        </p>
      </div>
      {tables.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {canReset && (
            <Button type="button" onClick={() => setResetting(true)}>
              <RotateCcw aria-hidden />
              Reset DDL files
            </Button>
          )}
          <Button asChild variant="primary">
            <a href={ddlZipUrl(workspace.id)} download>
              <Download aria-hidden />
              Download all (.zip)
            </a>
          </Button>
        </div>
      )}
    </section>
  );

  if (tables.length === 0 || !selected) {
    return (
      <div className="flex flex-col gap-5">
        {header}
        <EmptyState
          icon={<FileCode />}
          title={<h3 className="text-md font-medium">No DDL files yet</h3>}
        >
          A file appears here for each table as soon as Staging, Core or Mart
          has one.
        </EmptyState>
      </div>
    );
  }

  async function copy() {
    try {
      await navigator.clipboard.writeText(text.data ?? "");
    } catch {
      toast.error("Could not copy the file.");
      return;
    }
    toast.success("Copied.");
  }

  const lines = (text.data ?? "").replace(/\n$/, "").split("\n");
  const runAll = list.items.find((f) => f.layer === null);

  return (
    <div className="flex flex-col gap-5">
      {header}
      <p className="m-0 flex items-start gap-2.5 rounded-pill border border-border bg-surface px-3 py-2.5 text-sm text-muted-foreground">
        <Info aria-hidden className="mt-0.5 size-4 shrink-0 text-info" />
        <span>
          Run{" "}
          <span className={cn(monoClasses, "text-foreground")}>
            run-all.sql
          </span>{" "}
          for a full install, or one table&apos;s file to update that table.
          Tables and columns deleted from the model are not dropped: deployed
          databases keep them until you drop them by hand.
        </span>
      </p>
      <div className="flex flex-wrap items-start gap-4">
        <nav
          aria-label="Files, in run order"
          className="flex min-w-0 flex-[1_1_16rem] flex-col gap-0.5 rounded-pill border border-border p-2 lg:max-w-75"
        >
          <div className="flex justify-between px-2 pt-1 pb-2 text-xs font-medium text-subtle-foreground">
            <span>Files, in run order</span>
            <span className="tabular-nums">{list.items.length} files</span>
          </div>
          {runAll && (
            <FileButton
              file={runAll}
              selected={selected.path === runAll.path}
              onPick={() => setChosen(runAll.path)}
            />
          )}
          {GROUPS.map(({ layer, label }) => {
            const group = tables.filter((f) => f.layer === layer);
            return (
              group.length > 0 && (
                <div key={layer} className="flex flex-col gap-0.5">
                  <div className="px-2 pt-2.5 pb-1 text-xs font-medium text-subtle-foreground">
                    {label}
                  </div>
                  {group.map((f) => (
                    <FileButton
                      key={f.path}
                      file={f}
                      selected={selected.path === f.path}
                      onPick={() => setChosen(f.path)}
                    />
                  ))}
                </div>
              )
            );
          })}
        </nav>

        <section
          aria-label="File"
          className="flex min-w-0 flex-[999_1_32rem] flex-col overflow-hidden rounded-pill border border-border"
        >
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-3 py-2.5">
            <div className="flex min-w-0 flex-col">
              <span className={cn(monoClasses, "font-medium")}>
                {selected.path}
              </span>
              <span className="text-xs text-subtle-foreground">
                {meta(selected, platform, list.items.length)}
              </span>
            </div>
            <div className="flex gap-1">
              <Button
                type="button"
                variant="ghost"
                onClick={copy}
                disabled={!text.data}
              >
                <Copy aria-hidden />
                Copy
              </Button>
              <Button asChild>
                <a
                  href={ddlFileUrl(workspace.id, selected.path)}
                  download={fileName(selected)}
                >
                  <Download aria-hidden />
                  Download
                </a>
              </Button>
            </div>
          </div>
          {text.isError ? (
            <div className="p-3">
              <ErrorText>
                Could not load the file: {text.error.message}
              </ErrorText>
            </div>
          ) : text.isPending ? (
            <Loading />
          ) : (
            <div
              tabIndex={0}
              aria-label={`${selected.path} text`}
              className={cn(
                monoClasses,
                "max-h-160 overflow-auto bg-surface py-3 leading-5",
              )}
            >
              {lines.map((line, i) => {
                const kind = lineKind(line);
                return (
                  <div key={i} className="flex min-h-5 whitespace-pre">
                    <span
                      aria-hidden
                      className="w-11 flex-none pe-4 text-end text-subtle-foreground tabular-nums select-none"
                    >
                      {i + 1}
                    </span>
                    <span
                      className={cn(
                        "pe-4",
                        kind === "head" && "font-medium text-primary",
                        kind === "note" && "text-subtle-foreground",
                        kind === "code" && "text-foreground",
                      )}
                    >
                      {line}
                    </span>
                  </div>
                );
              })}
            </div>
          )}
        </section>
      </div>

      <Dialog open={resetting} onOpenChange={setResetting}>
        <DialogContent className="w-[min(480px,calc(100%-2rem))]">
          <DialogHeader>
            <DialogTitle>Reset DDL files?</DialogTitle>
            <DialogDescription>
              Every file is rebuilt from the current design: one{" "}
              <span className={cn(monoClasses, "text-foreground")}>
                CREATE TABLE
              </span>{" "}
              per table, with its keys, indexes, comments and rows. Renames and
              other changes recorded in the files are removed.
            </DialogDescription>
          </DialogHeader>
          <p className="m-0 flex items-start gap-2.5 rounded-pill bg-warning-subtle px-3 py-2.5 text-sm text-warning-strong">
            <TriangleAlert aria-hidden className="mt-0.5 size-4 shrink-0" />
            <span>
              Databases that are not up to date will no longer be upgraded by
              these files. Reset only when every environment matches the current
              design.
            </span>
          </p>
          <p className="m-0 text-xs text-subtle-foreground">
            Runs as a job. Only owners can reset.
          </p>
          <DialogFooter>
            <DialogClose asChild>
              <Button type="button">Cancel</Button>
            </DialogClose>
            <Button
              type="button"
              variant="destructive"
              disabled={reset.isPending}
              onClick={() =>
                reset.mutate(undefined, {
                  onSuccess: () => {
                    setResetting(false);
                    toast.success("Resetting the DDL files. See Jobs.");
                  },
                  onError: (error) => {
                    setResetting(false);
                    toast.error(
                      error instanceof ApiError &&
                        error.code === "ddl_reset_running"
                        ? "A reset is already running."
                        : `Could not reset the DDL files: ${error.message}`,
                    );
                  },
                })
              }
            >
              Reset DDL files
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </div>
  );
}

function FileButton({
  file,
  selected,
  onPick,
}: {
  file: DdlFile;
  selected: boolean;
  onPick: () => void;
}) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <button
          type="button"
          aria-current={selected ? "true" : undefined}
          onClick={onPick}
          className={cn(
            "flex h-8 w-full items-center gap-2 rounded-md px-2 text-start hover:bg-muted",
            selected && "bg-primary-subtle text-primary hover:bg-primary-subtle",
          )}
        >
          <span
            className={cn(
              monoClasses,
              "w-5 text-xs tabular-nums",
              selected ? "text-primary" : "text-subtle-foreground",
            )}
          >
            {file.step === null ? "" : String(file.step).padStart(2, "0")}
          </span>
          <span className={cn(monoClasses, "min-w-0 flex-1 truncate")}>
            {fileName(file)}
          </span>
        </button>
      </TooltipTrigger>
      <TooltipContent side="right" className={monoClasses}>
        {file.path}
      </TooltipContent>
    </Tooltip>
  );
}
