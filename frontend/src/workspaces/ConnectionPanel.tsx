"use client";

import {
  CircleCheck,
  CircleX,
  FileSpreadsheet,
  Lock,
  Pencil,
  Plug,
  Plus,
  TriangleAlert,
  X,
} from "lucide-react";
import {
  useState,
  type FormEvent,
  type KeyboardEvent,
  type MouseEvent,
  type ReactNode,
} from "react";

import {
  type useConnection,
  useSaveConnection,
  useTestConnection,
  type Connection,
  type ConnectionRequest,
} from "../api/connections";
import type { SourceSystem } from "../api/systems";
import { allows, type Workspace } from "../api/workspaces";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import {
  Sheet, SheetClose, SheetContent, SheetDescription, SheetTitle,
} from "../components/ui/sheet";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "../components/ui/tabs";
import { toast } from "../components/ui/sonner";
import { cn } from "../lib/utils";
import { SchemaImportPanel } from "./SchemaImportPanel";
import {
  Callout,
  ErrorText,
  Hint,
  NativeSelect,
  labelClasses,
  monoClasses,
} from "./parts";
import { Section } from "./summaryParts";
import { Loading } from "../shell/Loading";

function parseSchemas(text: string): string[] {
  return text
    .split(/[,\n]/)
    .map((name) => name.trim())
    .filter(Boolean);
}

type Tab = "connection" | "import";
const TAB_KEY = "dawam.connection-tab";

// Browser storage can be missing or blocked: the tab is then simply not remembered.
function lastTab(): Tab {
  try {
    return localStorage.getItem(TAB_KEY) === "import" ? "import" : "connection";
  } catch {
    return "connection";
  }
}

function rememberTab(tab: Tab) {
  try {
    localStorage.setItem(TAB_KEY, tab);
  } catch {
    // Not remembered.
  }
}

type Engine = Connection["engine"];

const ENGINES: Record<Engine, { label: string; port: number; schema: string }> =
  {
    postgresql: { label: "PostgreSQL", port: 5432, schema: "public" },
    sqlserver: { label: "SQL Server", port: 1433, schema: "dbo" },
    // A MySQL schema is a database: the owner names it.
    mysql: { label: "MySQL / MariaDB", port: 3306, schema: "" },
    // An Oracle schema is a user name, as Oracle stores it (usually upper case): the owner names it.
    oracle: { label: "Oracle", port: 1521, schema: "" },
  };

/** Shows the active method and, for members who can view it, the saved live settings. */
export function ConnectionRow({
  method,
  saved,
  onOpen,
}: {
  method: Tab | null;
  saved: Connection | null | undefined;
  onOpen?: (event: MouseEvent<HTMLButtonElement>) => void;
}) {
  return (
    <Section id="connection-title" title="Connection">
      <div className={cn(
        "grid grid-cols-[2.25rem_minmax(0,1fr)] items-center gap-3 rounded-pill border bg-surface-raised px-4 py-3.5 sm:grid-cols-[2.25rem_minmax(0,1fr)_auto]",
        method ? "border-border" : "border-dashed border-border-strong",
      )}>
        <span className="grid size-9 place-items-center rounded-lg bg-muted text-muted-foreground">
          <Plug aria-hidden className="size-4" />
        </span>
        <div className="flex min-w-0 flex-col gap-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-medium">
              {method === "connection" ? "Live connection" : method === "import" ? "Import from template" : "No connection"}
            </span>
            {method === "connection" ? (
              <Badge variant="success" dot>Connected</Badge>
            ) : method === "import" ? (
              <Badge variant="warning" dot>Schema Import</Badge>
            ) : (
              <Badge dot>Not set up</Badge>
            )}
          </div>
          {saved && (
            <div className="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-sm text-muted-foreground">
              <span className={cn(monoClasses, "min-w-0 truncate text-foreground")} title={`${saved.host}:${saved.port}/${saved.database}`}>
                {ENGINES[saved.engine].label} · {saved.host}:{saved.port}/{saved.database}
              </span>
              <span className="min-w-0 truncate" title={saved.username}>
                user <span className={cn(monoClasses, "text-foreground")}>{saved.username}</span>
              </span>
              {saved.allowed_schemas.length > 0 && (
                <span className="inline-flex min-w-0 flex-wrap items-center gap-1.5">
                  schemas
                  {saved.allowed_schemas.map((name) => (
                    <span key={name} title={name} className={cn(monoClasses, "max-w-full truncate rounded-md bg-muted px-2 py-0.5")}>
                      {name}
                    </span>
                  ))}
                </span>
              )}
            </div>
          )}
          {!method && (
            <p className="text-sm text-muted-foreground">
              Connect to the database, or import its schema from a template.
            </p>
          )}
        </div>
        {onOpen && (
          <Button
            type="button"
            variant={method ? "secondary" : "primary"}
            className="col-start-2 justify-self-start sm:col-start-auto sm:justify-self-end"
            aria-haspopup="dialog"
            onClick={onOpen}
          >
            {method ? <><Pencil aria-hidden /> Edit connection</> : <><Plug aria-hidden /> Set up connection</>}
          </Button>
        )}
      </div>
    </Section>
  );
}

