import type { ReactNode } from "react";
import type {
  ConversationOutput,
  MessageDocument,
} from "../../../../packages/harness-mode/documents";
import { MessagesTimeline } from "./chat/MessagesTimeline";
import { ChatComposer, type ChatComposerProps } from "./chat/ChatComposer";
import type {
  ChatState,
  Message,
  ToolActivity,
} from "../../../../packages/harness-mode/contracts";
export function ChatView({
  state,
  composer,
  header,
  footer,
  outputs,
  inputs,
  openLink,
  onLoadContent,
}: {
  state: ChatState;
  composer: ChatComposerProps;
  header?: ReactNode;
  footer?: ReactNode;
  outputs: ConversationOutput[];
  inputs?: MessageDocument[];
  openLink?: (url: string) => void;
  onLoadContent?: (item: Message | ToolActivity) => void;
}) {
  return (
    <div
      className="relative flex min-h-0 flex-1 flex-col overflow-hidden"
      data-testid="t3-chat-view"
    >
      <div className="relative min-h-0 flex-1">
        <MessagesTimeline
          identityKey={composer.draftKey}
          state={state}
          header={header}
          footer={footer}
          outputs={outputs}
          inputs={inputs}
          openLink={openLink}
          onLoadContent={onLoadContent}
        />
      </div>
      <div className="relative z-10 shrink-0 px-4 pt-2 pb-4">
        <ChatComposer {...composer} />
      </div>
    </div>
  );
}
