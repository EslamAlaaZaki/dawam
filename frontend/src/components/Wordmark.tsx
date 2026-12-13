import { cn } from "../lib/utils";

/** DAWAM's mark (stacked D: four bars in the accent) and its name. */
export function Wordmark({ className }: { className?: string }) {
  return (
    <div
      className={cn(
        "flex items-center gap-2 text-sm font-semibold tracking-widest text-foreground",
        className,
      )}
    >
      <svg viewBox="0 0 24 24" fill="none" aria-hidden className="size-5">
        <rect x="2.5" y="2.5" width="12" height="3.8" rx="1.9" className="fill-primary" />
        <rect x="2.5" y="7.6" width="19" height="3.8" rx="1.9" opacity=".8" className="fill-primary" />
        <rect x="2.5" y="12.7" width="19" height="3.8" rx="1.9" opacity=".6" className="fill-primary" />
        <rect x="2.5" y="17.8" width="12" height="3.8" rx="1.9" opacity=".4" className="fill-primary" />
      </svg>
      <span>DAWAM</span>
    </div>
  );
}
