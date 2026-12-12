"use client";

import { ChevronDown, Download, FileText } from "lucide-react";

import { useAiReviews } from "../api/aiReview";
import {
  aiReviewReportUrl,
  documentationPackUrl,
  piiInventoryUrl,
  scoreReportUrl,
  type ReportFormat,
} from "../api/dwDownloads";
import { Button } from "../components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "../components/ui/dropdown-menu";

const REPORT_FORMATS: { format: ReportFormat; label: string }[] = [
  { format: "pdf", label: "Download as PDF" },
  { format: "md", label: "Download as Markdown" },
  { format: "xlsx", label: "Download as Excel" },
];

/**
 * The "Download" menu on the Data Warehouse overview: one group per export, in one column.
 * Each item is a plain link to its GET route. The AI review report's items are disabled, with a
 * line under the group name, until a review has run.
 */
export function DwDownloadMenu({ workspaceId }: { workspaceId: string }) {
  const reviews = useAiReviews(workspaceId);
  const noReview = reviews.data?.items.length === 0;

  const groups: {
    name: string;
    help?: string;
    items: { label: string; href: string }[];
  }[] = [
    {
      name: "Score report",
      items: REPORT_FORMATS.map(({ format, label }) => ({
        label,
        href: scoreReportUrl(workspaceId, format),
      })),
    },
    {
      name: "AI review report",
      help: noReview ? "No AI review yet." : undefined,
      items: REPORT_FORMATS.map(({ format, label }) => ({
        label,
        href: aiReviewReportUrl(workspaceId, format),
      })),
    },
    {
      name: "PII inventory",
      items: REPORT_FORMATS.map(({ format, label }) => ({
        label,
        href: piiInventoryUrl(workspaceId, format),
      })),
    },
    {
      name: "Documentation pack",
      items: [
        {
          label: "Download as zip",
          href: documentationPackUrl(workspaceId, "zip"),
        },
        {
          label: "Download as HTML",
          href: documentationPackUrl(workspaceId, "html"),
        },
      ],
    },
  ];

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button type="button" variant="secondary">
          <Download aria-hidden />
          Download
          <ChevronDown aria-hidden className="text-subtle-foreground" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" className="w-70">
        {groups.map((group, index) => (
          <DropdownMenuGroup key={group.name} aria-label={group.name}>
            {index > 0 && <DropdownMenuSeparator />}
            <DropdownMenuLabel>{group.name}</DropdownMenuLabel>
            {group.help && (
              <p className="px-2 pb-1 text-xs text-subtle-foreground">
                {group.help}
              </p>
            )}
            {group.items.map((item) =>
              group.help ? (
                <DropdownMenuItem key={item.label} disabled>
                  <FileText aria-hidden />
                  {item.label}
                </DropdownMenuItem>
              ) : (
                <DropdownMenuItem key={item.label} asChild>
                  <a href={item.href} download>
                    <FileText aria-hidden />
                    {item.label}
                  </a>
                </DropdownMenuItem>
              ),
            )}
          </DropdownMenuGroup>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
