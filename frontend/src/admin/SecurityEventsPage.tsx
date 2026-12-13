"use client";

import { useState } from "react";

import {
  useSecurityEvents,
  type SecurityEvent,
  type SecurityEventFilters,
} from "../api/users";
import { FilterBar, type FilterDateRange } from "../components/FilterBar";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "../components/ui/table";
import { Loading } from "../shell/Loading";
import { isToday } from "../lib/relativeTime";
import { EmptyState, ErrorText, PageHead, TableCard } from "./parts";

/** The event types DAWAM records, for the filter. */
const EVENT_TYPES = [
  "login_succeeded",
  "login_failed",
  "account_locked",
  "user_registered",
  "user_created",
  "user_role_changed",
  "user_deactivated",
  "user_reactivated",
  "password_changed",
  "password_change_failed",
  "password_reset_requested",
  "password_reset",
  "password_reset_forced",
  "signed_out_everywhere",
  "registration_settings_changed",
  "document_ai_settings_changed",
  "smtp_settings_changed",
  "smtp_settings_removed",
  "workspace_deleted",
  "workspace_ownership_reassigned",
];
const EVENT_CHOICES = EVENT_TYPES.map((type) => ({ value: type, label: type }));

/** Badge color for an event type: problems red, successes green, everything else neutral. */
function eventVariant(type: string): "danger" | "success" | "neutral" {
  if (/failed|locked|deactivated|removed|deleted/.test(type)) return "danger";
  if (/succeeded|registered|created|reactivated/.test(type)) return "success";
  return "neutral";
}

/** Midnight at the start of a `YYYY-MM-DD` day in the admin's time zone, `days` later. */
function startOfDay(day: string, days = 0): string {
  const [year, month, date] = day.split("-").map(Number);
  return new Date(year!, month! - 1, date! + days).toISOString();
}

function dayLabel(iso: string): string {
  const today = new Date();
  if (isToday(iso, today.getTime())) return "Today";
  today.setDate(today.getDate() - 1);
  if (isToday(iso, today.getTime())) return "Yesterday";
  return new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short" });
}

/** The security-event log (story 23): sign-ins, role changes, deactivations, ... */
export function SecurityEventsPage() {
  const [eventType, setEventType] = useState("");
  const [search, setSearch] = useState("");
  const [date, setDate] = useState<FilterDateRange | null>(null);
  const actor = search.trim();
  const filters: SecurityEventFilters = {
    ...(eventType && { event_type: eventType }),
    ...(actor && { actor }),
    ...(date?.from && { since: startOfDay(date.from) }),
    ...(date?.to && { until: startOfDay(date.to, 1) }), // the whole of the "To" day
  };
  const events = useSecurityEvents(filters);
  const rows = events.data?.pages.flatMap((page) => page.items) ?? [];

  return (
    <section className="flex flex-col gap-4">
      <PageHead
        title="Security events"
        description="Sign-ins, role changes, deactivations and other security-relevant activity."
      />
      <FilterBar
        label="Filter security events"
        search={{ placeholder: "Actor email", value: search, onChange: setSearch }}
        filters={[{
          name: "Event",
          anyLabel: "Any event",
          choices: EVENT_CHOICES,
          value: eventType,
          onChange: setEventType,
          mono: true,
        }]}
        date={{ value: date, onChange: setDate }}
        onClear={() => {
          setEventType("");
          setSearch("");
          setDate(null);
        }}
      />
      {events.isPending ? (
        <Loading />
      ) : events.isError ? (
        <ErrorText>
          Could not load the security events: {events.error.message}
        </ErrorText>
      ) : (
        <>
          <TableCard>
            <Table aria-label="Security events" className="[&_th]:h-9 [&_td]:h-12 [&_td]:align-top [&_td]:py-2">
              <TableHeader>
                <TableRow>
                  <TableHead scope="col" className="w-3/20">When</TableHead>
                  <TableHead scope="col" className="w-1/5">Event</TableHead>
                  <TableHead scope="col" className="w-1/5">Actor</TableHead>
                  <TableHead scope="col" className="w-3/10">Details</TableHead>
                  <TableHead scope="col" className="w-3/20">IP address</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {rows.map((event) => <EventRow key={event.id} event={event} />)}
              </TableBody>
            </Table>
          </TableCard>
          {rows.length === 0 && <EmptyState>No events match.</EmptyState>}
          {(rows.length > 0 || events.hasNextPage) && (
            <div className="flex items-center justify-between gap-3">
              <p className="text-sm text-subtle-foreground tabular-nums">
                {rows.length.toLocaleString()} {rows.length === 1 ? "event" : "events"}{events.hasNextPage && " so far"}
              </p>
              {events.hasNextPage && (
                <Button
                  className="ms-auto"
                  variant="secondary"
                  onClick={() => void events.fetchNextPage()}
                  disabled={events.isFetchingNextPage}
                >
                  Load more
                </Button>
              )}
            </div>
          )}
        </>
      )}
    </section>
  );
}

function EventRow({ event }: { event: SecurityEvent }) {
  const details = Object.entries(event.metadata)
    .map(
      ([key, value]) =>
        `${key}: ${typeof value === "string" ? value : JSON.stringify(value)}`,
    )
    .join(" · ");
  const date = new Date(event.created_at);
  const timestamp = date.toLocaleString();
  return (
    <TableRow aria-label={`${event.event_type} at ${timestamp}`}>
      <TableCell>
        <time dateTime={event.created_at} title={timestamp}>
          <span className="block">{dayLabel(event.created_at)}</span>
          <span className="block text-xs text-subtle-foreground">
            {date.toLocaleTimeString("en-GB")}
          </span>
        </time>
      </TableCell>
      <TableCell>
        <Badge variant={eventVariant(event.event_type)} className="font-mono">
          {event.event_type}
        </Badge>
      </TableCell>
      <TableCell>{event.actor_email ?? event.actor_id ?? "—"}</TableCell>
      <TableCell
        mono
        className="text-xs whitespace-normal wrap-break-word text-muted-foreground"
      >
        {details}
      </TableCell>
      <TableCell mono className="text-xs text-muted-foreground">
        {event.ip ?? "—"}
      </TableCell>
    </TableRow>
  );
}
