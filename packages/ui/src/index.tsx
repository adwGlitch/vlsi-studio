import * as React from "react";
import { AlertCircle, Loader2, X } from "lucide-react";

export function cn(...classes: Array<string | undefined | null | false>): string {
  return classes.filter(Boolean).join(" ");
}

export interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: "primary" | "secondary" | "ghost" | "danger";
  size?: "sm" | "md" | "lg";
  loading?: boolean;
}

export function Button({
  variant = "primary",
  size = "md",
  loading = false,
  className,
  disabled,
  children,
  ...props
}: ButtonProps) {
  const variants: Record<NonNullable<ButtonProps["variant"]>, string> = {
    primary:
      "bg-[#2563eb] text-white border border-[#3b82f6]/60 hover:bg-[#1d4ed8] focus-visible:ring-[#3b82f6]",
    secondary:
      "bg-[#141923] text-[#e5e7eb] border border-[#263042] hover:bg-[#1b2230] hover:border-[#37455f]",
    ghost: "bg-transparent text-[#9ca3af] border border-transparent hover:bg-[#141923] hover:text-[#f3f4f6]",
    danger:
      "bg-[#7f1d1d]/30 text-[#fca5a5] border border-[#991b1b]/60 hover:bg-[#991b1b]/45",
  };
  const sizes: Record<NonNullable<ButtonProps["size"]>, string> = {
    sm: "h-7 px-2.5 text-xs gap-1.5",
    md: "h-8 px-3 text-xs font-medium gap-1.5",
    lg: "h-10 px-4 text-sm font-medium gap-2",
  };
  return (
    <button
      disabled={disabled || loading}
      className={cn(
        "inline-flex items-center justify-center rounded-[4px] transition-colors cursor-pointer whitespace-nowrap",
        "focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-offset-0",
        "disabled:opacity-50 disabled:cursor-not-allowed",
        variants[variant],
        sizes[size],
        className,
      )}
      {...props}
    >
      {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
      {children}
    </button>
  );
}

export interface PanelProps extends React.HTMLAttributes<HTMLDivElement> {
  title?: string;
  subtitle?: string;
  actions?: React.ReactNode;
}

export function Panel({ title, subtitle, actions, className, children, ...props }: PanelProps) {
  return (
    <section
      className={cn(
        "rounded-[6px] border border-[#1e2430] bg-[#0f131a] text-[#e5e7eb]",
        className,
      )}
      {...props}
    >
      {title || actions ? (
        <header className="flex items-center justify-between gap-3 border-b border-[#1e2430] px-4 py-2.5">
          <div className="min-w-0">
            {title ? (
              <h2 className="text-xs font-semibold tracking-wide text-[#f3f4f6]">{title}</h2>
            ) : null}
            {subtitle ? (
              <p className="text-[11px] text-[#94a3b8] mt-0.5 truncate" title={subtitle}>
                {subtitle}
              </p>
            ) : null}
          </div>
          {actions ? <div className="flex items-center gap-2 shrink-0">{actions}</div> : null}
        </header>
      ) : null}
      <div className="p-4">{children}</div>
    </section>
  );
}

export type BadgeTone = "neutral" | "blue" | "green" | "amber" | "red" | "purple";

export function Badge({
  tone = "neutral",
  className,
  children,
}: {
  tone?: BadgeTone;
  className?: string;
  children: React.ReactNode;
}) {
  const tones: Record<BadgeTone, string> = {
    neutral: "bg-[#171c26] text-[#9ca3af] border-[#252d3c]",
    blue: "bg-[#172554]/60 text-[#93c5fd] border-[#1d4ed8]/60",
    green: "bg-[#052e16]/70 text-[#86efac] border-[#166534]/70",
    amber: "bg-[#451a03]/70 text-[#fcd34d] border-[#92400e]/70",
    red: "bg-[#450a0a]/70 text-[#fca5a5] border-[#991b1b]/70",
    purple: "bg-[#2e1065]/60 text-[#c4b5fd] border-[#5b21b6]/60",
  };
  return (
    <span
      className={cn(
        "inline-flex items-center gap-1 rounded-[3px] border px-1.5 py-0.5 font-mono text-[10px] font-medium uppercase tracking-wider",
        tones[tone],
        className,
      )}
    >
      {children}
    </span>
  );
}

export function StatusPill({ status }: { status: string }) {
  const upper = status.toUpperCase();
  let tone: BadgeTone = "neutral";
  if (["SUCCESS", "ONLINE", "SEALED", "READY", "OK"].includes(upper)) tone = "green";
  else if (["RUNNING", "CLAIMED", "BUSY"].includes(upper)) tone = "blue";
  else if (["QUEUED", "OPEN", "DEGRADED", "DRAINING"].includes(upper)) tone = "amber";
  else if (["FAILED", "TIMEOUT", "OFFLINE", "CANCELLED", "ERROR", "NOT_READY"].includes(upper)) tone = "red";
  return <Badge tone={tone}>{upper}</Badge>;
}

export function EmptyState({
  icon,
  title,
  description,
  action,
}: {
  icon?: React.ReactNode;
  title: string;
  description: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="flex flex-col items-center justify-center rounded-[6px] border border-dashed border-[#242c3c] bg-[#0b0e14] px-6 py-10 text-center">
      {icon ? <div className="mb-3 text-[#64748b]">{icon}</div> : null}
      <h3 className="text-sm font-medium text-[#e5e7eb]">{title}</h3>
      <p className="mt-1 max-w-md text-xs text-[#7c879b]">{description}</p>
      {action ? <div className="mt-4">{action}</div> : null}
    </div>
  );
}

export function LoadingState({ label = "Loading..." }: { label?: string }) {
  return (
    <div className="flex items-center justify-center gap-2 py-10 text-xs text-[#7c879b]">
      <Loader2 className="h-4 w-4 animate-spin text-[#3b82f6]" />
      <span>{label}</span>
    </div>
  );
}

export function ErrorBanner({
  message,
  onRetry,
}: {
  message: string;
  onRetry?: () => void;
}) {
  return (
    <div
      role="alert"
      className="flex items-center justify-between gap-3 rounded-[4px] border border-[#7f1d1d] bg-[#450a0a]/40 px-3 py-2 text-xs text-[#fca5a5]"
    >
      <div className="flex items-center gap-2 min-w-0">
        <AlertCircle className="h-3.5 w-3.5 shrink-0" />
        <span className="break-words">{message}</span>
      </div>
      {onRetry ? (
        <Button size="sm" variant="secondary" onClick={onRetry}>
          Retry
        </Button>
      ) : null}
    </div>
  );
}

export function Modal({
  open,
  title,
  description,
  onClose,
  children,
}: {
  open: boolean;
  title: string;
  description?: string;
  onClose: () => void;
  children: React.ReactNode;
}) {
  React.useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-[2px]"
      role="dialog"
      aria-modal="true"
      aria-label={title}
    >
      <div className="w-full max-w-lg rounded-[6px] border border-[#263042] bg-[#0f131a] shadow-2xl">
        <div className="flex items-start justify-between gap-4 border-b border-[#1e2430] px-5 py-3.5">
          <div>
            <h2 className="text-sm font-semibold text-[#f3f4f6]">{title}</h2>
            {description ? <p className="mt-0.5 text-xs text-[#7c879b]">{description}</p> : null}
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close modal"
            className="rounded p-1 text-[#7c879b] hover:bg-[#1a212e] hover:text-[#f3f4f6] cursor-pointer"
          >
            <X className="h-4 w-4" />
          </button>
        </div>
        <div className="p-5">{children}</div>
      </div>
    </div>
  );
}