const footerClasses = "flex shrink-0 flex-wrap items-center gap-2 border-t border-border bg-surface px-6 py-3";
const tabClasses = "inline-flex h-9 items-center gap-2 px-0.5 py-0 [&_svg]:size-4";

/**
 * The Source System's live connection and Schema Import share a sheet. Both tabs stay
 * mounted so an unsaved form or selected template survives switching methods.
 */
export function ConnectionPanel({
  workspace,
  system,
  connection,
  hasConnection,
  method,
  open,
  onClose,
  restoreFocus,
}: {
  workspace: Workspace;
  system: SourceSystem;
  connection: ReturnType<typeof useConnection>;
  hasConnection: boolean | undefined;
  method: Tab | null;
  open: boolean;
  onClose: () => void;
  restoreFocus: () => void;
}) {
  const canImport = allows(workspace, "source_system.extract");
  const [stored, setStored] = useState<Tab>(lastTab);
  const tab = stored === "import" && canImport ? "import" : "connection";

  function choose(next: string) {
    const selected = next === "import" ? "import" : "connection";
    setStored(selected);
    rememberTab(selected);
  }

  return (
    <Sheet open={open} onOpenChange={(next) => { if (!next) onClose(); }}>
      <SheetContent
        side="right"
        className="max-w-150 overflow-hidden bg-background"
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          restoreFocus();
        }}
      >
        <header className="flex shrink-0 items-start gap-3 px-6 pt-5 pb-4">
          <div className="min-w-0 flex-1">
            <SheetTitle className="text-lg font-semibold">Connection</SheetTitle>
            <SheetDescription className="mt-0.5 text-muted-foreground">
              How DAWAM gets <span className="text-foreground">{system.name}</span>&apos;s metadata.
            </SheetDescription>
          </div>
          <SheetClose asChild>
            <Button type="button" variant="ghost" size="icon" aria-label="Close">
              <X aria-hidden />
            </Button>
          </SheetClose>
        </header>
        <Tabs value={tab} onValueChange={choose} className="min-h-0 flex-1">
          <TabsList aria-label="Connection methods" className="shrink-0 gap-5 px-6">
            <TabsTrigger value="connection" className={tabClasses}>
              <Plug aria-hidden /> Live connection
              {method === "connection" && <InUseDot />}
            </TabsTrigger>
            {canImport && (
              <TabsTrigger value="import" className={tabClasses}>
                <FileSpreadsheet aria-hidden /> Import from template
                {method === "import" && <InUseDot />}
              </TabsTrigger>
            )}
          </TabsList>
          <TabsContent value="connection" forceMount hidden={tab !== "connection"} className="flex min-h-0 flex-1 flex-col data-[state=inactive]:hidden">
            <ConnectionSection workspace={workspace} system={system} connection={connection} />
          </TabsContent>
          {canImport && (
            <TabsContent value="import" forceMount hidden={tab !== "import"} className="flex min-h-0 flex-1 flex-col data-[state=inactive]:hidden">
              <div className="flex min-h-0 flex-1 flex-col gap-5 overflow-y-auto px-6 py-5">
                <Hint>
                  For databases DAWAM can&apos;t reach: run our queries, fill the template, upload it. DAWAM reads nothing from the database.
                </Hint>
                <SchemaImportPanel
                  workspace={workspace}
                  system={system}
                  sourceEngine={allows(workspace, "connection.view") ? connection.data?.engine : undefined}
                  hasConnection={hasConnection}
                />
              </div>
              <footer className={cn(footerClasses, "justify-end")}>
                <SheetClose asChild>
                  <Button type="button">Close</Button>
                </SheetClose>
              </footer>
            </TabsContent>
          )}
        </Tabs>
      </SheetContent>
    </Sheet>
  );
}

