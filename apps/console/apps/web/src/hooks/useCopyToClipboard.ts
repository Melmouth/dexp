import { useEffect, useRef, useState } from "react";
function writeTextWithExecCommand(
  value: string,
  extraFlavors?: Readonly<Record<string, string>>,
): boolean {
  if (
    typeof document === "undefined" ||
    typeof document.execCommand !== "function"
  )
    return false;

  const textarea = document.createElement("textarea");
  textarea.value = value;
  textarea.setAttribute("readonly", "");
  textarea.setAttribute("aria-hidden", "true");
  textarea.style.position = "fixed";
  textarea.style.top = "0";
  textarea.style.left = "0";
  textarea.style.opacity = "0";
  textarea.style.fontSize = "16px";

  const previouslyFocused = document.activeElement;
  const copy = (event: ClipboardEvent) => {
    if (!extraFlavors || !event.clipboardData) return;
    event.clipboardData.setData("text/plain", value);
    for (const [type, data] of Object.entries(extraFlavors))
      event.clipboardData.setData(type, data);
    event.preventDefault();
  };
  document.body.appendChild(textarea);
  textarea.addEventListener("copy", copy);
  try {
    textarea.focus({ preventScroll: true });
    textarea.select();
    textarea.setSelectionRange(0, value.length);
    return document.execCommand("copy");
  } catch {
    return false;
  } finally {
    textarea.removeEventListener("copy", copy);
    textarea.remove();
    const restoreFocus = (previouslyFocused as { focus?: unknown } | null)
      ?.focus;
    if (typeof restoreFocus === "function") {
      restoreFocus.call(previouslyFocused);
    }
  }
}

export async function writeTextToClipboard(value: string, _target = "texte") {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(value);
      return true;
    }
  } catch {
    /* Explicit copy may use the upstream DOM fallback. */
  }
  if (writeTextWithExecCommand(value)) return true;
  throw new Error(
    "La copie n’a pas abouti. Sélectionnez le texte pour le copier.",
  );
}
export function useCopyToClipboard<T extends string = string>(
  options: {
    timeout?: number;
    onError?: (cause: unknown, format: T) => void;
  } = {},
) {
  const [isCopied, setCopied] = useState<T | null>(null);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current);
    },
    [],
  );
  return {
    isCopied,
    copyToClipboard: async (value: string, format: T) => {
      try {
        await writeTextToClipboard(value);
        setCopied(format);
        if (timer.current) clearTimeout(timer.current);
        timer.current = setTimeout(
          () => setCopied(null),
          options.timeout ?? 1200,
        );
      } catch (e) {
        options.onError?.(e, format);
        return false;
      }
    },
  };
}
