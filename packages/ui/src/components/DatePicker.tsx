import React, { useId } from "react";

import { cx } from "../utils.js";

export interface DatePreset {
  label: string;
  /** ISO date string (YYYY-MM-DD). */
  value: string;
}

export interface DatePickerProps
  extends Omit<React.InputHTMLAttributes<HTMLInputElement>, "type" | "size" | "onChange"> {
  /** Visible label (required: placeholders are not labels). */
  label: string;
  value?: string;
  onChange?: (isoDate: string) => void;
  hint?: React.ReactNode;
  error?: React.ReactNode;
  hideLabel?: boolean;
  /** Optional quick-select ISO date buttons rendered below the control. */
  presets?: DatePreset[];
  fieldClassName?: string;
}

/**
 * Accessible date input following the Field contract (explicit label, hint, error,
 * ``aria-invalid``, and optional quick-select presets).
 */
export const DatePicker = React.forwardRef<HTMLInputElement, DatePickerProps>(function DatePicker(
  {
    label,
    value,
    onChange,
    hint,
    error,
    hideLabel,
    presets,
    id,
    className,
    fieldClassName,
    required,
    disabled,
    ...rest
  },
  ref,
) {
  const auto = useId();
  const controlId = id ?? `nx-date-${auto.replace(/:/g, "")}`;
  const hintId = hint ? `${controlId}-hint` : undefined;
  const errorId = error ? `${controlId}-error` : undefined;
  const describedBy = [hintId, errorId, rest["aria-describedby"]].filter(Boolean).join(" ") || undefined;

  return (
    <div className={cx("nx-field", error ? "nx-field--invalid" : null, fieldClassName)}>
      <label htmlFor={controlId} className={cx("nx-field__label", hideLabel && "nx-visually-hidden")}>
        {label}
        {required ? (
          <span className="nx-field__required" aria-hidden="true">
            {" "}
            *
          </span>
        ) : null}
      </label>
      <input
        ref={ref}
        id={controlId}
        type="date"
        value={value}
        required={required}
        disabled={disabled}
        aria-invalid={error ? true : undefined}
        aria-describedby={describedBy}
        className={cx("nx-control nx-datepicker__input", className)}
        onChange={(e) => onChange?.(e.target.value)}
        {...rest}
      />
      {presets && presets.length > 0 ? (
        <div className="nx-datepicker__presets" role="group" aria-label={`${label} quick presets`}>
          {presets.map((preset) => (
            <button
              key={`${preset.label}-${preset.value}`}
              type="button"
              disabled={disabled}
              className={cx(
                "nx-datepicker__preset",
                value === preset.value && "nx-datepicker__preset--active",
              )}
              onClick={() => onChange?.(preset.value)}
            >
              {preset.label}
            </button>
          ))}
        </div>
      ) : null}
      {hint ? (
        <p id={hintId} className="nx-field__hint">
          {hint}
        </p>
      ) : null}
      {error ? (
        <p id={errorId} className="nx-field__error">
          {error}
        </p>
      ) : null}
    </div>
  );
});