function InUseDot() {
  return (
    <span title="In use" className="inline-flex">
      <span aria-hidden className="size-1.5 rounded-full bg-success" />
      <span className="sr-only">In use</span>
    </span>
  );
}

function ConnectionSection({
  workspace,
  system,
  connection,
}: {
  workspace: Workspace;
  system: SourceSystem;
  connection: ReturnType<typeof useConnection>;
}) {
  const canView = allows(workspace, "connection.view");
  const canManage = allows(workspace, "connection.manage");

  if (!canView) {
    return (
      <div className="overflow-y-auto px-6 py-5">
        <Callout icon={<Lock aria-hidden />}>
          <Hint>
            Only owners can see or change a Source System&apos;s Connection.
          </Hint>
        </Callout>
      </div>
    );
  }
  if (connection.isPending) {
    return (
      <Loading label="Loading the Connection…" className="px-6 py-5" />
    );
  }
  if (connection.isError) {
    return (
      <div className="overflow-y-auto px-6 py-5">
        <ErrorText>
          Could not load the Connection: {connection.error.message}
        </ErrorText>
      </div>
    );
  }
  return (
    <ConnectionForm
      // Stable across the first save, so the form keeps its state.
      key={system.id}
      workspaceId={workspace.id}
      systemId={system.id}
      saved={connection.data}
      readOnly={!canManage}
    />
  );
}

