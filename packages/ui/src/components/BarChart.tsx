import React, { useEffect, useId, useRef, useState } from "react";

import { cx } from "../utils.js";
import { niceRange, type ChartPoint } from "./LineChart.js";

export interface BarChartProps {
  /** Short name of what is plotted; becomes the accessible name. */
  title: string;
  data: ChartPoint[];
  seriesName?: string;
  /** Optional labelled horizontal target/threshold line. */
  target?: { value: number; label: string };
  formatValue?: (value: number) => string;
  /** Height in px (default 200). */
  height?: number;
  /** Visually hidden data table for screen readers (default true). */
  dataTable?: boolean;
  className?: string;
}

const PAD = { top: 16, right: 12, bottom: 28, left: 56 };

function useContainerWidth(fallback: number) {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(fallback);
  useEffect(() => {
    const el = ref.current;
    if (!el || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver((entries) => {
      const w = Math.round(entries[0]?.contentRect.width ?? 0);
      if (w > 0) setWidth(w);
    });
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  return [ref, width] as const;
}

/**
 * Accessible vertical bar chart styled through CSS classes (no inline styles) with an
 * optional target line and a screen-reader data table.
 */
export function BarChart({
  title,
  data,
  seriesName = "Value",
  target,
  formatValue = (v) => v.toLocaleString(),
  height = 200,
  dataTable = true,
  className,
}: BarChartProps) {
  const [ref, width] = useContainerWidth(600);
  const descId = `nx-barchart-${useId().replace(/:/g, "")}`;

  const rawValues = [0, ...data.map((d) => d.value)];
  if (target) rawValues.push(target.value);
  const [min, max] = niceRange(rawValues);

  const innerW = Math.max(width - PAD.left - PAD.right, 10);
  const innerH = Math.max(height - PAD.top - PAD.bottom, 10);
  const y = (v: number) => PAD.top + (1 - (v - min) / (max - min)) * innerH;
  const zeroY = y(Math.max(min, 0));

  const ticks = [max, (max + min) / 2, min];
  const slotW = data.length > 0 ? innerW / data.length : innerW;
  const barW = Math.max(8, Math.min(48, slotW * 0.62));

  const summary =
    data.length > 0
      ? `${title}: ${data.length} bars, max ${formatValue(Math.max(...data.map((d) => d.value)))}` +
        (target ? `, target ${target.label} at ${formatValue(target.value)}` : "")
      : `${title}: no data`;

  return (
    <figure className={cx("nx-chart", className)}>
      <div ref={ref} className="nx-chart__frame">
        <svg
          role="img"
          aria-label={summary}
          aria-describedby={dataTable ? descId : undefined}
          width={width}
          height={height}
          viewBox={`0 0 ${width} ${height}`}
          className="nx-chart__svg"
        >
          {ticks.map((tick) => {
            const ty = y(tick);
            return (
              <g key={tick}>
                <line x1={PAD.left} y1={ty} x2={width - PAD.right} y2={ty} className="nx-chart__grid" />
                <text x={PAD.left - 8} y={ty + 4} textAnchor="end" className="nx-chart__axis-label">
                  {formatValue(tick)}
                </text>
              </g>
            );
          })}

          {data.map((point, idx) => {
            const cxPos = PAD.left + idx * slotW + slotW / 2;
            const barTop = Math.min(y(point.value), zeroY);
            const barH = Math.max(2, Math.abs(zeroY - y(point.value)));
            return (
              <g key={`${point.label}-${idx}`}>
                <rect
                  x={cxPos - barW / 2}
                  y={barTop}
                  width={barW}
                  height={barH}
                  rx={3}
                  className="nx-chart__bar"
                >
                  <title>{`${point.label}: ${formatValue(point.value)}`}</title>
                </rect>
                <text x={cxPos} y={height - 8} textAnchor="middle" className="nx-chart__axis-label">
                  {point.label}
                </text>
              </g>
            );
          })}

          {target ? (
            <g>
              <line
                x1={PAD.left}
                y1={y(target.value)}
                x2={width - PAD.right}
                y2={y(target.value)}
                className="nx-chart__floor"
              />
              <text x={width - PAD.right} y={y(target.value) - 4} textAnchor="end" className="nx-chart__floor-label">
                {target.label}
              </text>
            </g>
          ) : null}
        </svg>
      </div>

      <figcaption className="nx-chart__caption">
        <span className="nx-chart__legend">
          <span className="nx-chart__bar-swatch" aria-hidden="true" />
          {seriesName}
        </span>
        {target ? (
          <span className="nx-chart__legend">
            <span className="nx-chart__swatch nx-chart__swatch--floor" aria-hidden="true" />
            {target.label} ({formatValue(target.value)})
          </span>
        ) : null}
      </figcaption>

      {dataTable && data.length > 0 ? (
        <div className="nx-visually-hidden nx-chart__data">
          <table id={descId}>
            <caption>{title}</caption>
            <thead>
              <tr>
                <th scope="col">Label</th>
                <th scope="col">{seriesName}</th>
              </tr>
            </thead>
            <tbody>
              {data.map((d, i) => (
                <tr key={`${d.label}-${i}`}>
                  <th scope="row">{d.label}</th>
                  <td>{formatValue(d.value)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </figure>
  );
}
