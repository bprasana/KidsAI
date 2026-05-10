import { useMemo } from "react";

// Phase 9.2 — pure-SVG sparkline. Zero runtime deps; accessible via aria-label.
//
// The component plots `points` as a polyline scaled to fill `width` x `height`.
// When fewer than two finite points are supplied, a flat baseline is drawn so
// the card never collapses and downstream callers don't need to special-case
// the empty state.

export interface SparklineProps {
  points: ReadonlyArray<number>;
  width?: number;
  height?: number;
  strokeColor?: string;
  fillColor?: string;
  ariaLabel?: string;
  testId?: string;
}

interface ScaledPoint {
  x: number;
  y: number;
}

function toScaledPoints(
  values: ReadonlyArray<number>,
  width: number,
  height: number,
): ScaledPoint[] {
  const finite = values.filter((v): v is number => Number.isFinite(v));
  if (finite.length === 0) {
    const midY = height / 2;
    return [
      { x: 0, y: midY },
      { x: width, y: midY },
    ];
  }
  if (finite.length === 1) {
    const midY = height / 2;
    return [
      { x: 0, y: midY },
      { x: width, y: midY },
    ];
  }
  const min = Math.min(...finite);
  const max = Math.max(...finite);
  const span = max - min || 1; // avoid divide-by-zero on flat data
  const stepX = finite.length > 1 ? width / (finite.length - 1) : width;
  return finite.map((v, i) => {
    const x = i * stepX;
    const yNorm = (v - min) / span; // 0..1
    // SVG y grows downward; invert + leave ~10% padding so stroke is visible.
    const padding = height * 0.1;
    const usable = height - padding * 2;
    const y = padding + (1 - yNorm) * usable;
    return { x, y };
  });
}

export default function Sparkline({
  points,
  width = 120,
  height = 36,
  strokeColor = "#3b82f6",
  fillColor = "rgba(59, 130, 246, 0.12)",
  ariaLabel,
  testId,
}: SparklineProps) {
  const scaled = useMemo(
    () => toScaledPoints(points, width, height),
    [points, width, height],
  );

  const polylinePoints = scaled.map((p) => `${p.x},${p.y}`).join(" ");
  const last = scaled[scaled.length - 1];

  // Build a closed area underneath the line so the sparkline reads even at
  // small sizes. Uses the same stroke colour with a much lower alpha.
  const areaPath = (() => {
    if (scaled.length === 0) return "";
    const first = scaled[0];
    const segments = scaled.map((p) => `L ${p.x} ${p.y}`).join(" ");
    return `M ${first.x} ${height} ${segments} L ${last?.x ?? width} ${height} Z`;
  })();

  return (
    <svg
      role="img"
      aria-label={ariaLabel ?? "Sparkline"}
      viewBox={`0 0 ${width} ${height}`}
      width={width}
      height={height}
      preserveAspectRatio="none"
      data-testid={testId}
      style={{ display: "block", maxWidth: "100%" }}
    >
      {areaPath && <path d={areaPath} fill={fillColor} stroke="none" />}
      <polyline
        fill="none"
        stroke={strokeColor}
        strokeWidth={1.5}
        strokeLinecap="round"
        strokeLinejoin="round"
        points={polylinePoints}
      />
      {last && (
        <circle cx={last.x} cy={last.y} r={2} fill={strokeColor} />
      )}
    </svg>
  );
}
