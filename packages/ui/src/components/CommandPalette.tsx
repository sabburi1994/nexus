import React, { useEffect, useId, useMemo, useRef, useState } from "react";

import { cx } from "../utils.js";

export interface CommandItem {
  id: string;
  label: string;
  description?: string;
  group?: string;
  shortcut?: string;
  keywords?: string[];
  disabled?: boolean;
  onSelect: () => void;
}

export interface CommandPaletteProps {
  open: boolean;
  onClose: () => void;
  /** Optional handler to open the palette with Cmd/Ctrl+K. */
  onOpen?: () => void;
  items: CommandItem[];
  title?: string;
  placeholder?: string;
  emptyLabel?: string;
  className?: string;
}

function CommandPaletteDialog({
  onClose,
  items,
  title,
  placeholder,
  emptyLabel,
  className,
}: Omit<CommandPaletteProps, "open" | "onOpen"> & {
  title: string;
  placeholder: string;
  emptyLabel: string;
}) {
  const [query, setQuery] = useState("");
  const [activeIndex, setActiveIndex] = useState(0);
  const inputRef = useRef<HTMLInputElement>(null);
  const idBase = `nx-cmd-${useId().replace(/:/g, "")}`;
  const titleId = `${idBase}-title`;
  const listId = `${idBase}-list`;

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return items;
    return items.filter((item) => {
      const hay = [item.label, item.description ?? "", item.group ?? "", ...(item.keywords ?? [])]
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });
  }, [items, query]);

  useEffect(() => {
    inputRef.current?.focus();
  }, []);

  useEffect(() => {
    const onEscape = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener("keydown", onEscape);
    return () => window.removeEventListener("keydown", onEscape);
  }, [onClose]);

  const safeIndex = filtered.length > 0 ? Math.min(activeIndex, filtered.length - 1) : 0;
  const activeItem = filtered[safeIndex];
  const activeOptionId = activeItem ? `${idBase}-opt-${activeItem.id}` : undefined;

  const runItem = (item: CommandItem | undefined) => {
    if (!item || item.disabled) return;
    item.onSelect();
    onClose();
  };

  const onInputKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Escape") {
      e.preventDefault();
      onClose();
    } else if (e.key === "ArrowDown" && filtered.length > 0) {
      e.preventDefault();
      setActiveIndex((prev) => (prev + 1) % filtered.length);
    } else if (e.key === "ArrowUp" && filtered.length > 0) {
      e.preventDefault();
      setActiveIndex((prev) => (prev - 1 + filtered.length) % filtered.length);
    } else if (e.key === "Enter" && filtered.length > 0) {
      e.preventDefault();
      runItem(filtered[safeIndex]);
    }
  };

  return (
    <div className="nx-cmd__backdrop">
      <div role="dialog" aria-modal="true" aria-labelledby={titleId} className={cx("nx-cmd", className)}>
        <div className="nx-cmd__header">
          <h2 id={titleId} className="nx-visually-hidden">
            {title}
          </h2>
          <label htmlFor={`${idBase}-input`} className="nx-visually-hidden">
            {title}
          </label>
          <input
            ref={inputRef}
            id={`${idBase}-input`}
            type="search"
            role="combobox"
            aria-expanded="true"
            aria-controls={listId}
            aria-activedescendant={activeOptionId}
            aria-autocomplete="list"
            value={query}
            onChange={(e) => {
              setQuery(e.target.value);
              setActiveIndex(0);
            }}
            onKeyDown={onInputKeyDown}
            placeholder={placeholder}
            className="nx-cmd__input"
          />
          <button type="button" className="nx-btn nx-btn--quiet nx-btn--sm" onClick={onClose}>
            Close
          </button>
        </div>

        <ul id={listId} role="listbox" aria-label={title} className="nx-cmd__list">
          {filtered.length === 0 ? (
            <li className="nx-cmd__empty" role="option" aria-selected="false" aria-disabled="true">
              {emptyLabel}
            </li>
          ) : (
            filtered.map((item, idx) => {
              const isSelected = idx === safeIndex;
              return (
                <li
                  key={item.id}
                  id={`${idBase}-opt-${item.id}`}
                  role="option"
                  aria-selected={isSelected}
                  aria-disabled={item.disabled ? true : undefined}
                  className={cx(
                    "nx-cmd__option",
                    isSelected && "nx-cmd__option--active",
                    item.disabled && "nx-cmd__option--disabled",
                  )}
                >
                  <button
                    type="button"
                    tabIndex={-1}
                    disabled={item.disabled}
                    className="nx-cmd__option-btn"
                    onMouseEnter={() => setActiveIndex(idx)}
                    onClick={() => runItem(item)}
                  >
                    <span className="nx-cmd__option-main">
                      <span className="nx-cmd__label">{item.label}</span>
                      {item.description ? <span className="nx-cmd__desc">{item.description}</span> : null}
                    </span>
                    <span className="nx-cmd__meta">
                      {item.group ? <span className="nx-cmd__group">{item.group}</span> : null}
                      {item.shortcut ? <kbd className="nx-cmd__kbd">{item.shortcut}</kbd> : null}
                    </span>
                  </button>
                </li>
              );
            })
          )}
        </ul>
      </div>
    </div>
  );
}

/**
 * Keyboard-first modal command palette with live filtering, ArrowUp/ArrowDown/Enter/Escape
 * navigation, and optional Cmd+K / Ctrl+K shortcut support.
 */
export function CommandPalette({
  open,
  onClose,
  onOpen,
  items,
  title = "Command palette",
  placeholder = "Type a command or search...",
  emptyLabel = "No matching commands.",
  className,
}: CommandPaletteProps) {
  useEffect(() => {
    if (!onOpen) return;
    const onGlobalKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        if (open) onClose();
        else onOpen();
      }
    };
    window.addEventListener("keydown", onGlobalKey);
    return () => window.removeEventListener("keydown", onGlobalKey);
  }, [open, onOpen, onClose]);

  if (!open) return null;

  return (
    <CommandPaletteDialog
      onClose={onClose}
      items={items}
      title={title}
      placeholder={placeholder}
      emptyLabel={emptyLabel}
      className={className}
    />
  );
}