function ConnectionForm({
  workspaceId,
  systemId,
  saved,
  readOnly,
}: {
  workspaceId: string;
  systemId: string;
  saved: Connection | null;
  readOnly: boolean;
}) {
  const save = useSaveConnection(workspaceId, systemId);
  const test = useTestConnection(workspaceId, systemId);
  const [engine, setEngine] = useState<Engine>(saved?.engine ?? "postgresql");
  const [port, setPort] = useState(String(saved?.port ?? ENGINES[engine].port));
  const [schemas, setSchemas] = useState<string[]>(
    saved?.allowed_schemas ?? parseSchemas(ENGINES[engine].schema),
  );
  // A schema typed but not yet added with Enter or a comma.
  const [draft, setDraft] = useState("");

  // Switching engine moves the port and schema that are still the previous engine's default.
  function chooseEngine(next: Engine) {
    const previous = ENGINES[engine];
    if (port === String(previous.port)) setPort(String(ENGINES[next].port));
    if (schemas.join(", ") === previous.schema) {
      setSchemas(parseSchemas(ENGINES[next].schema));
    }
    setEngine(next);
  }

  function addSchemas(text: string) {
    const added = parseSchemas(text).filter((name) => !schemas.includes(name));
    if (added.length > 0) setSchemas([...schemas, ...new Set(added)]);
  }

  function onDraftKey(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key === "Enter" || event.key === ",") {
      event.preventDefault();
      addSchemas(draft);
      setDraft("");
    } else if (event.key === "Backspace" && !draft && schemas.length > 0) {
      setSchemas(schemas.slice(0, -1));
    }
  }

  function read(form: HTMLFormElement): ConnectionRequest {
    const data = new FormData(form);
    const get = (name: string) => String(data.get(name) ?? "");
    const password = get("password");
    return {
      engine,
      host: get("host").trim(),
      port: Number(get("port")) || ENGINES[engine].port,
      database: get("database").trim(),
      username: get("username").trim(),
      // Left blank, the stored password is kept (and used for a test).
      ...(password ? { password } : {}),
      options: saved?.options ?? {},
      allowed_schemas: [...new Set([...schemas, ...parseSchemas(draft)])],
    };
  }

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    save.mutate(read(form), {
      // The saved password is never shown again: do not keep the typed one either.
      onSuccess: () => {
        toast.success("Connection saved.");
        (form.elements.namedItem("password") as HTMLInputElement).value = "";
      },
    });
  }

  const result = test.data;
  const writeWarning =
    (result?.ok ? result.can_write : undefined) ??
    (test.data ? undefined : saved?.can_write);
  const notAllowed = result?.ok
    ? result.available_schemas.filter((name) => !schemas.includes(name))
    : [];

  return (
    <form
      className="flex min-h-0 flex-1 flex-col"
      onSubmit={onSubmit}
      aria-label="Connection"
    >
      <div className="min-h-0 flex-1 overflow-y-auto px-6 py-5">
        {readOnly && (
          <Callout icon={<Lock aria-hidden />} role="status">
            This Workspace is archived: its Connection is read-only.
          </Callout>
        )}
        <Hint className={cn("mb-5", readOnly && "mt-4")}>
          DAWAM reads the database directly. Give it a read-only user: DAWAM never writes.
        </Hint>
        <fieldset
          disabled={readOnly}
          className="m-0 min-w-0 border-0 p-0"
        >
          <FormGroup title="Server">
            <label className={cn(labelClasses, "max-w-60")}>
              Engine
              <NativeSelect
                name="engine"
                value={engine}
                onChange={(event) => chooseEngine(event.target.value as Engine)}
              >
                {(Object.keys(ENGINES) as Engine[]).map((key) => (
                  <option key={key} value={key}>
                    {ENGINES[key].label}
                  </option>
                ))}
              </NativeSelect>
            </label>
            <div className="grid grid-cols-[minmax(0,1fr)_7.5rem] gap-3">
              <label className={labelClasses}>
                Host
                <Input
                  name="host"
                  required
                  maxLength={253}
                  defaultValue={saved?.host}
                  className={monoClasses}
                />
              </label>
              <label className={labelClasses}>
                Port
                <Input
                  name="port"
                  className={monoClasses}
                  type="number"
                  min={1}
                  max={65535}
                  required
                  value={port}
                  onChange={(event) => setPort(event.target.value)}
                />
              </label>
            </div>
            <label className={labelClasses}>
              Database
              <Input
                name="database"
                required
                maxLength={128}
                defaultValue={saved?.database}
                className={monoClasses}
              />
            </label>
          </FormGroup>
          <FormGroup title="Credentials">
            <div className="grid grid-cols-2 gap-3">
              <label className={labelClasses}>
                Username
                <Input
                  name="username"
                  required
                  maxLength={128}
                  autoComplete="off"
                  defaultValue={saved?.username}
                  className={monoClasses}
                />
              </label>
              <div className="flex min-w-0 flex-col gap-1.5">
                <label className={labelClasses}>
                  Password
                  <Input
                    name="password"
                    type="password"
                    autoComplete="new-password"
                    placeholder={
                      saved?.has_password ? "Saved. Leave blank to keep it." : ""
                    }
                    aria-describedby={saved?.has_password ? "password-hint" : undefined}
                  />
                </label>
                {saved?.has_password && (
                  <p
                    id="password-hint"
                    className="text-xs text-subtle-foreground"
                  >
                    Change the host, port, database or user and enter it again.
                  </p>
                )}
              </div>
            </div>
          </FormGroup>
          <FormGroup title="Allowed schemas" id="allowed-schemas-label">
            <div
              role="group"
              aria-labelledby="allowed-schemas-label"
              aria-describedby="allowed-schemas-hint"
              className="flex min-h-9 flex-wrap items-center gap-1.5 rounded-md border border-control-edge bg-background px-1.5 py-1 focus-within:border-primary"
            >
              {schemas.map((name) => (
                <span
                  key={name}
                  className={cn(monoClasses, "inline-flex h-6 items-center gap-1 rounded-md bg-muted pe-1 ps-2")}
                >
                  {name}
                  <button
                    type="button"
                    aria-label={`Remove ${name}`}
                    onClick={() =>
                      setSchemas(schemas.filter((other) => other !== name))
                    }
                    className="grid size-4.5 cursor-pointer place-items-center rounded-sm text-subtle-foreground hover:bg-border hover:text-foreground disabled:cursor-not-allowed [&_svg]:size-3"
                  >
                    <X aria-hidden />
                  </button>
                </span>
              ))}
              <input
                value={draft}
                onChange={(event) => setDraft(event.target.value)}
                onKeyDown={onDraftKey}
                onBlur={() => {
                  addSchemas(draft);
                  setDraft("");
                }}
                placeholder="Add a schema, press Enter"
                aria-label="Add a Database Schema"
                className={cn(monoClasses, "h-6 min-w-32 flex-1 bg-transparent outline-none placeholder:text-subtle-foreground disabled:cursor-not-allowed")}
              />
            </div>
            <p
              id="allowed-schemas-hint"
              className="text-xs text-subtle-foreground"
            >
              Nothing outside this list is ever read.
            </p>
          </FormGroup>
        </fieldset>

        {(result || test.isError || writeWarning === true) && (
          <section aria-labelledby="connection-test-title" className="overflow-hidden rounded-pill border border-border">
            <h4 id="connection-test-title" className="bg-surface px-3.5 py-2.5 text-xs font-medium text-muted-foreground">
              Test result
            </h4>
            {test.isError && (
              <TestFinding icon={CircleX} tone="danger" role="alert">
                Connection failed: {test.error.message}
              </TestFinding>
            )}
            {result && !result.ok && (
              <TestFinding icon={CircleX} tone="danger" role="alert">
                Connection failed: {result.error}
              </TestFinding>
            )}
            {result?.ok && (
              <TestFinding icon={CircleCheck} tone="success" role="status">
                <span className="font-medium">
                  Connection works ({ENGINES[engine].label} {result.server_version})
                </span>
                {notAllowed.length > 0 ? (
                  <div className="flex flex-wrap items-center gap-1.5 text-sm text-muted-foreground">
                    <span>Also on the server:</span>
                    {notAllowed.map((name) => (
                      <Button
                        key={name}
                        type="button"
                        variant="ghost"
                        disabled={readOnly}
                        aria-label={`Allow ${name}`}
                        onClick={() => setSchemas([...schemas, name])}
                        className={cn(monoClasses, "h-6 gap-1 border-dashed border-border-strong px-2 hover:border-primary hover:text-primary [&_svg]:size-3")}
                      >
                        <Plus aria-hidden />
                        {name}
                      </Button>
                    ))}
                  </div>
                ) : (
                  <span className="text-sm text-muted-foreground">All schemas found on the server are allowed.</span>
                )}
              </TestFinding>
            )}
            {result?.ok && result.missing_schemas.length > 0 && (
              <TestFinding icon={CircleX} tone="danger" role="alert">
                <span>Not found on the server: <span className={monoClasses}>{result.missing_schemas.join(", ")}</span></span>
              </TestFinding>
            )}
            {writeWarning === true && (
              <TestFinding icon={TriangleAlert} tone="warning" role="status">
                This user can write to the source. DAWAM only reads: use a read-only user.
              </TestFinding>
            )}
          </section>
        )}
        {save.isError && <ErrorText>{save.error.message}</ErrorText>}
      </div>
      {!readOnly && (
        <footer className={footerClasses}>
          <Button
            type="button"
            disabled={test.isPending}
            onClick={(event) => {
              const form = event.currentTarget.form;
              if (form?.reportValidity()) {
                test.mutate(read(form));
              }
            }}
          >
            <Plug aria-hidden />
            Test connection
          </Button>
          <SheetClose asChild>
            <Button type="button" className="ms-auto">Cancel</Button>
          </SheetClose>
          <Button type="submit" variant="primary" disabled={save.isPending}>
            Save connection
          </Button>
        </footer>
      )}
    </form>
  );
}

function FormGroup({ title, id, children }: { title: string; id?: string; children: ReactNode }) {
  return (
    <div className="flex flex-col gap-3 border-t border-border py-5">
      <h4 id={id} className="text-base font-semibold">{title}</h4>
      {children}
    </div>
  );
}

function TestFinding({
  icon: Icon,
  tone,
  role,
  children,
}: {
  icon: typeof CircleCheck;
  tone: "success" | "danger" | "warning";
  role: "status" | "alert";
  children: ReactNode;
}) {
  return (
    <div role={role} className={cn(
      "flex items-start gap-2.5 border-t border-border px-3.5 py-2.5",
      tone === "warning" && "bg-warning-subtle",
      tone === "danger" && "text-danger-strong",
    )}>
      <Icon aria-hidden className={cn(
        "mt-0.5 size-4 shrink-0",
        tone === "success" ? "text-success-strong" : tone === "warning" ? "text-warning-strong" : "text-danger-strong",
      )} />
      <div className="flex min-w-0 flex-col gap-1.5 break-words">{children}</div>
    </div>
  );
}
