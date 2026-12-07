// Labels for a file's type, size and origin, shared by the Files and Suggested tabs.

/** Short labels for the MIME types the upload accepts; anything else falls back to its subtype. */
const TYPE_LABEL: Record<string, string> = {
  "application/pdf": "PDF",
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document":
    "DOCX",
  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "XLSX",
  "text/markdown": "MD",
  "application/sql": "SQL",
  "text/x-sql": "SQL",
  "application/x-yaml": "YAML",
  "application/yaml": "YAML",
  "text/yaml": "YAML",
  "text/csv": "CSV",
  "application/json": "JSON",
  "text/plain": "TXT",
  "image/png": "PNG",
  "image/jpeg": "JPG",
  "image/gif": "GIF",
  "image/webp": "WEBP",
};

export function typeLabel(mime: string): string {
  const known = TYPE_LABEL[mime];
  if (known) {
    return known;
  }
  const subtype = mime.split("/")[1] ?? mime;
  return (subtype.split("+")[0] ?? subtype).replace(/^x-/, "").toUpperCase();
}

export function formatSize(bytes: number): string {
  if (bytes < 1024) {
    return `${bytes} B`;
  }
  if (bytes < 1024 * 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`;
  }
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

export const ORIGIN: Record<
  string,
  { label: string; variant: "neutral" | "info" | "accent" }
> = {
  uploaded: { label: "Uploaded", variant: "neutral" },
  generated: { label: "Generated", variant: "info" },
  ai_generated: { label: "AI generated", variant: "accent" },
};

/** A file's origin as the Origin column names it (`kind` in the API). */
export function originLabel(kind: string): string {
  return ORIGIN[kind]?.label ?? kind;
}
