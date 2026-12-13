import React from "react";

import { cx } from "../utils.js";

export interface PaginationProps {
  /** 1-based active page number. */
  page: number;
  /** Total number of pages (>= 1). */
  totalPages: number;
  onPageChange: (page: number) => void;
  /** Accessible landmark label (default "Pagination"). */
  label?: string;
  /** Number of sibling pages to display around the current page (default 1). */
  siblingCount?: number;
  className?: string;
}

type PageSlot = number | "ellipsis";

function buildSlots(page: number, totalPages: number, siblingCount: number): PageSlot[] {
  const safeTotal = Math.max(1, Math.floor(totalPages));
  const safeCurrent = Math.min(Math.max(1, Math.floor(page)), safeTotal);
  const maxVisible = siblingCount * 2 + 5;
  if (safeTotal <= maxVisible) {
    return Array.from({ length: safeTotal }, (_, i) => i + 1);
  }
  const left = Math.max(safeCurrent - siblingCount, 2);
  const right = Math.min(safeCurrent + siblingCount, safeTotal - 1);
  const slots: PageSlot[] = [1];
  if (left > 2) slots.push("ellipsis");
  for (let p = left; p <= right; p += 1) slots.push(p);
  if (right < safeTotal - 1) slots.push("ellipsis");
  slots.push(safeTotal);
  return slots;
}

/**
 * Accessible pagination bar with previous/next controls, ellipsis compression, and
 * ``aria-current="page"`` on the active page.
 */
export function Pagination({
  page,
  totalPages,
  onPageChange,
  label = "Pagination",
  siblingCount = 1,
  className,
}: PaginationProps) {
  const safeTotal = Math.max(1, Math.floor(totalPages));
  const current = Math.min(Math.max(1, Math.floor(page)), safeTotal);
  const slots = buildSlots(current, safeTotal, siblingCount);

  return (
    <nav aria-label={label} className={cx("nx-pagination", className)}>
      <ul className="nx-pagination__list">
        <li>
          <button
            type="button"
            className="nx-pagination__btn"
            aria-label="Previous page"
            disabled={current <= 1}
            onClick={() => onPageChange(current - 1)}
          >
            Prev
          </button>
        </li>
        {slots.map((slot, idx) =>
          slot === "ellipsis" ? (
            <li key={`ellipsis-${idx}`} className="nx-pagination__ellipsis" aria-hidden="true">
              ...
            </li>
          ) : (
            <li key={slot}>
              <button
                type="button"
                className={cx("nx-pagination__btn", slot === current && "nx-pagination__btn--active")}
                aria-label={`Page ${slot}`}
                aria-current={slot === current ? "page" : undefined}
                onClick={() => {
                  if (slot !== current) onPageChange(slot);
                }}
              >
                {slot}
              </button>
            </li>
          ),
        )}
        <li>
          <button
            type="button"
            className="nx-pagination__btn"
            aria-label="Next page"
            disabled={current >= safeTotal}
            onClick={() => onPageChange(current + 1)}
          >
            Next
          </button>
        </li>
      </ul>
    </nav>
  );
}
