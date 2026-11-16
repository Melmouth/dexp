import React, { useEffect, useState, type ReactNode } from "react";
import { Check, Copy } from "lucide-react";
import { highlightSyntax } from "./syntaxHighlighter";
import { Button } from "../ui/button";
import { cn } from "../../lib/utils";
import { writeTextToClipboard } from "../../hooks/useCopyToClipboard";
export function MarkdownCodeBlockFrame({
  as: Wrapper = "div",
  language,
  fenceTitle,
  theme,
  wrapped = true,
  title,
  actions,
  headerProps,
  children,
}: {
  as?: React.ElementType;
  language: string;
  fenceTitle: string | null;
  theme: "light" | "dark";
  wrapped?: boolean;
  title?: React.ReactNode;
  actions?: React.ReactNode;
  headerProps?: React.HTMLAttributes<HTMLDivElement>;
  children: React.ReactNode;
}) {
  return (
    <Wrapper
      dir="ltr"
      className="chat-markdown-codeblock my-[0.65rem] text-start overflow-hidden rounded-lg border border-border/70 bg-secondary leading-snug dark:border-transparent dark:bg-input/32"
      data-language={language}
      data-wrap={wrapped ? "true" : "false"}
    >
      <div
        {...headerProps}
        className={cn(
          "chat-markdown-codeblock-header flex items-center justify-between gap-2 pt-1.5 pr-1.5 pb-0 pl-3 select-none",
          headerProps?.className,
        )}
      >
        {title ?? (
          <span className="inline-flex min-w-0 items-center gap-1.5 font-mono text-2xs">
            {fenceTitle ?? language}
          </span>
        )}
        {actions}
      </div>
      {children}
    </Wrapper>
  );
}

export function MarkdownCodeBlock({
  code,
  language,
  fenceTitle = null,
  theme = "dark",
  isStreaming = false,
  children,
  canWrap = true,
  diagram = false,
  viewToggle,
}: {
  code: string;
  language: string;
  fenceTitle?: string | null;
  theme?: "light" | "dark";
  isStreaming?: boolean;
  children?: ReactNode;
  canWrap?: boolean;
  diagram?: boolean;
  viewToggle?: ReactNode;
}) {
  const [copied, setCopied] = useState(false),
    [error, setError] = useState("");
  const [highlight, setHighlight] = useState<{
    key: string;
    html: string;
  } | null>(null);
  const key = `${theme}\0${language}\0${code}`;
  useEffect(() => {
    let current = true;
    if (isStreaming || code.length > 100000 || language === "text") return;
    void highlightSyntax(code, language, theme)
      .then((html) => {
        if (current && html !== null) setHighlight({ key, html });
      })
      .catch(() => {
        // A failed optional grammar never changes or hides the original code.
      });
    return () => {
      current = false;
    };
  }, [key, isStreaming]);
  useEffect(() => {
    if (!copied) return;
    const timer = setTimeout(() => setCopied(false), 1200);
    return () => clearTimeout(timer);
  }, [copied]);
  return (
    <MarkdownCodeBlockFrame
      language={language}
      fenceTitle={fenceTitle}
      theme={theme}
      wrapped={canWrap}
      actions={
        <>
          <span>{viewToggle}</span>
          <Button
            size="icon-xs"
            variant="ghost"
            aria-label={copied ? "Code copié" : "Copier le code"}
            onClick={() => {
              void writeTextToClipboard(code)
                .then(() => {
                  setCopied(true);
                  setError("");
                })
                .catch(() => setError("La copie du code n’a pas abouti."));
            }}
          >
            {copied ? <Check /> : <Copy />}
          </Button>
        </>
      }
    >
      {children ??
        (highlight?.key === key ? (
          <div
            className="t3-highlight"
            dangerouslySetInnerHTML={{ __html: highlight.html }}
          />
        ) : (
          <pre>
            <code>{code}</code>
          </pre>
        ))}
      {error && (
        <p role="status" className="text-destructive text-xs px-3">
          {error}
        </p>
      )}
    </MarkdownCodeBlockFrame>
  );
}
