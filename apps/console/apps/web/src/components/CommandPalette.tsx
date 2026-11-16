import { useState } from "react";
import {
  CommandDialog,
  CommandDialogPopup,
  CommandList,
  CommandItem,
} from "./ui/command";
import { CommandPaletteContent } from "./CommandPaletteContent";
export function CommandPalette({
  open,
  onOpenChange,
  hasConversation,
  canAdmin = false,
  canCreate = true,
  onCommand,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  hasConversation: boolean;
  canAdmin?: boolean;
  canCreate?: boolean;
  onCommand: (
    command:
      "new" | "usage" | "cost" | "home" | "knowledge" | "admin" | "documents",
  ) => void;
}) {
  const [query, setQuery] = useState("");
  const commands = [
    { id: "home" as const, label: "Accueil" },
    ...(canCreate
      ? [{ id: "new" as const, label: "Nouvelle conversation" }]
      : []),
    {
      id: "knowledge" as const,
      label: "Connaissances · annotations et jointures",
    },
    ...(canAdmin ? [{ id: "admin" as const, label: "Administration" }] : []),
    ...(hasConversation
      ? [
          { id: "documents" as const, label: "Documents de la conversation" },
          {
            id: "usage" as const,
            label: "Utilisation de la conversation",
            shortcut: "/usage",
          },
          {
            id: "cost" as const,
            label: "Coût de la conversation",
            shortcut: "/cost",
          },
        ]
      : []),
  ];
  const visible = commands.filter((command) =>
    (command.label + " " + command.id)
      .toLocaleLowerCase()
      .includes(query.toLocaleLowerCase()),
  );
  return (
    <CommandDialog
      open={open}
      onOpenChange={(value) => {
        onOpenChange(value);
        if (!value) setQuery("");
      }}
    >
      <CommandDialogPopup aria-label="Commandes de Data Explorer">
        <CommandPaletteContent
          aria-label="Rechercher une commande"
          items={visible.map((command) => command.id)}
          filter={null}
          escapeLabel="Fermer"
          footerActionLabel="Choisir"
          inputProps={{
            "aria-label": "Rechercher une commande",
            placeholder: "Rechercher une commande…",
            value: query,
            onChange: (event) => setQuery(event.target.value),
          }}
        >
          <CommandList>
            {visible.map((command) => (
              <CommandItem
                key={command.id}
                value={command.id}
                onClick={() => {
                  onOpenChange(false);
                  setQuery("");
                  onCommand(command.id);
                }}
              >
                {command.label}
                {"shortcut" in command && (
                  <kbd className="ml-auto text-xs text-muted-foreground">
                    {command.shortcut}
                  </kbd>
                )}
              </CommandItem>
            ))}
            {!visible.length && (
              <p className="p-4 text-sm">Aucune commande correspondante.</p>
            )}
          </CommandList>
        </CommandPaletteContent>
      </CommandDialogPopup>
    </CommandDialog>
  );
}
