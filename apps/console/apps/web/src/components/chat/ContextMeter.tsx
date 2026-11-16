import { GaugeIcon } from "lucide-react";
import type { ContextUsage } from "../../../../../packages/harness-mode/contracts";
import {
  contextRemaining,
  shortTokens,
} from "../../../../../packages/harness-mode/context-meter";
import { Button } from "../ui/button";
import {
  Popover,
  PopoverTrigger,
  PopoverPopup,
  PopoverTitle,
} from "../ui/popover";

/** Context size and compacting are observations, never billing or quota counters. */
export function ContextMeter({ context }: { context?: ContextUsage | null }) {
  const observed = context?.status === "reported";
  const used = observed ? context.used_tokens : null;
  const maximum = observed ? context.max_tokens : null;
  const threshold = observed ? context.compact_at_tokens : null;
  const preflight = context?.preflight;
  const remaining = contextRemaining(context);
  const full = (n: number | null | undefined) =>
    typeof n === "number"
      ? new Intl.NumberFormat("fr-FR").format(n) + " tokens"
      : "Non communiqué";
  const label =
    context?.status === "compacting"
      ? "Compactage…"
      : context?.status === "awaiting_update"
        ? "Mesure attendue"
        : used !== null
          ? `${shortTokens(used)} / ${maximum !== null ? shortTokens(maximum) : "—"}`
          : preflight
            ? `~${shortTokens(preflight.estimated_input_tokens)} / ${preflight.max_tokens !== null ? shortTokens(preflight.max_tokens) : "—"}`
            : "—";
  return (
    <Popover>
      <PopoverTrigger
        render={
          <Button
            type="button"
            variant="ghost-muted"
            size="sm"
            aria-label={`Tokens : ${label}`}
          />
        }
      >
        <GaugeIcon className="size-3 shrink-0" />
        <span className="whitespace-nowrap tabular-nums text-xs">{label}</span>
      </PopoverTrigger>
      <PopoverPopup side="top" align="end" width="md" className="text-xs">
        <PopoverTitle>Tokens</PopoverTitle>

        {context?.status === "compacting" ? (
          <p role="status" className="mt-3">
            Compactage en cours.
          </p>
        ) : context?.status === "awaiting_update" ? (
          <p role="status" className="mt-3">
            Compactage terminé, mesure attendue.
          </p>
        ) : !observed && !preflight ? (
          <p className="mt-3">
            {context?.status === "stale"
              ? "Nouvelle mesure attendue."
              : "Mesure indisponible."}
          </p>
        ) : observed ? (
          <>
            <dl className="mt-3 grid grid-cols-[1fr_auto] gap-x-4 gap-y-2">
              <dt>Utilisés</dt>
              <dd className="text-right tabular-nums">{full(used)}</dd>
              <dt>Capacité</dt>
              <dd className="text-right tabular-nums">{full(maximum)}</dd>
              <dt>Compactage à</dt>
              <dd className="text-right tabular-nums">{full(threshold)}</dd>
              {remaining !== null && (
                <>
                  <dt>Avant ce seuil</dt>
                  <dd className="text-right tabular-nums">{full(remaining)}</dd>
                </>
              )}
            </dl>
            {used !== null && maximum !== null && (
              <meter
                aria-label="Part de la fenêtre de contexte utilisée"
                min={0}
                max={maximum}
                value={Math.min(used, maximum)}
                className="mt-3 h-2 w-full"
              />
            )}
          </>
        ) : null}
        {preflight && (
          <dl className="mt-3 grid grid-cols-[1fr_auto] gap-x-4 gap-y-2">
            <dt>
              {preflight.estimate_exact
                ? "Entrée préparée (comptage local)"
                : "Entrée préparée (estimation)"}
            </dt>
            <dd className="text-right tabular-nums">
              {full(preflight.estimated_input_tokens)}
            </dd>
            <dt>Plafond d’entrée réservé</dt>
            <dd className="text-right tabular-nums">
              {full(preflight.input_limit)}
            </dd>
          </dl>
        )}
        {observed && context?.model_id && (
          <p className="mt-3 text-muted-foreground">
            Modèle : {context.model_id}
          </p>
        )}
        {observed && context?.observed_at ? (
          <p className="mt-1 text-muted-foreground">
            Mesuré à{" "}
            {new Intl.DateTimeFormat("fr-FR", {
              hour: "2-digit",
              minute: "2-digit",
              second: "2-digit",
            }).format(context.observed_at * 1000)}
            .
          </p>
        ) : null}
      </PopoverPopup>
    </Popover>
  );
}
