import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import { ChevronDown, Pin } from "lucide-react";

import { Button } from "@/components/ui/button";
import { ApiError, type MemoryEntityPin, type MemoryPins } from "@/lib/api";
import { cn } from "@/lib/utils";

/** Why a pin change was refused, in the reader's words. A 409 means the
 *  page does not fit next to the rules a person already pinned; its numbers
 *  come from the error payload so the person can see how far off it is. */
function pinErrorMessage(e: unknown, t: TFunction, locale: string): string {
  if (e instanceof ApiError) {
    if (e.status === 409) {
      const num = (key: string) => {
        const v = e.details?.[key];
        return typeof v === "number" ? v.toLocaleString(locale) : "?";
      };
      return t("memoryGraph.pins.doesNotFit", {
        tokens: num("tokens"),
        used: num("person_tokens"),
        budget: num("budget"),
      });
    }
    return e.detail ?? `HTTP ${e.status}`;
  }
  return (e as Error).message;
}

/** Pin status and actions for one guidance page, shown at the surface of the
 *  entity panel. The parent mounts it per entity (keyed by ref) so a note or
 *  error from one page never carries over to the next. */
export function EntityPinControl({
  pin,
  busy,
  onChange,
}: {
  pin: MemoryEntityPin;
  /** A pin change is in flight somewhere on the page. */
  busy: boolean;
  /** Applies the change; rejects with the API error when it is refused. */
  onChange: (pinned: boolean) => Promise<void>;
}) {
  const { t, i18n } = useTranslation();
  const [applied, setApplied] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function change(pinned: boolean) {
    setError(null);
    setApplied(false);
    try {
      await onChange(pinned);
      setApplied(true);
    } catch (e) {
      setError(pinErrorMessage(e, t, i18n.language));
    }
  }

  const status = !pin.pinned
    ? t("memoryGraph.pins.statusNone")
    : pin.owner === "person"
      ? t("memoryGraph.pins.statusPerson")
      : t("memoryGraph.pins.statusAuto");

  return (
    <div
      role="group"
      aria-label={t("memoryGraph.pins.title")}
      className="shrink-0 border-b border-border/30 px-3 py-1.5 text-[11px]"
    >
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <Pin
          className={cn(
            "h-3 w-3 shrink-0",
            pin.pinned ? "text-primary" : "text-muted-foreground",
          )}
          aria-hidden
        />
        <span className={cn(pin.pinned && "font-medium")}>{status}</span>
        <span className="text-muted-foreground">
          {t("memoryGraph.pins.tokens", {
            tokens: pin.tokens.toLocaleString(i18n.language),
          })}
        </span>
        <div className="ml-auto flex items-center gap-1">
          {pin.pinned && pin.owner === "auto" ? (
            <Button
              size="sm"
              variant="outline"
              disabled={busy}
              onClick={() => void change(true)}
              className="h-6 px-2 text-[11px]"
            >
              {t("memoryGraph.pins.keep")}
            </Button>
          ) : null}
          <Button
            size="sm"
            variant="outline"
            disabled={busy}
            onClick={() => void change(!pin.pinned)}
            className="h-6 px-2 text-[11px]"
          >
            {pin.pinned ? t("memoryGraph.pins.unpin") : t("memoryGraph.pins.pin")}
          </Button>
        </div>
      </div>
      {applied ? (
        <p role="status" className="mt-1 text-muted-foreground">
          {t("memoryGraph.pins.appliesNext")}
        </p>
      ) : null}
      {error ? (
        <p role="alert" className="mt-1 text-destructive">
          {error}
        </p>
      ) : null}
    </div>
  );
}

/** Toolbar trigger + popover listing every pinned rule and how much of the
 *  shared token budget they use. The one place that shows the whole set, so
 *  a person can see what to unpin when a new rule does not fit. */
