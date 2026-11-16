import {
  catalogGroups,
  modelUnavailableReason,
} from "../../../../../packages/harness-mode/model-catalog";
import { nextModelOptions } from "../../../../../packages/harness-mode/model-choice";
import { useState } from "react";
import { CheckIcon, ChevronDownIcon, SearchIcon } from "lucide-react";
import { Menu, MenuTrigger, MenuPopup, MenuItem } from "../ui/menu";
import { Button } from "../ui/button";
import type {
  ModelCatalog,
  ModelChoice,
} from "../../../../../packages/harness-mode/contracts";
export function ProviderModelPicker({
  catalog,
  value,
  onChange,
  disabled = false,
  onNewConnection,
}: {
  catalog: ModelCatalog | null;
  value: ModelChoice | null;
  onChange: (value: ModelChoice) => void;
  disabled?: boolean;
  onNewConnection?: () => void;
}) {
  const [query, setQuery] = useState("");
  const instance = catalog?.instances.find(
      (p) => p.id === value?.provider_instance_id,
    ),
    model = instance?.models.find((m) => m.id === value?.model_id);
  const groups = catalogGroups(catalog, query);
  return (
    <Menu
      onOpenChange={(open) => {
        if (!open) setQuery("");
      }}
    >
      <MenuTrigger
        aria-haspopup="dialog"
        render={
          <Button
            variant="ghost-muted"
            size="sm"
            disabled={disabled || !catalog}
            title={
              instance && model
                ? `${instance.label} · ${model.label}`
                : undefined
            }
          />
        }
      >
        <span className="max-w-48 truncate" title={model?.label}>
          {model?.label ?? "Choisir un modèle"}
        </span>
        <ChevronDownIcon className="size-3" />
      </MenuTrigger>
      <MenuPopup
        role="dialog"
        aria-label="Choisir un modèle"
        align="start"
        className="w-96 max-w-[90vw] [&>div]:max-h-[min(28rem,var(--available-height))]"
      >
        <div className="sticky -top-1 z-10 flex gap-2 bg-popover px-2 py-2">
          <SearchIcon className="size-4 shrink-0" aria-hidden="true" />
          <input
            autoFocus
            aria-label="Rechercher un modèle"
            placeholder="Rechercher un modèle…"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (!["ArrowDown", "Escape", "Tab"].includes(e.key))
                e.stopPropagation();
            }}
            className="min-w-0 flex-1 bg-transparent outline-none"
          />
        </div>
        <div role="menu" aria-label="Modèles disponibles">
          {groups.map(({ id, label, instance: p, models }) => (
            <div key={id} role="group" aria-label={label}>
              <p className="px-2 py-1 text-xs text-muted-foreground">{label}</p>
              {models.map((m) => {
                const reason = modelUnavailableReason(p, m);
                return (
                  <MenuItem
                    key={m.id}
                    disabled={Boolean(reason)}
                    title={reason ?? m.id}
                    onClick={() => {
                      if (reason || !catalog) return;
                      onChange({
                        provider_instance_id: p.id,
                        model_id: m.id,
                        model_options: nextModelOptions(value, p.id, m.options),
                        catalog_revision: catalog.catalog_revision,
                      });
                    }}
                  >
                    <span className="min-w-0 flex-1">
                      <span className="flex items-center gap-2">
                        <span className="truncate">{m.label}</span>
                        {m.lifecycle === "deprecated" && (
                          <small className="shrink-0 text-muted-foreground">
                            Déprécié
                          </small>
                        )}
                        {m.supports_streaming === false && !reason && (
                          <small className="shrink-0 text-muted-foreground">
                            Réponse en une fois
                          </small>
                        )}
                      </span>
                      {reason && (
                        <small className="block text-muted-foreground">
                          {reason}
                        </small>
                      )}
                    </span>
                    {value?.provider_instance_id === p.id &&
                      value.model_id === m.id && (
                        <CheckIcon className="size-4" />
                      )}
                  </MenuItem>
                );
              })}
            </div>
          ))}
          {Boolean(catalog?.instances.length) && !groups.length && (
            <p className="p-3 text-sm text-muted-foreground" role="status">
              Aucun modèle ne correspond à cette recherche.
            </p>
          )}
          {!catalog?.instances.length && (
            <p className="p-2 text-sm">Aucun modèle configuré.</p>
          )}
          {onNewConnection && !query && (
            <MenuItem
              onClick={onNewConnection}
              className="mt-1 border-t border-border pt-2"
            >
              Nouvelle conversation avec une autre connexion
            </MenuItem>
          )}
        </div>
      </MenuPopup>
    </Menu>
  );
}
