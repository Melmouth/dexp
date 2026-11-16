import type { ModelChoice, ModelOption, ModelValue } from "./contracts";
/** Project the response selection onto the closed request contract. TS types do not strip fields. */
export function toModelChoice(value: ModelChoice): ModelChoice {
  return {
    provider_instance_id: value.provider_instance_id,
    model_id: value.model_id,
    model_options: { ...value.model_options },
    catalog_revision: value.catalog_revision,
  };
}

export function selectionRevision(
  accountId: string,
  value: ModelChoice,
  connectionId?: string,
) {
  return {
    ...toModelChoice(value),
    ...(connectionId
      ? { connection_id: connectionId }
      : { account_id: accountId }),
  };
}

function accepts(option: ModelOption, value: ModelValue): boolean {
  if (option.type === "select")
    return Boolean(option.options?.some((c) => c.value === value));
  if (option.type === "boolean") return typeof value === "boolean";
  return (
    typeof value === "number" &&
    Number.isFinite(value) &&
    value >= (option.min ?? -Infinity) &&
    value <= (option.max ?? Infinity) &&
    Math.abs(
      (value - (option.min ?? 0)) / (option.step ?? 1) -
        Math.round((value - (option.min ?? 0)) / (option.step ?? 1)),
    ) < 1e-8
  );
}

export function optionIsAvailable(
  option: ModelOption,
  values: Record<string, ModelValue>,
): boolean {
  return Object.entries(option.available_when ?? {}).every(([id, choices]) =>
    choices.some((choice) => choice === values[id]),
  );
}

/** Remove obsolete/inapplicable values before sending a closed server request. */
export function normalizedModelOptions(
  options: ModelOption[],
  values: Record<string, ModelValue>,
): Record<string, ModelValue> {
  const result: Record<string, ModelValue> = {};
  for (const option of options) {
    if (values[option.id] !== undefined && accepts(option, values[option.id]))
      result[option.id] = values[option.id];
    else if (option.default !== undefined) result[option.id] = option.default;
  }
  // Conditions may depend on an option that itself becomes unavailable.
  for (let iteration = 0; iteration < options.length; iteration++) {
    let changed = false;
    for (const option of options) {
      if (option.id in result && !optionIsAvailable(option, result)) {
        delete result[option.id];
        changed = true;
      }
    }
    if (!changed) break;
  }
  return result;
}

export function changeModelOption(
  value: ModelChoice,
  options: ModelOption[],
  id: string,
  next: ModelValue,
): ModelChoice {
  return {
    ...value,
    model_options: normalizedModelOptions(options, {
      ...value.model_options,
      [id]: next,
    }),
  };
}
export function nextModelOptions(
  previous: ModelChoice | null,
  instance: string,
  options: ModelOption[],
): Record<string, ModelValue> {
  const result: Record<string, ModelValue> = {};
  for (const option of options) {
    const prior =
      previous?.provider_instance_id === instance
        ? previous.model_options[option.id]
        : undefined;
    if (prior !== undefined && accepts(option, prior))
      result[option.id] = prior;
    else if (option.default !== undefined) result[option.id] = option.default;
  }
  return normalizedModelOptions(options, result);
}