export function MemoryPinsOverview({
  pins,
  loadError,
  busy,
  onOpenChange,
  onUnpin,
  onOpenEntity,
}: {
  pins: MemoryPins | null;
  loadError: string | null;
  /** A pin change is in flight somewhere on the page. */
  busy: boolean;
  onOpenChange?: (open: boolean) => void;
  /** Unpins a rule; rejects with the API error when it is refused. */
  onUnpin: (ref: string) => Promise<void>;
  onOpenEntity: (ref: string) => void;
}) {
  const { t, i18n } = useTranslation();
  const [open, setOpen] = useState(false);
  const [applied, setApplied] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const rootRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) return;
    function onDoc(e: MouseEvent) {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    }
    function onKey(e: KeyboardEvent) {
      if (e.key !== "Escape") return;
      setOpen(false);
      // Consume the keypress so an outer Escape handler leaves its own layer
      // alone — one press closes only this popover.
      e.preventDefault();
    }
    document.addEventListener("mousedown", onDoc);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("mousedown", onDoc);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  function toggle() {
    const next = !open;
    setOpen(next);
    if (next) {
      setApplied(false);
      setError(null);
    }
    onOpenChange?.(next);
  }

  async function unpin(ref: string) {
    setError(null);
    setApplied(false);
    try {
      await onUnpin(ref);
      setApplied(true);
    } catch (e) {
      setError(pinErrorMessage(e, t, i18n.language));
    }
  }

  const fmt = (n: number) => n.toLocaleString(i18n.language);

  return (
    <div ref={rootRef} className="relative">
      <button
        type="button"
        onClick={toggle}
        aria-haspopup="true"
        aria-expanded={open}
        className="flex items-center gap-1 rounded border border-border/50 px-2 py-0.5 text-muted-foreground transition-colors hover:bg-muted"
      >
        <Pin className="h-3 w-3" aria-hidden />
        <span>{t("memoryGraph.pins.title")}</span>
        {pins ? (
          <span className="text-[10px] tabular-nums opacity-70">{pins.pins.length}</span>
        ) : null}
        <ChevronDown className="h-3 w-3" aria-hidden />
      </button>

      {open ? (
        <div
          role="region"
          aria-label={t("memoryGraph.pins.title")}
          className="absolute left-0 top-full z-30 mt-1 w-80 max-w-[calc(100vw-1.5rem)] rounded-lg border border-border/50 bg-card/95 p-2 text-[11px] shadow-lg backdrop-blur"
        >
          <p className="text-muted-foreground">{t("memoryGraph.pins.intro")}</p>
          {loadError ? <p className="mt-1 text-destructive">{loadError}</p> : null}
          {pins ? (
            <>
              <p className="mt-1.5 font-medium tabular-nums">
                {t("memoryGraph.pins.usage", {
                  used: fmt(pins.tokens),
                  budget: fmt(pins.budget),
                })}
              </p>
              {pins.over_budget ? (
                <p role="alert" className="mt-1 text-destructive">
                  {t("memoryGraph.pins.overBudget", {
                    used: fmt(pins.person_tokens),
                    budget: fmt(pins.budget),
                  })}
                </p>
              ) : null}
              {pins.pins.length === 0 ? (
                <p className="mt-2 text-muted-foreground">
                  {t("memoryGraph.pins.empty")}
                </p>
              ) : (
                <ul className="mt-1.5 max-h-72 space-y-0.5 overflow-y-auto">
                  {pins.pins.map((p) => (
                    <li
                      key={p.ref}
                      className="flex items-center gap-1.5 rounded px-1 py-1 hover:bg-muted"
                    >
                      <div className="min-w-0 flex-1">
                        <button
                          type="button"
                          onClick={() => {
                            // The entity panel takes over; on a narrow
                            // screen it would sit under this popover.
                            setOpen(false);
                            onOpenEntity(p.ref);
                          }}
                          className="block max-w-full truncate text-left font-medium text-foreground hover:underline"
                        >
                          {p.name}
                        </button>
                        <div className="truncate text-[10px] text-muted-foreground">
                          <span className="font-mono">{p.type}</span>
                          {" · "}
                          {t("memoryGraph.pins.tokens", { tokens: fmt(p.tokens) })}
                        </div>
                      </div>
                      <span
                        className={cn(
                          "shrink-0 rounded px-1 py-0.5 text-[10px]",
                          p.owner === "person"
                            ? "bg-primary/10 text-primary"
                            : "bg-muted text-muted-foreground",
                        )}
                      >
                        {p.owner === "person"
                          ? t("memoryGraph.pins.ownerPerson")
                          : t("memoryGraph.pins.ownerAuto")}
                      </span>
                      <Button
                        size="sm"
                        variant="ghost"
                        disabled={busy}
                        onClick={() => void unpin(p.ref)}
                        aria-label={t("memoryGraph.pins.unpinRule", { name: p.name })}
                        className="h-6 shrink-0 px-2 text-[11px]"
                      >
                        {t("memoryGraph.pins.unpin")}
                      </Button>
                    </li>
                  ))}
                </ul>
              )}
            </>
          ) : null}
          {applied ? (
            <p role="status" className="mt-1.5 text-muted-foreground">
              {t("memoryGraph.pins.appliesNext")}
            </p>
          ) : null}
          {error ? (
            <p role="alert" className="mt-1.5 text-destructive">
              {error}
            </p>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
