/** The Workspace's folder tree (spec §1, story 29), the same for every member. */

export interface Folder {
  /** Path in the `folder` URL parameter, e.g. `dw/core/model`; "" is the Workspace. */
  id: string;
  label: string;
  children: Folder[];
  /** What to show when the folder has nothing to show yet. */
  empty?: string;
}

/** A Source System in the tree: what the folder needs of it. */
export interface SystemFolderInfo {
  id: string;
  name: string;
  code: string;
}

const SYSTEM_FOLDERS = [
  [
    "connection",
    "Connection",
    "How this system's metadata gets in will appear here.",
  ],
  [
    "source-schema",
    "Source schema",
    "The Source Schema will appear here once metadata is loaded.",
  ],
  [
    "er-diagram",
    "ER diagram",
    "The ER diagram will appear here once metadata is loaded.",
  ],
  [
    "profiling",
    "Profiling",
    "Profiles will appear here once the data has been profiled.",
  ],
  [
    "pii",
    "PII",
    "PII findings will appear here once the system has been scanned.",
  ],
  ["documents", "Documents", "Uploaded documents and links will appear here."],
  ["kpis", "KPIs", "KPIs based on this system will appear here."],
] as const;

function systemFolder(system: SystemFolderInfo): Folder {
  return {
    id: `systems/${system.id}`,
    label: system.name,
    empty: "",
    children: SYSTEM_FOLDERS.map(([slug, label, empty]) => ({
      id: `systems/${system.id}/${slug}`,
      label,
      children: [],
      empty,
    })),
  };
}

/**
 * The Data Warehouse's KPIs: first under it once it is set up (with its Checks page, the
 * fourth area of the Checks score), under Set up before.
 */
function kpisFolder(dwSetUp: boolean): Folder {
  return {
    id: "dw/kpis",
    label: "KPIs",
    children: dwSetUp
      ? [
          {
            id: "dw/kpis/checks",
            label: "Checks",
            children: [],
            empty: "The KPI checks will appear here once there are KPIs.",
          },
        ]
      : [],
    empty:
      "No KPIs yet. Business metrics for the Data Warehouse will be listed here.",
  };
}

const LAYER_FOLDERS = ["Model", "Mappings", "Checks"] as const;

/** Staging has no Model folder: its tables are generated and edited on Mappings. */
const STAGING_FOLDERS = ["Mappings", "Checks"] as const;

function layer(
  id: string,
  label: string,
  names: readonly string[] = LAYER_FOLDERS,
): Folder {
  return {
    id: `dw/${id}`,
    label,
    empty: `The ${label} Layer has no model, mappings or checks yet.`,
    children: names.map((name) => ({
      id: `dw/${id}/${name.toLowerCase()}`,
      label: name,
      children: [],
      empty: `The ${label} Layer's ${name.toLowerCase()} will appear here once it exists.`,
    })),
  };
}

/**
 * `dwSetUp`: whether the Data Warehouse has been set up (spec story 87). Until then its
 * folder holds only the setup step and KPIs. `systems` are the Workspace's Source Systems.
 * `canAudit`: the member may read the Audit page (owners only).
 */
export function workspaceFolders(
  workspaceName: string,
  dwSetUp: boolean,
  systems: readonly SystemFolderInfo[] = [],
  canAudit = false,
): Folder {
  return {
    id: "",
    label: workspaceName,
    empty: "",
    children: [
      {
        id: "systems",
        label: "Systems",
        children: systems.map(systemFolder),
        empty:
          "No Source Systems yet. Each Source System you add will get its own folder here.",
      },
      {
        id: "dw",
        label: "Data Warehouse",
        empty: "The Data Warehouse has nothing in it yet.",
        children: [
          ...(dwSetUp
            ? []
            : [
                {
                  id: "dw/setup",
                  label: "Set up Data Warehouse",
                  children: [],
                },
                kpisFolder(false),
              ]),
          ...(dwSetUp
            ? [
                kpisFolder(true),
                layer("staging", "Staging", STAGING_FOLDERS),
                layer("core", "Core"),
                layer("mart", "Mart"),
                {
                  id: "dw/ai-review",
                  label: "AI review",
                  children: [],
                  empty: "",
                },
                {
                  id: "dw/lineage",
                  label: "Lineage",
                  children: [],
                  empty:
                    "Lineage appears here once there is a DW Schema to trace.",
                },
                {
                  id: "dw/files",
                  label: "Documents",
                  children: [],
                  empty: "Every file of the Workspace appears here.",
                },
                {
                  id: "dw/ddl",
                  label: "DDL",
                  children: [],
                  empty: "",
                },
              ]
            : []),
        ],
      },
      {
        id: "document-index",
        label: "Document index",
        children: [],
        empty: "Indexing of uploaded documents will appear here.",
      },
      ...(canAudit
        ? [{ id: "audit", label: "Audit", children: [], empty: "" }]
        : []),
    ],
  };
}

export function findFolder(root: Folder, id: string): Folder | undefined {
  if (root.id === id) {
    return root;
  }
  for (const child of root.children) {
    const found = findFolder(child, id);
    if (found) {
      return found;
    }
  }
  return undefined;
}
