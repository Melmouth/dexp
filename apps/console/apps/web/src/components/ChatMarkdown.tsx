import {
  memo,
  useEffect,
  useMemo,
  useRef,
  useState,
  createContext,
  use,
  type ComponentProps,
  type ReactNode,
} from "react";
import {
  CHAT_MARKDOWN_REHYPE_PLUGINS,
  CHAT_MARKDOWN_REMARK_PLUGINS,
} from "../../../../packages/shared/src/markdownPipeline";
import { createMarkdownRenderer } from "./chat/markdownRenderer";
import { splitMarkdownBlocks } from "./chat/markdownStreamBlocks";
import { MarkdownCodeBlock } from "./chat/MarkdownCodeBlock";
import { MarkdownMermaidCodeBlock } from "./chat/MarkdownMermaidCodeBlock";
import { MarkdownTable } from "./chat/MarkdownTable";
import { safeLink } from "../../../../packages/harness-mode/presentation";
import { chatMarkdownClipboardPayload } from "../markdown-clipboard";
import {
  extractPreCodeMeta,
  presentFenceTitle,
  isClosedCodeFence,
} from "./chat/MarkdownCodeBlock.logic";
import { cn } from "../lib/utils";
import { DiagramViewer } from "../harness-mode/DiagramViewer";
import type { ConversationDocumentLink } from "../../../../packages/harness-mode/document-links";

