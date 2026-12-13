import React from "react";

import { cx } from "../utils.js";

export interface BreadcrumbItem {
  label: string;
  href?: string;
  onClick?: () => void;
  current?: boolean;
}

export interface BreadcrumbProps {
  items: BreadcrumbItem[];
  /** Accessible landmark label (default "Breadcrumb"). */
  label?: string;
  className?: string;
}

/**
 * Accessible breadcrumb navigation trail. The last item (or any item with ``current``)
 * is marked with ``aria-current="page"``.
 */
export function Breadcrumb({ items, label = "Breadcrumb", className }: BreadcrumbProps) {
  return (
    <nav aria-label={label} className={cx("nx-breadcrumb", className)}>
      <ol className="nx-breadcrumb__list">
        {items.map((item, idx) => {
          const isLast = idx === items.length - 1;
          const isCurrent = item.current ?? isLast;
          return (
            <li key={`${item.label}-${idx}`} className="nx-breadcrumb__item">
              {idx > 0 ? (
                <span className="nx-breadcrumb__sep" aria-hidden="true">
                  /
                </span>
              ) : null}
              {isCurrent ? (
                <span className="nx-breadcrumb__current" aria-current="page">
                  {item.label}
                </span>
              ) : item.href ? (
                <a className="nx-breadcrumb__link" href={item.href} onClick={item.onClick}>
                  {item.label}
                </a>
              ) : (
                <button type="button" className="nx-breadcrumb__link" onClick={item.onClick}>
                  {item.label}
                </button>
              )}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
