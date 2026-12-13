import { cn } from "../lib/utils";

/** Dal tile: the first letter of دوام in the accent */
export function Wordmark({ className }: { className?: string }) {
  return (
    <div
      className={cn(
        "flex items-center gap-2 text-sm font-semibold tracking-widest text-foreground",
        className,
      )}
    >
      <svg viewBox="0 0 24 24" fill="none" aria-hidden className="size-5">
        <rect x="1" y="1" width="22" height="22" rx="6" className="fill-primary" />
        <path
          d="M9 6.2C13.2 7.6 16.8 10.2 16.8 13.7 16.8 16.6 14.4 17.8 7.2 17.8"
          fill="none"
          strokeWidth="2.6"
          strokeLinecap="round"
          className="stroke-primary-foreground"
        />
      </svg>
      <span>DAWAM</span>
    </div>
  );
}
