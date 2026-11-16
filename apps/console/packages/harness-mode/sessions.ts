import type { Session } from "./contracts";
/** A delayed command receipt cannot overwrite a newer title already observed in another view. */
export function reconcileSession(current: Session, incoming: Session): Session {
  if (current.id !== incoming.id) return incoming;
  if ((current.title_revision ?? 0) > (incoming.title_revision ?? 0))
    return {
      ...incoming,
      title: current.title,
      title_revision: current.title_revision,
      title_source: current.title_source,
      title_status: current.title_status,
    };
  return incoming;
}
