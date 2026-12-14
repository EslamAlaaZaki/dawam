"use client";

import { Download, MoreHorizontal, Upload } from "lucide-react";
import { useSearchParams } from "next/navigation";
import { useRef, useState, type FormEvent } from "react";

import {
  areaOf,
  areaZipUrl,
  fileDownloadUrl,
  isEditable,
  isMarkdown,
  pdfName,
  useAreaFiles,
  useDeleteFile,
  useFileText,
  useReplaceFile,
  useSaveFileText,
  useSuggestedFiles,
  useUploadFile,
  useWorkspaceFiles,
  type FileArea,
  type SourcedFile,
  type WorkspaceFile,
} from "../api/files";
import { useMembers } from "../api/members";
import { allows, type Workspace } from "../api/workspaces";
import { ConfirmDialog } from "../components/entity/ConfirmDialog";
import { PageHeader } from "../components/PageHeader";
import { WarningMark } from "../components/WarningMark";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "../components/ui/dialog";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "../components/ui/dropdown-menu";
import { toast } from "../components/ui/sonner";
import { Tabs, TabsList, TabsTrigger } from "../components/ui/tabs";
import { Textarea } from "../components/ui/textarea";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "../components/ui/table";
import {
  EmptyState,
  ErrorText,
  Hint,
  TableCard,
  labelClasses,
  monoClasses,
} from "./parts";
import { Loading } from "../shell/Loading";
import { ORIGIN, formatSize, typeLabel } from "./fileLabels";
import { FileName, FileTypeTile } from "./FileName";
import { SuggestedFilesTab } from "./SuggestedFilesTab";

const TEXT_STATUS: Record<string, string> = {
  extracted: "Text extracted",
  no_text_found: "No text found",
  none: "—",
};

const INDEX_STATUS: Record<string, string> = {
  queued: "Queued",
  extracting: "Extracting",
  ocr: "Reading scans",
  chunking: "Chunking",
  embedding: "Embedding",
  indexed: "Indexed",
  failed: "Failed",
};

/** The merged Text + Indexing column: the index badge, then one caption line. An indexed
 * file whose passages were not (all) embedded shows a "!" with the reason; with no vector at
 * all it reads Text only (search still finds it by its words). */
function StatusCell({ file }: { file: WorkspaceFile }) {
  const indexed = file.index_status === "indexed";
  const textOnly = indexed && file.text_only === true;
  const label = textOnly
    ? "Text only"
    : (INDEX_STATUS[file.index_status] ?? file.index_status);
  const textStatus = TEXT_STATUS[file.text_status] ?? file.text_status;
  const variant = textOnly
    ? "warning"
    : indexed
      ? "success"
      : file.index_status === "failed"
        ? "danger"
        : "info";
  const failed = file.index_status === "failed" && file.index_error;
  const caption = failed || file.index_note || textStatus;
  return (
    <div className="flex flex-col items-start gap-1">
      <span className="inline-flex items-center">
        <Badge variant={variant}>{label}</Badge>
        {indexed && file.embedding_error && (
          <WarningMark message={file.embedding_error} />
        )}
      </span>
      <span
        className={`text-xs ${failed ? "text-danger-strong" : "text-muted-foreground"}`}
      >
        {caption}
      </span>
    </div>
  );
}

function TextEditor({
  workspaceId,
  area,
  file,
  onClose,
}: {
  workspaceId: string;
  area: FileArea;
  file: WorkspaceFile;
  onClose: () => void;
}) {
  const text = useFileText(workspaceId, file.id);
  const save = useSaveFileText(workspaceId, area, file.id);
  const [draft, setDraft] = useState<string | null>(null);

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    save.mutate(draft ?? text.data ?? "", { onSuccess: onClose });
  }

  return (
    <form
      className="flex flex-col gap-3.5"
      onSubmit={onSubmit}
      aria-label={`Edit ${file.name}`}
    >
      <DialogHeader>
        <DialogTitle>Edit {file.name}</DialogTitle>
        <DialogDescription className="sr-only">
          Edit the text of this file in the browser.
        </DialogDescription>
      </DialogHeader>
      {text.isPending ? (
        <Loading className="p-0" />
      ) : text.isError ? (
        <ErrorText>Could not load the file: {text.error.message}</ErrorText>
      ) : (
        <label className={labelClasses}>
          Content
          <Textarea
            rows={16}
            spellCheck={false}
            className={monoClasses}
            value={draft ?? text.data}
            onChange={(event) => setDraft(event.target.value)}
          />
        </label>
      )}
      <Hint>Saving overwrites the file; there is no version history.</Hint>
      {save.isError && <ErrorText>{save.error.message}</ErrorText>}
      <DialogFooter>
        <Button type="button" onClick={onClose}>
          Cancel
        </Button>
        <Button
          type="submit"
          variant="primary"
          disabled={!text.isSuccess || save.isPending}
        >
          Save
        </Button>
      </DialogFooter>
    </form>
  );
}

