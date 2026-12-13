"use client";

import { Check, Plus, Search, X } from "lucide-react";
import { useEffect, useEffectEvent, useRef, useState, type ReactNode } from "react";

import { cn } from "../lib/utils";
import { Button } from "./ui/button";
import { Input } from "./ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "./ui/popover";

interface Choice {
  value: string;
  label: string;
  keywords?: string;
}

interface ChoiceFilter {
  name: string;
  anyLabel: string;
  choices: readonly Choice[];
  value: string;
  onChange: (value: string) => void;
  findPlaceholder?: string;
  mono?: boolean;
}

const PRESETS = { 1: "Today", 7: "Last 7 days", 30: "Last 30 days" } as const;
const QUICK_RANGES = [1, 7, 30] as const;

/** Local calendar dates. Each list converts them to its own API time bounds. */
export interface FilterDateRange {
  preset: (typeof QUICK_RANGES)[number] | "custom";
  from: string;
  to: string;
}

interface DateFilter {
  value: FilterDateRange | null;
  onChange: (value: FilterDateRange | null) => void;
}

interface SearchFilter {
  placeholder: string;
  value: string;
  onChange: (value: string) => void;
}

export function FilterBar({
  label,
  filters,
  search,
  date,
  onClear,
}: {
  label: string;
  filters: readonly ChoiceFilter[];
  search?: SearchFilter;
  date?: DateFilter;
  onClear: () => void;
}) {
  const value = search?.value ?? "";
  const [lastValue, setLastValue] = useState(value);
  const [draft, setDraft] = useState(value);
  if (lastValue !== value) {
    setLastValue(value);
    setDraft(value);
  }

  const commitSearch = useEffectEvent((text: string) => search?.onChange(text));
  useEffect(() => {
    if (draft === value) return;
    const timer = window.setTimeout(() => commitSearch(draft), 300);
    return () => window.clearTimeout(timer);
  }, [draft, value]);

  const hasFilters = Boolean(draft || value || date?.value || filters.some((filter) => filter.value));

  return (
    <div role="search" aria-label={label} className="flex flex-wrap items-center gap-2">
      {search && (
        <SearchInput
          className="w-65 max-w-full"
          placeholder={search.placeholder}
          value={draft}
          onChange={setDraft}
        />
      )}
      {filters.map((filter) => <ChoiceChip key={filter.name} {...filter} />)}
      {date && <DateChip {...date} />}
      {hasFilters && (
        <Button
          type="button"
          variant="ghost"
          className="px-2"
          onClick={() => {
            setDraft("");
            onClear();
          }}
        >
          Clear filters
        </Button>
      )}
    </div>
  );
}

function SearchInput({
  placeholder,
  value,
  onChange,
  className,
  inputClassName,
}: {
  placeholder: string;
  value: string;
  onChange: (value: string) => void;
  className?: string;
  inputClassName?: string;
}) {
  return (
    <div className={cn("relative", className)}>
      <Search aria-hidden className="pointer-events-none absolute start-2.5 top-2 size-4 text-subtle-foreground" />
      <Input
        type="search"
        aria-label={placeholder}
        placeholder={placeholder}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        className={cn("h-8 ps-8", inputClassName)}
      />
    </div>
  );
}

function FilterChip({
  name,
  value,
  mono,
  onClear,
  children,
  date,
}: {
  name: string;
  value: string;
  mono?: boolean;
  onClear: () => void;
  children: (close: () => void) => ReactNode;
  date?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <div className={cn("flex min-w-0 max-w-full items-center rounded-md", value && "h-8 border border-border-strong")}>
        <PopoverTrigger asChild>
          <Button
            ref={trigger}
            type="button"
            variant="ghost"
            className={cn(
              "min-w-0 shrink px-2.5 font-normal aria-expanded:bg-muted",
              value ? "h-full pe-1.5" : "border-border-strong border-dashed",
            )}
          >
            {!value && <Plus aria-hidden />}
            {name}
            {value && (
              <>
                <span aria-hidden className="h-3 border-s border-border-strong" />
                <span className={cn("truncate font-medium text-foreground", mono && "font-mono")} title={value}>
                  {value}
                </span>
              </>
            )}
          </Button>
        </PopoverTrigger>
        {value && (
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="h-full w-6 text-subtle-foreground"
            aria-label={`Clear ${name}`}
            onClick={() => {
              setOpen(false);
              onClear();
              trigger.current?.focus();
            }}
          >
            <X aria-hidden />
          </Button>
        )}
      </div>
      <PopoverContent
        align="start"
        aria-label={name}
        className={cn("w-65 rounded-pill p-1", date && "w-75")}
      >
        {open && children(() => setOpen(false))}
      </PopoverContent>
    </Popover>
  );
}

