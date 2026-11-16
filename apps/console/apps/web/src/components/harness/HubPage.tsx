import {
  ArrowUpRightIcon,
  BookOpenIcon,
  MessageSquareIcon,
  PlusIcon,
  SettingsIcon,
} from "lucide-react";
import { Button } from "../ui/button";
import type { Session } from "../../../../../packages/harness-mode/contracts";
export function HubPage({
  name,
  sessions,
  canCreate,
  canAdmin,
  onConversation,
  onNew,
  onKnowledge,
  onAdmin,
}: {
  name: string;
  sessions: Session[];
  canCreate: boolean;
  canAdmin: boolean;
  onConversation: (session: Session) => void;
  onNew: () => void;
  onKnowledge: () => void;
  onAdmin: () => void;
}) {
  return (
    <section className="product-page hub-page" aria-label="Accueil">
      <div className="hub-heading">
        <h2>{name}</h2>
        {canCreate && (
          <Button onClick={onNew}>
            <PlusIcon className="size-4" />
            Nouvelle conversation
          </Button>
        )}
      </div>
      <div className="hub-shortcuts">
        <button className="hub-card" onClick={onKnowledge}>
          <BookOpenIcon className="size-6" />
          <strong>Connaissances</strong>
          <span>Annotations et jointures</span>
          <ArrowUpRightIcon className="size-4" />
        </button>
        {canAdmin && (
          <button className="hub-card" onClick={onAdmin}>
            <SettingsIcon className="size-6" />
            <strong>Administration</strong>
            <span>Comptes, profils et espaces</span>
            <ArrowUpRightIcon className="size-4" />
          </button>
        )}
      </div>
      <div className="page-heading">
        <h3>Conversations</h3>
        <span className="result-count">{sessions.length}</span>
      </div>
      <ul className="hub-conversations">
        {sessions.slice(0, 30).map((session) => (
          <li key={session.id}>
            <button onClick={() => onConversation(session)}>
              <MessageSquareIcon className="size-5" aria-hidden="true" />
              <span title={session.title}>{session.title}</span>
              {session.busy && (
                <small className="running-label">En cours</small>
              )}
              <ArrowUpRightIcon className="size-4" />
            </button>
          </li>
        ))}
      </ul>
      {!sessions.length && (
        <p className="page-empty">Aucune conversation dans cet espace.</p>
      )}
    </section>
  );
}