type ChatMarkdownProps = {
  text: string;
  isStreaming?: boolean;
  theme?: "light" | "dark";
  className?: string;
  openLink?: (url: string) => void;
  resolveDocumentLink?: (
    href: string,
    taskId?: string,
  ) => ConversationDocumentLink;
  documentTaskId?: string;
  onError?: (message: string) => void;
};
function plain(node: ReactNode): string {
  if (typeof node === "string" || typeof node === "number") return String(node);
  if (Array.isArray(node)) return node.map(plain).join("");
  if (node && typeof node === "object" && "props" in node)
    return plain((node as { props: { children?: ReactNode } }).props.children);
  return "";
}
const BlockContext = createContext({ source: "", streaming: false });
/** Upstream incremental renderer, with host actions replaced by explicit display ports. */
export default memo(function ChatMarkdown({
  text,
  isStreaming = false,
  theme = "dark",
  className,
  openLink,
  resolveDocumentLink,
  documentTaskId,
  onError,
}: ChatMarkdownProps) {
  const root = useRef<HTMLDivElement>(null);
  const [expanded, setExpanded] = useState<{
    url: string;
    snapshot: Blob;
  } | null>(null);
  const trigger = useRef<HTMLElement | null>(null);
  useEffect(() => {
    return () => {
      if (expanded) URL.revokeObjectURL(expanded.url);
    };
  }, [expanded]);
  const components = useMemo(
    () => ({
      a: ({ href, children }: ComponentProps<"a">) => {
        const document = href
          ? resolveDocumentLink?.(href, documentTaskId)
          : undefined;
        if (document === null)
          return (
            <span title="Document indisponible dans cette conversation.">
              {children}
            </span>
          );
        if (document)
          return (
            <a href={document.url} download={document.name ?? ""}>
              {children}
            </a>
          );
        const url = href
          ? safeLink(
              href,
              typeof window === "undefined"
                ? "https://local.invalid"
                : window.location.origin,
            )
          : null;
        return url ? (
          <a
            href={url}
            target="_blank"
            rel="noopener noreferrer"
            onClick={
              openLink
                ? (event) => {
                    event.preventDefault();
                    openLink(url);
                  }
                : undefined
            }
          >
            {children}
          </a>
        ) : (
          <span>{children}</span>
        );
      },
      img: ({ alt }: ComponentProps<"img">) => (
        <span className="text-muted-foreground">
          {alt ? `Image : ${alt}` : "Image externe non chargée"}
        </span>
      ),
      table: ({ children }: ComponentProps<"table">) => (
        <MarkdownTable>{children}</MarkdownTable>
      ),
      input: ({ checked }: ComponentProps<"input">) => (
        <input
          type="checkbox"
          checked={Boolean(checked)}
          disabled
          aria-label="Élément de liste"
        />
      ),
      pre: function Pre({
        children,
        node,
      }: ComponentProps<"pre"> & { node?: unknown }) {
        const block = use(BlockContext);
        const element = children as {
          props?: { children?: ReactNode; className?: string };
        };
        const code = plain(element?.props?.children).replace(/\n$/, "");
        const language =
          /language-([^\s]+)/.exec(element?.props?.className ?? "")?.[1] ??
          "text";
        const fenceTitle = presentFenceTitle(extractPreCodeMeta(node));
        if (language === "mermaid")
          return (
            <MarkdownMermaidCodeBlock
              code={code}
              fenceTitle={fenceTitle}
              theme={theme}
              isStreaming={
                block.streaming &&
                !isClosedCodeFence(
                  node as Parameters<typeof isClosedCodeFence>[0],
                  block.source,
                  code,
                )
              }
              onExpand={(url, snapshot) => {
                trigger.current = document.activeElement as HTMLElement;
                setExpanded({ url, snapshot });
              }}
            >
              <pre>
                <code>{code}</code>
              </pre>
            </MarkdownMermaidCodeBlock>
          );
        return (
          <MarkdownCodeBlock
            code={code}
            language={language}
            fenceTitle={fenceTitle}
            theme={theme}
            isStreaming={block.streaming}
          />
        );
      },
    }),
    [theme, openLink, resolveDocumentLink, documentTaskId],
  );
  const render = useMemo(
    () =>
      createMarkdownRenderer({
        remarkPlugins: CHAT_MARKDOWN_REMARK_PLUGINS,
        rehypePlugins: CHAT_MARKDOWN_REHYPE_PLUGINS,
        components,
        urlTransform: (url) =>
          resolveDocumentLink?.(url, documentTaskId) !== undefined
            ? url
            : (safeLink(
                url,
                typeof window === "undefined"
                  ? "https://local.invalid"
                  : window.location.origin,
              ) ?? ""),
      }),
    [components],
  );
  const blocks = isStreaming
    ? (splitMarkdownBlocks(text) ?? [text])
    : (splitMarkdownBlocks(text) ?? [text]);
  return (
    <div
      ref={root}
      className={cn(
        "chat-markdown w-full min-w-0 [overflow-wrap:anywhere] [word-break:break-word] text-sm leading-relaxed text-foreground",
        className,
      )}
      data-streaming={isStreaming ? "" : undefined}
      onCopy={(event) => {
        const selection = window.getSelection();
        if (
          !selection ||
          selection.isCollapsed ||
          !root.current?.contains(selection.anchorNode)
        )
          return;
        const payload = chatMarkdownClipboardPayload(selection);
        if (payload && event.clipboardData) {
          event.preventDefault();
          event.clipboardData.setData("text/plain", payload.text);
          event.clipboardData.setData("text/html", payload.html);
        }
      }}
    >
      {blocks.map((source, index) => (
        <MarkdownSource
          key={index}
          source={source}
          render={render}
          cache={!isStreaming || index < blocks.length - 1}
          streaming={isStreaming && index === blocks.length - 1}
        />
      ))}
      {expanded && (
        <DiagramViewer
          src={expanded.url}
          snapshot={expanded.snapshot}
          onClose={() => {
            setExpanded(null);
            if (trigger.current?.isConnected)
              trigger.current.focus({ preventScroll: true });
          }}
        />
      )}
    </div>
  );
});
const MarkdownSource = memo(function MarkdownSource({
  source,
  render,
  cache,
  streaming,
}: {
  source: string;
  render: ReturnType<typeof createMarkdownRenderer>;
  cache: boolean;
  streaming: boolean;
}) {
  const value = useMemo(() => ({ source, streaming }), [source, streaming]);
  return <BlockContext value={value}>{render(source, cache)}</BlockContext>;
});
