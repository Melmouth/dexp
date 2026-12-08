import {
  MoreHorizontalIcon,
  PlusIcon,
  SearchIcon,
  PencilIcon,
  Trash2Icon,
  PanelLeftCloseIcon,
  XIcon,
  LogOutIcon,
  SaveIcon,
  ChevronDownIcon,
} from "lucide-react";
import { Button } from "../ui/button";
import { ProductBrand } from "./ProductBrand";
import { Menu, MenuTrigger, MenuPopup, MenuItem } from "../ui/menu";
import type { Session } from "../../../../../packages/harness-mode/contracts";
const searchable = (value: string) =>
  value.normalize("NFD").replace(/\p{M}/gu, "").toLocaleLowerCase();
export function ConversationSidebar({
  sessions,
  activeId,
  query,
  onQuery,
  onSelect,
  onRename,
  onDelete,
  onNew,
  onClose,
  onLogout,
  onProposals,
  onAccount,
  proposalCount,
  authenticated,
  canCreate = true,
  canRenameSession = () => true,
  canDeleteSession = () => true,
  displayName,
  loading,
  busyId,
}: {
  sessions: Session[];
  activeId: string | null;
  query: string;
  onQuery: (value: string) => void;
  onSelect: (session: Session) => void;
  onRename: (session: Session) => void;
  onDelete: (session: Session) => void;
  onNew: () => void;
  onClose: () => void;
  onLogout: () => void;
  onProposals: () => void;
  onAccount: () => void;
  proposalCount: number | null;
  authenticated: boolean;
  canCreate?: boolean;
  canRenameSession?: (session: Session) => boolean;
  canDeleteSession?: (session: Session) => boolean;
  displayName: string;
  connection: string;
  loading: boolean;
  busyId: string | null;
}) {
  const results = sessions.filter((session) =>
    searchable(session.title).includes(searchable(query.trim())),
  );
  return (
    <>
      <div className="sidebar-heading">
        <ProductBrand />
        <Button
          size="icon-sm"
          variant="ghost-muted"
          onClick={onClose}
          aria-label="Masquer les conversations"
          title="Masquer les conversations"
        >
          <PanelLeftCloseIcon className="size-4" />
        </Button>
      </div>
      {canCreate && (
        <Button
          className="new-session"
          onClick={onNew}
          disabled={!authenticated}
        >
          <PlusIcon className="size-4" />
          Nouvelle conversation
        </Button>
      )}
      {authenticated && (
        <div className="conversation-search">
          <SearchIcon className="size-4" aria-hidden="true" />
          <input
            aria-label="Rechercher une conversation"
            placeholder="Rechercher…"
            value={query}
            onChange={(e) => onQuery(e.target.value)}
          />
          {query && (
            <button
              type="button"
              onClick={() => onQuery("")}
              aria-label="Effacer la recherche"
            >
              <XIcon className="size-3" />
            </button>
          )}
        </div>
      )}
      <div className="nav-label">
        <span>Conversations</span>
        <span aria-label={`${sessions.length} conversations`}>
          {sessions.length || ""}
        </span>
      </div>
      <nav
        className="session-list"
        aria-label="Liste des conversations"
        aria-busy={loading}
      >
        {loading && !sessions.length ? (
          <p className="quiet" role="status">
            Chargement des conversations…
          </p>
        ) : results.length ? (
          results.map((session) => (
            <div
              className={`session-row${session.id === activeId ? " selected" : ""}`}
              key={session.id}
            >
              <button
                type="button"
                className="session"
                onClick={() => onSelect(session)}
                onDoubleClick={() => onRename(session)}
                aria-current={session.id === activeId ? "page" : undefined}
                title={session.title}
              >
                <span className="session-title">{session.title}</span>
                {(session.id === activeId
                  ? session.id === busyId
                  : Boolean(session.busy)) && (
                  <span
                    className="session-running"
                    title="Analyse en cours"
                    aria-label="Analyse en cours"
                  />
                )}
              </button>
              {(canRenameSession(session) || canDeleteSession(session)) && (
                <Menu>
                  <MenuTrigger
                    render={
                      <Button
                        className="session-options"
                        variant="ghost-muted"
                        size="icon-sm"
                        aria-label={`Options : ${session.title}`}
                        title={`Options : ${session.title}`}
                      />
                    }
                  >
                    <MoreHorizontalIcon className="size-4" />
                  </MenuTrigger>
                  <MenuPopup align="start">
                    {canRenameSession(session) && (
                      <MenuItem
                        disabled={Boolean(
                          session.access && session.access.access !== "owner",
                        )}
                        onClick={() => onRename(session)}
                      >
                        <PencilIcon className="size-4" />
                        Renommer
                      </MenuItem>
                    )}
                    {canDeleteSession(session) && (
                      <MenuItem
                        disabled={
                          session.access && session.access.access !== "owner"
                            ? false
                            : session.id === activeId
                              ? session.id === busyId
                              : Boolean(session.busy)
                        }
                        onClick={() => onDelete(session)}
                        className="text-destructive"
                      >
                        <Trash2Icon className="size-4" />
                        {session.access && session.access.access !== "owner"
                          ? "Quitter"
                          : "Supprimer"}
                      </MenuItem>
                    )}
                  </MenuPopup>
                </Menu>
              )}
            </div>
          ))
        ) : (
          <div className="conversation-empty">
            <p>
              {query.trim()
                ? "Aucune conversation trouvée."
                : authenticated
                  ? "Aucune conversation."
                  : "Connectez-vous pour retrouver vos conversations."}
            </p>
            {query.trim() && (
              <Button variant="ghost" size="sm" onClick={() => onQuery("")}>
                Effacer la recherche
              </Button>
            )}
          </div>
        )}
      </nav>
      <div className="sidebar-footer">
        <span className="avatar" aria-hidden="true">
          {displayName.charAt(0).toUpperCase()}
        </span>
        {authenticated && (
          <Menu>
            <MenuTrigger
              render={
                <Button
                  variant="ghost-muted"
                  className="sidebar-account-menu"
                  aria-label={`Menu utilisateur : ${displayName}`}
                />
              }
            >
              <span className="sidebar-account" title={displayName}>
                {displayName}
              </span>
              <ChevronDownIcon className="size-4" />
            </MenuTrigger>
            <MenuPopup align="start" side="top">
              <MenuItem onClick={onAccount}>Mon compte</MenuItem>
              <MenuItem onClick={onProposals}>
                <SaveIcon className="size-4" />
                Mes propositions
                {proposalCount !== null && (
                  <span className="menu-shortcut">{proposalCount}</span>
                )}
              </MenuItem>
              <MenuItem onClick={onLogout}>
                <LogOutIcon className="size-4" />
                Se déconnecter
              </MenuItem>
            </MenuPopup>
          </Menu>
        )}
        {!authenticated && (
          <span className="sidebar-account">Espace sécurisé</span>
        )}
      </div>
    </>
  );
}
