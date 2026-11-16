import type {
  ChatState,
  TaskFailure,
} from "../../../../packages/harness-mode/contracts";
import { presentText } from "../../../../packages/harness-mode/presentation";

const recoveryText: Record<TaskFailure["recovery"], string> = {
  review_partial_results:
    "Relisez les résultats disponibles avant de formuler une nouvelle demande.",
  reauthenticate:
    "Vérifiez votre connexion dans les paramètres avant une nouvelle demande.",
  retry_new_request:
    "Vous pouvez formuler une nouvelle demande après avoir vérifié les résultats disponibles.",
  contact_operator: "Contactez l’administrateur si cette difficulté persiste.",
};
export function TaskFailures({ state }: { state: ChatState }) {
  const current =
    state.currentTaskId ??
    state.messages.filter((message) => message.role === "user").at(-1)?.taskId;
  return state.failures
    .filter((failure) => failure.taskId === current)
    .map((failure) => (
      <div key={failure.sequence} className="alert error" role="alert">
        <p>{presentText(failure.message, state.internalIdentifiers)}</p>
        {failure.partialResultsPreserved && (
          <p>Les résultats déjà enregistrés sont conservés.</p>
        )}
        <p>{recoveryText[failure.recovery]}</p>
      </div>
    ));
}
