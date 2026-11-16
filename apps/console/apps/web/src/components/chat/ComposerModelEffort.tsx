import {
  changeModelOption,
  normalizedModelOptions,
  optionIsAvailable,
} from "../../../../../packages/harness-mode/model-choice";
import { modelSettingsSummary } from "../../../../../packages/harness-mode/model-catalog";
import { useState, useEffect, useRef } from "react";
import {
  Menu,
  MenuTrigger,
  MenuPopup,
  MenuRadioGroup,
  MenuRadioItem,
  MenuRadioItemIndicator,
} from "../ui/menu";
import { Button } from "../ui/button";
import { CheckIcon, SlidersHorizontalIcon } from "lucide-react";
import type {
  ModelCatalog,
  ModelChoice,
  ModelValue,
  ModelOption,
} from "../../../../../packages/harness-mode/contracts";
export function ComposerModelEffort({
  catalog,
  value,
  onChange,
  disabled = false,
}: {
  catalog: ModelCatalog | null;
  value: ModelChoice | null;
  onChange: (value: ModelChoice) => void;
  disabled?: boolean;
}) {
  const model = catalog?.instances
    .find((p) => p.id === value?.provider_instance_id)
    ?.models.find((m) => m.id === value?.model_id);
  if (!model?.options.length || !value) return null;
  const settingsLabel = modelSettingsSummary(model, value);
  const effectiveOptions = normalizedModelOptions(
    model.options,
    value.model_options,
  );
  const visibleOptions = model.options.filter((option) =>
    optionIsAvailable(option, effectiveOptions),
  );
  if (!visibleOptions.length) return null;
  const change = (id: string, next: ModelValue) =>
    onChange(changeModelOption(value, model.options, id, next));
  return (
    <Menu>
      <MenuTrigger
        render={
          <Button
            variant="ghost-muted"
            size="sm"
            disabled={disabled}
            aria-label={
              settingsLabel ? `Réglages : ${settingsLabel}` : "Réglages"
            }
            title={
              settingsLabel
                ? `Réglages : ${settingsLabel}`
                : "Réglages du modèle"
            }
          />
        }
      >
        <SlidersHorizontalIcon className="size-3" />
        <span className="max-w-40 truncate">{settingsLabel ?? "Réglages"}</span>
      </MenuTrigger>
      <MenuPopup align="start" className="min-w-64 max-w-[90vw]">
        {visibleOptions.map((option) => (
          <section key={option.id} className="px-2 py-1.5">
            <p className="text-xs text-muted-foreground mb-1">{option.label}</p>
            {option.type === "select" ? (
              <MenuRadioGroup
                aria-label={option.label}
                value={JSON.stringify(
                  value.model_options[option.id] ?? option.default ?? null,
                )}
                onValueChange={(v) => change(option.id, JSON.parse(v))}
              >
                {option.options?.map((choice) => (
                  <MenuRadioItem
                    key={JSON.stringify(choice.value)}
                    value={JSON.stringify(choice.value)}
                  >
                    <MenuRadioItemIndicator>
                      <CheckIcon className="size-3" />
                    </MenuRadioItemIndicator>
                    {choice.label}
                  </MenuRadioItem>
                ))}
              </MenuRadioGroup>
            ) : option.type === "boolean" ? (
              <label className="flex gap-2 text-sm">
                <input
                  type="checkbox"
                  aria-label={option.label}
                  checked={Boolean(
                    value.model_options[option.id] ?? option.default,
                  )}
                  onChange={(e) => change(option.id, e.target.checked)}
                />
                Activer
              </label>
            ) : (
              <NumericOption
                option={option}
                value={value.model_options[option.id] ?? option.default}
                onChange={(number) => change(option.id, number)}
              />
            )}
          </section>
        ))}
      </MenuPopup>
    </Menu>
  );
}

function NumericOption({
  option,
  value,
  onChange,
}: {
  option: ModelOption;
  value: ModelValue | undefined;
  onChange: (value: number) => void;
}) {
  const [draft, setDraft] = useState(String(value ?? "")),
    [error, setError] = useState("");
  const cancelBlur = useRef(false);
  const focused = useRef(false),
    committed = useRef(value);
  useEffect(() => {
    if (!focused.current) setDraft(String(value ?? ""));
    committed.current = value;
  }, [value]);
  return (
    <>
      <input
        type="number"
        aria-label={option.label}
        min={option.min}
        max={option.max}
        step={option.step ?? 1}
        value={draft}
        onFocus={() => {
          focused.current = true;
          cancelBlur.current = false;
        }}
        onChange={(event) => setDraft(event.target.value)}
        onBlur={(event) => {
          focused.current = false;
          if (cancelBlur.current) {
            cancelBlur.current = false;
            return;
          }
          const number = event.target.valueAsNumber;
          if (!event.target.validity.valid || !Number.isFinite(number)) {
            setError("Choisissez une valeur dans les limites indiquées.");
            return;
          }
          setError("");
          if (number !== committed.current) {
            committed.current = number;
            onChange(number);
          }
        }}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            cancelBlur.current = true;
            setDraft(String(committed.current ?? ""));
            setError("");
          } else if (event.key === "Enter") {
            event.preventDefault();
            event.currentTarget.blur();
          } else if (event.key !== "Escape" && event.key !== "Tab")
            event.stopPropagation();
        }}
        className="w-full rounded border px-2 py-1"
      />
      {error && (
        <p role="alert" className="text-xs text-destructive">
          {error}
        </p>
      )}
    </>
  );
}