export const Input = React.forwardRef<
  HTMLInputElement,
  React.InputHTMLAttributes<HTMLInputElement>
>(function Input({ className, ...props }, ref) {
  return (
    <input
      ref={ref}
      className={cn(
        "h-8 w-full rounded-[4px] border border-[#263042] bg-[#0a0d12] px-2.5 text-xs text-[#f3f4f6]",
        "placeholder:text-[#556074] focus:border-[#3b82f6] focus:outline-none focus:ring-1 focus:ring-[#3b82f6]/40",
        className,
      )}
      {...props}
    />
  );
});

export const Textarea = React.forwardRef<
  HTMLTextAreaElement,
  React.TextareaHTMLAttributes<HTMLTextAreaElement>
>(function Textarea({ className, ...props }, ref) {
  return (
    <textarea
      ref={ref}
      className={cn(
        "w-full rounded-[4px] border border-[#263042] bg-[#0a0d12] px-2.5 py-2 text-xs text-[#f3f4f6]",
        "placeholder:text-[#556074] focus:border-[#3b82f6] focus:outline-none focus:ring-1 focus:ring-[#3b82f6]/40",
        className,
      )}
      {...props}
    />
  );
});

export const Select = React.forwardRef<
  HTMLSelectElement,
  React.SelectHTMLAttributes<HTMLSelectElement>
>(function Select({ className, children, ...props }, ref) {
  const hasWidth = className ? /(?:^|\s)(?:[a-z]+:)?w-/.test(className) : false;
  return (
    <select
      ref={ref}
      className={cn(
        "h-8 rounded-[4px] border border-[#263042] bg-[#0a0d12] px-2.5 text-xs text-[#f3f4f6]",
        !hasWidth && "w-full",
        "focus:border-[#3b82f6] focus:outline-none focus:ring-1 focus:ring-[#3b82f6]/40",
        className,
      )}
      {...props}
    >
      {children}
    </select>
  );
});
