import type {
  CatalogModel,
  ModelCatalog,
  ModelChoice,
  ProviderInstance,
} from "./contracts";
import { normalizedModelOptions, optionIsAvailable } from "./model-choice";

const ready = new Set([
  "available",
  "ready",
  "private_local_demo",
  "production_authorized",
  "pilot_authorized",
]);

/** Reasons describe the configured connection; they never claim account entitlement. */
const reasons: Record<string, string> = {
  api_credential_unavailable:
    "La connexion API doit être configurée par votre administrateur.",
  api_connection_disabled: "Cette connexion est désactivée.",
  api_model_unavailable: "Ce modèle n’est pas disponible sur cette connexion.",
  api_model_not_available:
    "Ce modèle n’est pas disponible sur cette connexion.",
  model_not_exposed_by_gateway:
    "Ce modèle n’est pas disponible sur cette passerelle.",
  model_access_not_verified: "L’accès à ce modèle doit être vérifié.",
  model_unavailable: "Ce modèle n’est pas disponible sur cette connexion.",
  model_not_available: "Ce modèle n’est pas disponible sur cette connexion.",
  model_retired: "Ce modèle a été retiré du service.",
  retired_model: "Ce modèle a été retiré du service.",
  model_shutdown: "Ce modèle a été retiré du service.",
  unsupported_model: "Ce modèle ne prend pas en charge cette conversation.",
  model_not_harness_compatible:
    "Ce modèle ne prend pas en charge les outils de Data Explorer.",
  tool_calling_not_supported:
    "Ce modèle ne prend pas en charge les outils de Data Explorer.",
  api_tools_not_supported:
    "Ce modèle ne prend pas en charge les outils de Data Explorer.",
  unsupported_modality: "Ce modèle est réservé à un autre usage.",
  model_not_text: "Ce modèle est réservé à un autre usage.",
  conversation_text_output_required: "Ce modèle est réservé à un autre usage.",
  external_model_host_required: "Ce modèle nécessite un hébergement dédié.",
  specialized_model_qualification_required:
    "L’accès à ce modèle spécialisé doit être validé.",
  responses_protocol_not_supported:
    "Ce modèle n’est pas compatible avec le protocole de cette connexion.",
  function_tools_not_supported:
    "Ce modèle ne prend pas en charge les outils de Data Explorer.",
  native_option_not_integrated:
    "Ce réglage n’est pas disponible pour cette connexion.",
  selection_not_qualified:
    "Cette combinaison de modèle et de réglages doit être vérifiée.",
};

export function modelUnavailableReason(
  instance: ProviderInstance,
  model: CatalogModel,
): string | null {
  if (model.lifecycle === "retired") return reasons.model_retired;
  if (model.harness_compatible === false)
    return (
      reasons[model.disabled_reason ?? ""] ??
      reasons.model_not_harness_compatible
    );
  if (model.availability === "unavailable")
    return reasons[model.disabled_reason ?? ""] ?? reasons.model_unavailable;
  const reason =
    model.disabled_reason ??
    (!ready.has(instance.status) ? instance.reason : undefined);
  if (reason)
    return (
      reasons[reason] ??
      "Ce modèle n’est pas disponible pour cette conversation."
    );
  return !model.qualified || !ready.has(instance.status)
    ? "Ce modèle n’est pas disponible pour cette conversation."
    : null;
}

function searchable(text: string): string {
  return text
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .toLocaleLowerCase()
    .replace(/[^\p{L}\p{N}]/gu, "");
}

export function catalogGroups(catalog: ModelCatalog | null, query: string) {
  const search = searchable(query);
  const groups: {
    id: string;
    label: string;
    instance: ProviderInstance;
    models: CatalogModel[];
  }[] = [];
  for (const instance of catalog?.instances ?? []) {
    const indexed = new Map<string, (typeof groups)[number]>();
    for (const model of instance.models) {
      if (
        search &&
        !searchable(
          [instance.label, model.id, model.label, model.group ?? ""].join(" "),
        ).includes(search)
      )
        continue;
      const group = model.group ?? "";
      let current = indexed.get(group);
      if (!current) {
        current = {
          id: JSON.stringify([instance.id, group]),
          label:
            group && catalog!.instances.length === 1
              ? group
              : group
                ? `${instance.label} · ${group}`
                : instance.label,
          instance,
          models: [],
        };
        indexed.set(group, current);
        groups.push(current);
      }
      current.models.push(model);
    }
  }
  return groups;
}

export function modelSettingsSummary(
  model: CatalogModel,
  value: ModelChoice,
): string | null {
  const effective = normalizedModelOptions(model.options, value.model_options);
  const labels = ["reasoning_mode", "reasoning"].flatMap((role) => {
    const option = model.options.find((candidate) => candidate.role === role);
    if (!option || !optionIsAvailable(option, effective)) return [];
    const selected = effective[option.id];
    if (selected == null) return [];
    return [
      option.options?.find((choice) => choice.value === selected)?.label ??
        String(selected),
    ];
  });
  return labels.length ? labels.join(" · ") : null;
}