/**
 * The row's `⋯` menu: download (a Markdown file as PDF or as Markdown), then, for owners
 * and editors, edit (text files) or replace (the others), then delete.
 */
function RowActions({
  workspaceId,
  file,
  canEdit,
  replace,
  onEdit,
  onDelete,
}: {
  workspaceId: string;
  file: WorkspaceFile;
  canEdit: boolean;
  replace: ReturnType<typeof useReplaceFile>;
  onEdit: () => void;
  onDelete: () => void;
}) {
  const picker = useRef<HTMLInputElement>(null);
  return (
    <>
      <input
        ref={picker}
        type="file"
        hidden
        aria-label={`Replace ${file.name}`}
        onChange={(event) => {
          const chosen = event.target.files?.[0];
          if (chosen) {
            replace.mutate(chosen);
          }
          event.target.value = "";
        }}
      />
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label={`Actions for ${file.name}`}
          >
            <MoreHorizontal aria-hidden />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          {isMarkdown(file) ? (
            <>
              <DropdownMenuItem asChild>
                <a
                  href={fileDownloadUrl(workspaceId, file.id, "pdf")}
                  download={pdfName(file.name)}
                >
                  Download as PDF
                </a>
              </DropdownMenuItem>
              <DropdownMenuItem asChild>
                <a
                  href={fileDownloadUrl(workspaceId, file.id)}
                  download={file.name}
                >
                  Download as Markdown
                </a>
              </DropdownMenuItem>
            </>
          ) : (
            <DropdownMenuItem asChild>
              <a
                href={fileDownloadUrl(workspaceId, file.id)}
                download={file.name}
              >
                Download
              </a>
            </DropdownMenuItem>
          )}
          {canEdit && (
            <>
              {isEditable(file) ? (
                <DropdownMenuItem
                  aria-label={`Edit ${file.name}`}
                  onSelect={onEdit}
                >
                  Edit
                </DropdownMenuItem>
              ) : (
                <DropdownMenuItem onSelect={() => picker.current?.click()}>
                  Replace…
                </DropdownMenuItem>
              )}
              <DropdownMenuSeparator />
              <DropdownMenuItem variant="danger" onSelect={onDelete}>
                Delete…
              </DropdownMenuItem>
            </>
          )}
        </DropdownMenuContent>
      </DropdownMenu>
    </>
  );
}

/** One file's row; it owns the replace mutation so its error shows under the name. */
function FileRow({
  workspaceId,
  file,
  author,
  canEdit,
  showSource,
  onEdit,
}: {
  workspaceId: string;
  file: WorkspaceFile & { source?: SourcedFile["source"] };
  showSource: boolean;
  author: string | null | undefined;
  canEdit: boolean;
  onEdit: () => void;
}) {
  // The file's own area, so a change refreshes the lists it appears in.
  const area = areaOf(file);
  const replace = useReplaceFile(workspaceId, area, file.id);
  const remove = useDeleteFile(workspaceId, area, file.id);
  const [confirming, setConfirming] = useState(false);
  return (
    <TableRow>
      <TableCell className="py-2.5">
        <a
          href={fileDownloadUrl(
            workspaceId,
            file.id,
            isMarkdown(file) ? "pdf" : undefined,
          )}
          download={isMarkdown(file) ? pdfName(file.name) : file.name}
          aria-label={file.name}
          className="group/file-link flex min-w-0 items-center gap-2.5 no-underline"
        >
          <FileTypeTile mime={file.mime} />
          <FileName name={file.name} />
          <Download
            aria-hidden="true"
            className="size-3.5 shrink-0 text-subtle-foreground opacity-0 group-hover/row:opacity-100 group-focus/file-link:opacity-100"
            strokeWidth={1.75}
          />
        </a>
        {replace.isError && (
          <div className="ps-10.5">
            <ErrorText>{replace.error.message}</ErrorText>
          </div>
        )}
      </TableCell>
      {showSource && (
        <TableCell className="truncate text-muted-foreground">
          {file.source?.name}
        </TableCell>
      )}
      <TableCell>
        <Badge variant={(ORIGIN[file.kind] ?? ORIGIN.uploaded!).variant}>
          {(ORIGIN[file.kind] ?? ORIGIN.uploaded!).label}
        </Badge>
      </TableCell>
      <TableCell>
        <Badge>{typeLabel(file.mime)}</Badge>
      </TableCell>
      <TableCell>
        <StatusCell file={file} />
      </TableCell>
      <TableCell className="text-right tabular-nums">
        {formatSize(file.size)}
      </TableCell>
      <TableCell>
        <div className="flex flex-col gap-0.5">
          <span>{new Date(file.updated_at).toLocaleDateString()}</span>
          <span className="truncate text-xs text-muted-foreground">
            {author || "—"}
          </span>
        </div>
      </TableCell>
      <TableCell className="text-right">
        <RowActions
          workspaceId={workspaceId}
          file={file}
          canEdit={canEdit}
          replace={replace}
          onEdit={onEdit}
          onDelete={() => {
            remove.reset();
            setConfirming(true);
          }}
        />
        {canEdit && (
          <ConfirmDialog
            open={confirming}
            onOpenChange={setConfirming}
            title={`Delete ${file.name}?`}
            description="The file is removed for everyone, with its search passages and embeddings, and its links to tables and columns. This cannot be undone."
            confirmLabel="Delete"
            pending={remove.isPending}
            error={remove.error}
            onConfirm={() =>
              remove.mutate(undefined, {
                onSuccess: () => {
                  setConfirming(false);
                  toast.success(`Deleted ${file.name}.`);
                },
              })
            }
          />
        )}
      </TableCell>
    </TableRow>
  );
}

