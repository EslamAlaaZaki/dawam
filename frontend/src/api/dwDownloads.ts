// The Data Warehouse's downloads that are plain GET routes (cookie session): the score report,
// the AI review report and the PII inventory as PDF, Markdown or Excel, and the documentation
// pack as a zip or one HTML file. Any member downloads them, also in an archived Workspace.

export type ReportFormat = "pdf" | "md" | "xlsx";
export type PackFormat = "zip" | "html";

const base = (workspaceId: string) => `/api/v1/workspaces/${workspaceId}`;

export function scoreReportUrl(workspaceId: string, format: ReportFormat) {
  return `${base(workspaceId)}/data-warehouse/score/report?format=${format}`;
}

/** The latest AI review; 404 until a review has run. */
export function aiReviewReportUrl(workspaceId: string, format: ReportFormat) {
  return `${base(workspaceId)}/data-warehouse/evaluations/report?format=${format}`;
}

export function piiInventoryUrl(workspaceId: string, format: ReportFormat) {
  return `${base(workspaceId)}/pii/inventory/export?format=${format}`;
}

export function documentationPackUrl(workspaceId: string, format: PackFormat) {
  return `${base(workspaceId)}/documentation-pack?format=${format}`;
}
