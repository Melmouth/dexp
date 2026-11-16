import { useEffect, useId, useRef, useState } from "react";
import { EditorContent, useEditor } from "@tiptap/react";
import StarterKit from "@tiptap/starter-kit";
import { cn } from "../lib/utils";
import {
  documentMention,
  matchingDocuments,
  mentionQuery,
} from "../../../../packages/harness-mode/document-mentions";
import {
  formatBytes,
  type ConversationDocument,
} from "../../../../packages/harness-mode/documents";
export type ComposerPromptEditorProps = {
  value: string;
  onChange: (value: string) => void;
  onSubmit: () => void;
  disabled?: boolean;
  ariaLabel?: string;
  placeholder?: string;
  draftKey: string;
  documents?: ConversationDocument[];
  onDocumentReference?: (document: ConversationDocument) => void;
};
const documentFor = (text: string) => ({
  type: "doc",
  content: text.split("\n").map((line) => ({
    type: "paragraph",
    ...(line ? { content: [{ type: "text", text: line }] } : {}),
  })),
});
/** T3 Tiptap editor reduced to the business prompt port. Source/file/citation nodes are excluded. */
export default function ComposerPromptEditor({
  value,
  onChange,
  onSubmit,
  disabled = false,
  ariaLabel = "Message",
  placeholder = "Écrivez un message…",
  draftKey,
  documents = [],
  onDocumentReference,
}: ComposerPromptEditorProps) {
  const callbacks = useRef({ onChange, onSubmit, disabled });
  callbacks.current = { onChange, onSubmit, disabled };
  const submitting = useRef(false);
  const [mention, setMention] = useState<{
    from: number;
    to: number;
    query: string;
  } | null>(null);
  const [highlighted, setHighlighted] = useState(0);
  const mentionListId = useId();
  const suggestions = mention
    ? matchingDocuments(documents, mention.query).slice(0, 8)
    : [];
  const mentionRef = useRef({
    mention,
    suggestions,
    highlighted,
    select: (_document: ConversationDocument) => {},
  });
  const updateMention = (editor: import("@tiptap/react").Editor) => {
    const { selection } = editor.state;
    if (!selection.empty) {
      setMention(null);
      return;
    }
    const before = editor.state.doc.textBetween(
      selection.$from.start(),
      selection.from,
      "\n",
    );
    const found = mentionQuery(before);
    setMention(
      found
        ? {
            from: selection.from - found.length,
            to: selection.from,
            query: found.query,
          }
        : null,
    );
    setHighlighted(0);
  };
  const editor = useEditor({
    immediatelyRender: false,
    extensions: [
      StarterKit.configure({
        bold: false,
        italic: false,
        strike: false,
        blockquote: false,
        bulletList: false,
        orderedList: false,
        codeBlock: false,
        code: false,
        heading: false,
        horizontalRule: false,
        link: false,
      }),
    ],
    content: documentFor(value),
    editable: !disabled,
    editorProps: {
      attributes: {
        "data-testid": "composer-editor",
        role: "textbox",
        "aria-multiline": "true",
        "aria-label": ariaLabel,
        "data-placeholder": placeholder,
        class:
          "tiptap ProseMirror min-h-16 max-h-64 overflow-auto whitespace-pre-wrap px-3 pt-3 pb-2 outline-none",
      },
      handleKeyDown: (_view, event) => {
        const current = mentionRef.current;
        if (current.mention && !event.isComposing && event.keyCode !== 229) {
          if (event.key === "Escape") {
            event.preventDefault();
            setMention(null);
            return true;
          }
          if (
            current.suggestions.length &&
            ["ArrowDown", "ArrowUp"].includes(event.key)
          ) {
            event.preventDefault();
            setHighlighted(
              (index) =>
                (index +
                  (event.key === "ArrowDown" ? 1 : -1) +
                  current.suggestions.length) %
                current.suggestions.length,
            );
            return true;
          }
          if (
            current.suggestions.length &&
            ["Enter", "Tab"].includes(event.key) &&
            !event.shiftKey
          ) {
            event.preventDefault();
            current.select(
              current.suggestions[current.highlighted] ??
                current.suggestions[0]!,
            );
            return true;
          }
          if (event.key === "Enter" && !event.shiftKey) {
            event.preventDefault();
            return true;
          }
        }
        if (event.key !== "Enter" || event.shiftKey || event.altKey)
          return false;
        if (event.isComposing || event.keyCode === 229) return false;
        event.preventDefault();
        if (
          !event.isComposing &&
          event.keyCode !== 229 &&
          !event.repeat &&
          !callbacks.current.disabled &&
          !submitting.current
        ) {
          submitting.current = true;
          callbacks.current.onSubmit();
          queueMicrotask(() => {
            submitting.current = false;
          });
        }
        return true;
      },
      handlePaste: (view, event) => {
        const text = event.clipboardData?.getData("text/plain");
        if (text == null) return false;
        event.preventDefault();
        view.dispatch(view.state.tr.insertText(text));
        return true;
      },
      handleDrop: (_view, event) => Boolean(event.dataTransfer?.files.length),
    },
    onUpdate: ({ editor }) => {
      callbacks.current.onChange(editor.getText({ blockSeparator: "\n" }));
      updateMention(editor);
    },
    onSelectionUpdate: ({ editor }) => updateMention(editor),
  });
  const selectDocument = (document: ConversationDocument) => {
    if (
      !editor ||
      !mention ||
      disabled ||
      document.extraction_status !== "ready"
    )
      return;
    onDocumentReference?.(document);
    editor
      .chain()
      .focus()
      .insertContentAt(
        { from: mention.from, to: mention.to },
        { type: "text", text: documentMention(document.name) + " " },
      )
      .run();
    setMention(null);
  };
  mentionRef.current = {
    mention,
    suggestions,
    highlighted,
    select: selectDocument,
  };
  useEffect(() => {
    if (!editor || editor.isDestroyed) return;
    const element = editor.view.dom;
    element.setAttribute("aria-autocomplete", "list");
    if (mention) {
      element.setAttribute("aria-controls", mentionListId);
      if (suggestions[highlighted])
        element.setAttribute(
          "aria-activedescendant",
          `${mentionListId}-${highlighted}`,
        );
      else element.removeAttribute("aria-activedescendant");
    } else {
      element.removeAttribute("aria-controls");
      element.removeAttribute("aria-activedescendant");
    }
  }, [editor, mention, highlighted, suggestions.length, mentionListId]);
  useEffect(() => {
    editor?.setEditable(!disabled, false);
  }, [editor, disabled]);
  useEffect(() => {
    if (editor && editor.getText({ blockSeparator: "\n" }) !== value)
      editor.commands.setContent(documentFor(value), { emitUpdate: false });
  }, [editor, value, draftKey]);
  useEffect(() => {
    if (
      editor &&
      matchMedia("(pointer: fine)").matches &&
      !document.querySelector('[role="dialog"]')
    )
      editor.commands.focus("end");
  }, [editor, draftKey]);
  return (
    <div
      className={cn(
        "relative flow-root font-(family-name:--font-composer,var(--font-sans)) text-(length:--font-size-prompt,var(--text-sm))",
      )}
    >
      {!value && (
        <span className="composer-placeholder" aria-hidden="true">
          {placeholder}
        </span>
      )}
      <EditorContent editor={editor} />
      {mention && !disabled && (
        <div
          id={mentionListId}
          className="document-mention-popup"
          role="listbox"
          aria-label="Documents à référencer"
        >
          {suggestions.length ? (
            suggestions.map((document, index) => (
              <button
                type="button"
                role="option"
                id={`${mentionListId}-${index}`}
                key={document.id}
                aria-selected={index === highlighted}
                disabled={document.extraction_status !== "ready"}
                onMouseDown={(event) => event.preventDefault()}
                onClick={() => selectDocument(document)}
              >
                <span>{document.name}</span>
                <small>
                  {document.format.toUpperCase()} ·{" "}
                  {formatBytes(document.bytes)} ·{" "}
                  {new Date(document.created_at * 1000).toLocaleString("fr-FR")}
                  {document.extraction_status !== "ready"
                    ? " · Lecture en cours"
                    : ""}
                </small>
              </button>
            ))
          ) : (
            <p role="status">Aucun document correspondant.</p>
          )}
        </div>
      )}
    </div>
  );
}