/**
 * The file area of a Source System (its Documents folder) or of the Data Warehouse: every
 * file with its type, size, author and last update; any member downloads a file or the
 * whole area as a zip (a Markdown file as PDF or Markdown); owners and editors edit
 * text files in the browser, replace binary ones, delete files, and upload.
 */
export function DocumentsPanel({
  workspace,
  area,
  title,
  ownerName,
  hideTitle = false,
}: {
  workspace: Workspace;
  area: FileArea;
  title: string;
  ownerName: string;
  /** Keep the title for screen readers only: the breadcrumb already names the page. */
  hideTitle?: boolean;
}) {
  // The Data Warehouse's Documents list every file of the Workspace, with its Source.
  const wide = area === "data-warehouse";
  const areaFiles = useAreaFiles(workspace.id, area, !wide);
  const allFiles = useWorkspaceFiles(workspace.id, wide);
  const files = wide ? allFiles : areaFiles;
  const suggestions = useSuggestedFiles(
    workspace.id,
    wide ? null : (area as { systemId: string }).systemId,
  );
  const searchParams = useSearchParams();
  // A chat's suggested file links here with `tab=suggested`.
  const [tab, setTab] = useState<"files" | "suggested">(
    searchParams.get("tab") === "suggested" ? "suggested" : "files",
  );
  const pending = suggestions.data?.length ?? 0;
  const members = useMembers(workspace.id);
  const upload = useUploadFile(workspace.id, area);
  const [editing, setEditing] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const canEdit = allows(workspace, "file.upload");
  const authors = new Map(
    (members.data ?? []).map((m) => [m.user_id, m.display_name]),
  );
  const editedFile = files.data?.find((file) => file.id === editing);
  const editedArea = editedFile ? areaOf(editedFile) : area;

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const input = form.elements.namedItem("file") as HTMLInputElement;
    const file = input.files?.[0];
    if (file) {
      upload.mutate(file, {
        onSuccess: () => {
          toast.success("Uploaded.");
          form.reset();
          setUploading(false);
        },
      });
    }
  }

  const hasFiles = files.data && files.data.length > 0;
  return (
    <section aria-labelledby="folder-title" className="flex flex-col gap-5">
      <PageHeader
        title={<span id="folder-title">{title}</span>}
        hideTitle={hideTitle}
        actions={
          tab === "files" && (hasFiles || canEdit) ? (
            <>
              {hasFiles && (
                <Button asChild>
                  <a href={areaZipUrl(workspace.id, area)} download>
                    Download all as zip
                  </a>
                </Button>
              )}
              {canEdit && (
                <Button
                  type="button"
                  variant="primary"
                  onClick={() => setUploading(true)}
                >
                  <Upload aria-hidden />
                  Upload
                </Button>
              )}
            </>
          ) : undefined
        }
      />
      <Tabs
        value={tab}
        onValueChange={(v) => setTab(v as "files" | "suggested")}
      >
        <TabsList className="px-0">
          <TabsTrigger
            value="files"
            className="flex items-center gap-1.5 text-sm"
          >
            Files
            {files.isSuccess && (
              <span className="rounded-md bg-muted px-1.5 text-xs font-normal text-subtle-foreground tabular-nums">
                {files.data.length}
              </span>
            )}
          </TabsTrigger>
          <TabsTrigger
            value="suggested"
            className="flex items-center gap-1.5 text-sm"
          >
            Suggested
            {pending > 0 && (
              <span aria-hidden className="size-1.5 rounded-full bg-warning" />
            )}
            {suggestions.isSuccess && (
              <span className="rounded-md bg-muted px-1.5 text-xs font-normal text-subtle-foreground tabular-nums">
                {pending}
              </span>
            )}
          </TabsTrigger>
        </TabsList>
      </Tabs>
      {tab === "suggested" ? (
        <SuggestedFilesTab
          workspaceId={workspace.id}
          suggestions={suggestions}
          showSource={wide}
          canEdit={canEdit}
        />
      ) : files.isPending ? (
        <Loading className="p-0" />
      ) : files.isError ? (
        <ErrorText>Could not load the files: {files.error.message}</ErrorText>
      ) : files.data.length === 0 ? (
        <EmptyState>
          No files yet. Files of {ownerName} will be listed here.
        </EmptyState>
      ) : (
        <TableCard>
          <Table className="table-fixed">
            <TableHeader>
              <TableRow>
                <TableHead scope="col">Name</TableHead>
                {wide && (
                  <TableHead scope="col" className="w-36">
                    Source
                  </TableHead>
                )}
                <TableHead scope="col" className="w-32">
                  Origin
                </TableHead>
                <TableHead scope="col" className="w-24">
                  Type
                </TableHead>
                <TableHead scope="col" className="w-56">
                  Status
                </TableHead>
                <TableHead scope="col" className="w-24 text-right">
                  Size
                </TableHead>
                <TableHead scope="col" className="w-36">
                  Updated
                </TableHead>
                <TableHead scope="col" className="w-16">
                  <span className="sr-only">Actions</span>
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {files.data.map((file) => (
                <FileRow
                  key={file.id}
                  workspaceId={workspace.id}
                  showSource={wide}
                  file={file}
                  author={file.updated_by && authors.get(file.updated_by)}
                  canEdit={canEdit}
                  onEdit={() => setEditing(file.id)}
                />
              ))}
            </TableBody>
          </Table>
        </TableCard>
      )}
      <Dialog
        open={editedFile !== undefined}
        onOpenChange={(open) => !open && setEditing(null)}
      >
        <DialogContent className="w-full max-w-3xl">
          {editedFile && (
            <TextEditor
              key={editedFile.id}
              workspaceId={workspace.id}
              area={editedArea}
              file={editedFile}
              onClose={() => setEditing(null)}
            />
          )}
        </DialogContent>
      </Dialog>
      {canEdit ? (
        <Dialog open={uploading} onOpenChange={setUploading}>
          <DialogContent>
            <form
              className="flex flex-col gap-3.5"
              onSubmit={onSubmit}
              aria-label="Upload document"
            >
              <DialogHeader>
                <DialogTitle>Upload a document</DialogTitle>
                <DialogDescription>
                  PDF, DOCX, XLSX, Markdown, SQL, YAML, CSV, JSON, text or an
                  image, up to 25 MB. A file with the same name is replaced.
                </DialogDescription>
              </DialogHeader>
              <label className={labelClasses}>
                File
                <input
                  type="file"
                  name="file"
                  className="text-sm font-normal file:mr-2 file:h-8 file:rounded-md file:border file:border-border-strong file:bg-surface-raised file:px-3 file:font-medium file:text-foreground hover:file:bg-muted"
                  accept=".pdf,.docx,.xlsx,.md,.markdown,.txt,.sql,.yaml,.yml,.csv,.json,.png,.jpg,.jpeg,.gif,.webp"
                />
              </label>
              {upload.isError && <ErrorText>{upload.error.message}</ErrorText>}
              <DialogFooter>
                <Button
                  type="submit"
                  variant="primary"
                  disabled={upload.isPending}
                >
                  Upload
                </Button>
              </DialogFooter>
            </form>
          </DialogContent>
        </Dialog>
      ) : (
        <Hint>Only owners and editors can upload documents.</Hint>
      )}
    </section>
  );
}
