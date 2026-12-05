import { useEffect, useId, useRef, useState } from "react";
import { Info } from "lucide-react";

export interface InfoTooltipProps {
  text: string;
  label: string;
}

/**
 * Subtle, neutral accessible tooltip trigger supporting hover, keyboard focus,
 * and click/tap without visually competing as a prominent button.
 */
export function InfoTooltip({ text, label }: InfoTooltipProps) {
  const [hoverOrFocus, setHoverOrFocus] = useState(false);
  const [pinned, setPinned] = useState(false);
  const containerRef = useRef<HTMLSpanElement | null>(null);
  const tooltipId = useId();

  const isOpen = hoverOrFocus || pinned;

  useEffect(() => {
    if (!pinned) {
      return undefined;
    }
    const onPointerDown = (e: MouseEvent) => {
      if (
        containerRef.current &&
        !containerRef.current.contains(e.target as Node)
      ) {
        setPinned(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setPinned(false);
        setHoverOrFocus(false);
      }
    };
    window.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [pinned]);

  return (
    <span
      ref={containerRef}
      className="vg-info-tip"
      onMouseEnter={() => setHoverOrFocus(true)}
      onMouseLeave={() => setHoverOrFocus(false)}
    >
      <button
        type="button"
        className="vg-info-tip-trigger"
        aria-label={label}
        aria-expanded={isOpen}
        aria-describedby={isOpen ? tooltipId : undefined}
        onFocus={() => setHoverOrFocus(true)}
        onBlur={() => setHoverOrFocus(false)}
        onClick={() => setPinned((prev) => !prev)}
      >
        <Info size={13} aria-hidden="true" />
      </button>
      {isOpen && (
        <span id={tooltipId} role="tooltip" className="vg-info-tip-popover">
          {text}
        </span>
      )}
    </span>
  );
}
