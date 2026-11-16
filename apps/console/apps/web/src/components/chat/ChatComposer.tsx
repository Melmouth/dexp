import { useState } from "react";
import { ArrowUpIcon, PaperclipIcon, SquareIcon, XIcon } from "lucide-react";
import { Button } from "../ui/button";
import { ContextMeter } from "./ContextMeter";
import ComposerPromptEditor from "../ComposerPromptEditorTiptap";
import { ComposerSurface } from "./ComposerSurface";
import { ProviderModelPicker } from "./ProviderModelPicker";
import { ComposerModelEffort } from "./ComposerModelEffort";
import type {
  ContextUsage,
  ModelCatalog,
  ModelChoice,
} from "../../../../../packages/harness-mode/contracts";
import type {
  MessageDocument,
  ConversationDocument,
} from "../../../../../packages/harness-mode/documents";
export interface ChatComposerProps {
  draftKey: string;
  value: string;
  onChange: (text: string) => void;
  onSend: () => void;
  onCancel: () => void;
  disabled: boolean;
  readOnly?: boolean;
  running: boolean;
  catalog: ModelCatalog | null;
  choice: ModelChoice | null;
  context?: ContextUsage | null;
  onChoice: (choice: ModelChoice) => void;
  onNewConnection?: () => void;
  onUsage: (kind: "usage" | "cost") => void;
  attachments?: MessageDocument[];
  onOpenDocuments?: () => void;
  onRemoveAttachment?: (id: string) => void;
  documents?: ConversationDocument[];
  onDocumentReference?: (document: ConversationDocument) => void;
  onDropDocuments?: (files: File[]) => void;
  documentStatus?: string;
  documentError?: string;
  onDismissDocumentError?: () => void;
}
export function ChatComposer(props: ChatComposerProps) {
  const [commandError, setCommandError] = useState("");
  const [dragging, setDragging] = useState(false);
  const submit = () => {
    if (props.disabled || props.running || !props.value.trim()) return;
    const command = /^\/(usage|cost)\s*$/.exec(props.value);
    if (command) {
      props.onUsage(command[1] as "usage" | "cost");
      props.onChange("");
      return;
    }
    if (/^\/[a-z][\w-]*(?:\s|$)/i.test(props.value.trim())) {
      setCommandError(
        "Cette commande n’est pas proposée. Utilisez /usage ou /cost, ou posez votre question en toutes lettres.",
      );
      return;
    }
    setCommandError("");
    props.onSend();
  };
  return (
    <ComposerSurface.Shell>
      <ComposerSurface.Host>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            submit();
          }}
          className="mx-auto w-full min-w-0 max-w-(--chat-content-max-width)"
          data-chat-composer-form="true"
          onDragOver={(event) => {
            if (
              props.onDropDocuments &&
              event.dataTransfer.types.includes("Files")
            ) {
              event.preventDefault();
              event.dataTransfer.dropEffect = "copy";
              setDragging(true);
            }
          }}
          onDragLeave={(event) => {
            if (!event.currentTarget.contains(event.relatedTarget as Node))
              setDragging(false);
          }}
          onDrop={(event) => {
            if (props.onDropDocuments && event.dataTransfer.files.length) {
              event.preventDefault();
              setDragging(false);
              props.onDropDocuments(Array.from(event.dataTransfer.files));
            }
          }}
        >
          <div className="relative">
            <ComposerSurface.Main data-inline-resting-controls="true">
              <div
                data-chat-composer-surface="true"
                className={`rounded-2xl transition-[background-color] duration-200${dragging ? " composer-file-drop" : ""}`}
              >
                {dragging && (
                  <div className="composer-drop-hint">
                    Déposer les documents
                  </div>
                )}
                {Boolean(props.attachments?.length) && (
                  <ul
                    className="conversation-documents"
                    aria-label="Pièces jointes au prochain message"
                  >
                    {props.attachments?.map((item) => (
                      <li key={item.id}>
                        <button
                          type="button"
                          className="attachment-chip"
                          onClick={() => props.onRemoveAttachment?.(item.id)}
                          aria-label={`Retirer ${item.name} du prochain message`}
                        >
                          <span>{item.name}</span>
                          <XIcon
                            className="size-3 shrink-0"
                            aria-hidden="true"
                          />
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
                <div className="relative">
                  <ComposerPromptEditor
                    draftKey={props.draftKey}
                    value={props.value}
                    onChange={(value) => {
                      setCommandError("");
                      props.onChange(value);
                    }}
                    onSubmit={submit}
                    disabled={props.readOnly ?? false}
                    documents={props.documents}
                    onDocumentReference={props.onDocumentReference}
                    placeholder={
                      props.readOnly ? "Conversation en lecture" : undefined
                    }
                  />
                </div>
                <div className="flex items-center justify-between gap-2 px-2 pb-2">
                  <div className="flex min-w-0 flex-wrap items-center gap-0.5">
                    {props.onOpenDocuments && (
                      <Button
                        type="button"
                        variant="ghost-muted"
                        size="sm"
                        onClick={props.onOpenDocuments}
                      >
                        <PaperclipIcon
                          className="size-3.5"
                          aria-hidden="true"
                        />
                        Documents
                      </Button>
                    )}
                    <ProviderModelPicker
                      catalog={props.catalog}
                      value={props.choice}
                      onChange={props.onChoice}
                      disabled={props.disabled || props.running}
                      onNewConnection={props.onNewConnection}
                    />
                    <ComposerModelEffort
                      catalog={props.catalog}
                      value={props.choice}
                      onChange={props.onChoice}
                      disabled={props.disabled || props.running}
                    />
                  </div>
                  <button
                    type={props.running ? "button" : "submit"}
                    onClick={props.running ? props.onCancel : undefined}
                    disabled={
                      !props.running && (props.disabled || !props.value.trim())
                    }
                    title={
                      props.running
                        ? "Interrompre"
                        : "Envoyer · Entrée (Maj+Entrée : nouvelle ligne)"
                    }
                    className="flex size-8 shrink-0 items-center justify-center rounded-full bg-message-action text-message-action-foreground hover:bg-message-action-hover disabled:opacity-64"
                    aria-label={
                      props.running
                        ? "Interrompre l’analyse"
                        : "Envoyer la question"
                    }
                  >
                    {props.running ? (
                      <SquareIcon className="size-3 fill-current" />
                    ) : (
                      <ArrowUpIcon className="size-4" />
                    )}
                  </button>
                </div>
              </div>
            </ComposerSurface.Main>
          </div>
        </form>
      </ComposerSurface.Host>
      <ComposerSurface.ContextStrip className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
        {(props.documentStatus || props.documentError) && (
          <span
            className={
              props.documentError
                ? "flex items-center gap-2 text-xs text-destructive"
                : "text-xs text-muted-foreground"
            }
            role={props.documentError ? "alert" : "status"}
          >
            {props.documentError || props.documentStatus}
            {props.documentError && props.onDismissDocumentError && (
              <button
                type="button"
                onClick={props.onDismissDocumentError}
                aria-label="Fermer l’information documentaire"
              >
                <XIcon className="size-3" />
              </button>
            )}
          </span>
        )}
        {commandError && (
          <span className="text-xs text-destructive" role="status">
            {commandError}
          </span>
        )}
        <ContextMeter context={props.context} />
      </ComposerSurface.ContextStrip>
    </ComposerSurface.Shell>
  );
}
