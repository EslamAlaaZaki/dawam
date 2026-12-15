"use client";

import { usePathname, useRouter, useSearchParams } from "next/navigation";

import { useDataWarehouse } from "../api/dataWarehouse";
import { useSourceSystems } from "../api/systems";
import { allows, useWorkspace } from "../api/workspaces";
import { findFolder, MANAGEMENT_FOLDERS, workspaceFolders, type Folder } from "./folders";

/**
 * A Workspace's folder tree and management pages share the `folder` URL parameter
 * so either can be linked and reloaded. Audit still requires the API's permission.
 */
export function useWorkspaceFolders(
  workspaceId: string,
  workspaceName: string,
) {
  const router = useRouter();
  const pathname = usePathname();
  const searchParams = useSearchParams();
  const warehouse = useDataWarehouse(workspaceId);
  const systems = useSourceSystems(workspaceId);
  const workspace = useWorkspace(workspaceId);

  const systemList = systems.data ?? [];
  const root: Folder = workspaceFolders(
    workspaceName,
    warehouse.data?.set_up ?? false,
    systemList,
  );
  const canAudit = workspace.data ? allows(workspace.data, "audit.view") : false;
  const management = MANAGEMENT_FOLDERS.filter(({ id }) => id !== "audit" || canAudit);
  const requested = searchParams.get("folder") ?? "";
  // Bookmarks and owner notifications open the sheet on the System page.
  const connectionFolder = /^(systems\/[^/]+)\/connection$/.exec(requested)?.[1];
  // The setup step becomes the Data Warehouse folder itself once it is done, so a
  // link (or the page right after saving) to it still lands in the Data Warehouse.
  // Staging's Model page was merged into its Mappings page: old links open that.
  const wanted =
    warehouse.data?.set_up && requested === "dw/setup"
      ? "dw"
      : requested === "dw/staging/model"
        ? "dw/staging/mappings"
        : connectionFolder ?? requested;
  const managementPage = management.find(({ id }) => id === wanted);
  const folder: Folder = managementPage
    ? { ...managementPage, children: [] }
    : (findFolder(root, wanted) ?? root);

  // A table the folder opens with (the Model page links to a Mappings page with one).
  const table = searchParams.get("table");
  // With a table, a column whose edit dialog opens, or `rename` for the table's own
  // (the Staging Checks page links to Mappings that way).
  const column = searchParams.get("column");
  const rename = searchParams.get("rename") === "1";

  function select(
    id: string,
    tableId?: string,
    open?: { column?: string; rename?: boolean; tab?: string },
  ) {
    const params = new URLSearchParams({
      folder: id,
      ...(open?.tab ? { tab: open.tab } : {}),
      ...(tableId ? { table: tableId } : {}),
      ...(tableId && open?.column ? { column: open.column } : {}),
      ...(tableId && open?.rename ? { rename: "1" } : {}),
    });
    router.push(id === "" ? pathname : `${pathname}?${params}`);
  }

  /** The Data Warehouse's KPIs with one open in its side panel, optionally in Edit links. */
  function openKpi(kpiId: string, links = false) {
    const params = new URLSearchParams({
      folder: "dw/kpis",
      kpi: kpiId,
      ...(links ? { links: "1" } : {}),
    });
    router.push(`${pathname}?${params}`);
  }

  /** The Data Warehouse's KPIs on their Link suggestions tab. */
  function openLinkSuggestions() {
    router.push(
      `${pathname}?${new URLSearchParams({ folder: "dw/kpis", tab: "link-suggestions" })}`,
    );
  }

  function closeConnection() {
    if (connectionFolder) {
      router.replace(`${pathname}?${new URLSearchParams({ folder: connectionFolder })}`);
    }
  }

  return {
    root,
    folder,
    management,
    managementPage,
    wanted,
    connectionFolder,
    closeConnection,
    table,
    column,
    rename,
    select,
    openKpi,
    openLinkSuggestions,
    warehouse,
    systems,
    systemList,
  };
}
