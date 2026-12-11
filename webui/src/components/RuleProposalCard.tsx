import { useTranslation } from "react-i18next";

import { Button } from "@/components/ui/button";
import { ApiError, type RuleProposal } from "@/lib/api";

/** Why accepting or rejecting a proposal failed, in the reader's language: a
 *  rule that changed since the proposal gets its own words, anything else
 *  shows the server's detail. */
export function ruleProposalErrorMessage(
  err: unknown,
  t: (key: string, opts?: Record<string, unknown>) => string,
): string {
  if (err instanceof ApiError && err.status === 409) return t("pending.ruleProposal.stale");
  const detail = err instanceof ApiError ? err.detail : undefined;
  return detail || (err instanceof Error ? err.message : String(err));
}

/** A shorter version of a pinned rule the dream proposed: the rule as every
 *  prompt carries it today next to the text it would become, what each costs
 *  per message, and Accept / Reject. Nothing changes until a person accepts. */
export function RuleProposalCard({
  proposal,
  busy,
  onResolve,
}: {
  proposal: RuleProposal;
  busy: boolean;
  onResolve: (action: "accept" | "reject") => void;
}) {
  const { t } = useTranslation();
  return (
    <div className="flex flex-col gap-2 rounded-[8px] border border-border/40 bg-card px-4 py-3">
      <div className="flex flex-wrap items-center gap-2">
        <span className="text-[12px] font-medium text-foreground">{proposal.name}</span>
        <span className="rounded-full bg-muted px-2 py-0.5 text-[10px] font-semibold text-muted-foreground">
          {proposal.owner === "person"
            ? t("memoryGraph.pins.ownerPerson")
            : t("memoryGraph.pins.ownerAuto")}
        </span>
        <span className="ml-auto text-[11px] text-muted-foreground">
          {t("pending.ruleProposal.tokens", {
            before: proposal.tokens_before,
            after: proposal.tokens_after,
          })}
        </span>
      </div>
      <p className="text-[12.5px] text-muted-foreground">{t("pending.ruleProposal.intro")}</p>
      <div className="flex flex-col gap-1">
        <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
          {t("pending.ruleProposal.current")}
        </span>
        <pre className="whitespace-pre-wrap break-words rounded-md bg-muted/50 px-3 py-2 font-sans text-[12.5px] text-muted-foreground">
          {proposal.current}
        </pre>
      </div>
      <div className="flex flex-col gap-1">
        <span className="text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">
          {t("pending.ruleProposal.proposed")}
        </span>
        <pre className="whitespace-pre-wrap break-words rounded-md border border-border/60 px-3 py-2 font-sans text-[12.5px] text-foreground">
          {proposal.proposed}
        </pre>
      </div>
      <div className="flex items-center gap-2">
        <Button
          type="button"
          variant="default"
          size="sm"
          className="text-[12px]"
          disabled={busy}
          onClick={() => onResolve("accept")}
        >
          {t("dream.bandeja.accept")}
        </Button>
        <Button
          type="button"
          variant="outline"
          size="sm"
          className="text-[12px]"
          disabled={busy}
          onClick={() => onResolve("reject")}
        >
          {t("dream.bandeja.reject")}
        </Button>
        <span className="ml-auto text-[11px] text-muted-foreground">
          {t("pending.ruleProposal.rejectHint")}
        </span>
      </div>
    </div>
  );
}