function ChoiceChip({ name, anyLabel, choices, value, onChange, findPlaceholder, mono }: ChoiceFilter) {
  return (
    <FilterChip
      name={name}
      value={choices.find((choice) => choice.value === value)?.label ?? value}
      mono={mono}
      onClear={() => onChange("")}
    >
      {(close) => (
        <ChoicePicker
          anyLabel={anyLabel}
          choices={choices}
          value={value}
          findPlaceholder={findPlaceholder}
          mono={mono}
          onChange={(next) => {
            onChange(next);
            close();
          }}
        />
      )}
    </FilterChip>
  );
}

function ChoicePicker({
  anyLabel, choices, value, findPlaceholder, mono, onChange,
}: Omit<ChoiceFilter, "name">) {
  const [find, setFind] = useState("");
  const query = find.trim().toLowerCase();
  const visibleChoices = choices.filter(({ label, keywords }) =>
    label.toLowerCase().includes(query) || keywords?.toLowerCase().includes(query),
  );

  return (
    <>
      {findPlaceholder && (
        <SearchInput
          className="mb-1"
          inputClassName="rounded-b-none border-x-0 border-t-0 border-b-border"
          placeholder={findPlaceholder}
          value={find}
          onChange={setFind}
        />
      )}
      <div className="max-h-64 overflow-y-auto">
        <PickerOption selected={!value} onSelect={() => onChange("")}>
          {anyLabel}
        </PickerOption>
        {visibleChoices.map((choice) => (
          <PickerOption
            key={choice.value}
            selected={value === choice.value}
            onSelect={() => onChange(choice.value)}
          >
            <span className={cn("truncate", mono && "font-mono")} title={choice.label}>
              {choice.label}
            </span>
          </PickerOption>
        ))}
        {query && visibleChoices.length === 0 && (
          <p className="px-2 py-1 text-sm text-muted-foreground">No matches</p>
        )}
      </div>
    </>
  );
}

function PickerOption({
  selected,
  onSelect,
  children,
}: {
  selected: boolean;
  onSelect: () => void;
  children: ReactNode;
}) {
  return (
    <Button
      type="button"
      variant="ghost"
      aria-pressed={selected}
      className="w-full justify-start gap-2 px-2 font-normal text-foreground aria-pressed:bg-muted focus-visible:-outline-offset-2"
      onClick={onSelect}
    >
      {selected ? <Check aria-hidden className="text-primary" /> : <span aria-hidden className="size-4 shrink-0" />}
      {children}
    </Button>
  );
}

function localDate(date: Date): string {
  const month = String(date.getMonth() + 1).padStart(2, "0");
  const day = String(date.getDate()).padStart(2, "0");
  return `${date.getFullYear()}-${month}-${day}`;
}

function dateLabel(range: FilterDateRange | null): string {
  if (!range) return "";
  if (range.preset !== "custom") return PRESETS[range.preset];
  const short = (day: string) => new Date(`${day}T00:00:00`).toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
  });
  if (!range.from) return `Through ${short(range.to)}`;
  if (!range.to) return `From ${short(range.from)}`;
  return `${short(range.from)} – ${short(range.to)}`;
}

function DateChip({ value, onChange }: DateFilter) {
  return (
    <FilterChip name="Date" value={dateLabel(value)} onClear={() => onChange(null)} date>
      {(close) => (
        <DatePicker
          value={value}
          onChange={(next) => {
            onChange(next);
            close();
          }}
        />
      )}
    </FilterChip>
  );
}

function DatePicker({ value, onChange }: DateFilter) {
  const [from, setFrom] = useState(value?.from ?? "");
  const [to, setTo] = useState(value?.to ?? "");

  function choose(preset: (typeof QUICK_RANGES)[number]) {
    const last = new Date();
    const first = new Date(last);
    first.setDate(last.getDate() - (preset - 1));
    onChange({ preset, from: localDate(first), to: localDate(last) });
  }

  return (
    <>
      <PickerOption selected={!value} onSelect={() => onChange(null)}>Any time</PickerOption>
      {QUICK_RANGES.map((preset) => (
        <PickerOption key={preset} selected={value?.preset === preset} onSelect={() => choose(preset)}>
          {PRESETS[preset]}
        </PickerOption>
      ))}
      <form
        className="-mx-1 mt-1 flex flex-col gap-2 border-t border-border p-3"
        onSubmit={(event) => {
          event.preventDefault();
          onChange(from || to ? { preset: "custom", from, to } : null);
        }}
      >
        <p className="text-xs font-medium text-muted-foreground">Custom range</p>
        <div className="grid grid-cols-2 gap-2">
          <label className="flex min-w-0 flex-col gap-1 text-xs text-muted-foreground">
            From
            <Input type="date" className="h-8 px-1.5 text-sm" value={from} onChange={(event) => setFrom(event.target.value)} />
          </label>
          <label className="flex min-w-0 flex-col gap-1 text-xs text-muted-foreground">
            To
            <Input type="date" className="h-8 px-1.5 text-sm" value={to} onChange={(event) => setTo(event.target.value)} />
          </label>
        </div>
        <Button type="submit" size="sm" className="self-end text-sm">Apply range</Button>
      </form>
    </>
  );
}
