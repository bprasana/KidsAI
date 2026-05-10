import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import MetricCard from "../../src/components/Admin/MetricCard";
import Sparkline from "../../src/components/Admin/Sparkline";

describe("MetricCard", () => {
  it("renders label, primary value, subline and footer", () => {
    render(
      <MetricCard
        label="DAU / WAU"
        value="42"
        subline="Window 7 days"
        footer={<span>fresh</span>}
        testId="admin-card-dau"
      />,
    );
    expect(screen.getByTestId("admin-card-dau")).toBeInTheDocument();
    // The label is the section's accessible name.
    expect(
      screen.getByRole("region", { name: /DAU \/ WAU/i }),
    ).toBeInTheDocument();
    expect(screen.getByText("42")).toBeInTheDocument();
    expect(screen.getByText(/Window 7 days/)).toBeInTheDocument();
    expect(screen.getByText(/fresh/)).toBeInTheDocument();
  });

  it("formats currency-style values via Intl.NumberFormat in callers", () => {
    const cost = new Intl.NumberFormat("en-US", {
      style: "currency",
      currency: "USD",
      minimumFractionDigits: 4,
      maximumFractionDigits: 4,
    }).format(0.0028);
    render(<MetricCard label="Gemini cost" value={cost} testId="card" />);
    expect(screen.getByTestId("card")).toHaveTextContent("$0.0028");
  });

  it("formats large integers via Intl.NumberFormat", () => {
    const formatted = new Intl.NumberFormat("en-US").format(1234);
    render(<MetricCard label="Sessions" value={formatted} testId="sessions" />);
    expect(screen.getByTestId("sessions")).toHaveTextContent("1,234");
  });

  it("renders children (e.g. a sparkline) inside the card", () => {
    render(
      <MetricCard label="DAU" value="3" testId="card-dau">
        <Sparkline
          points={[1, 2, 3, 5, 4, 7]}
          width={100}
          height={30}
          ariaLabel="seven-day sessions"
          testId="spark"
        />
      </MetricCard>,
    );
    const svg = screen.getByTestId("spark");
    expect(svg).toBeInTheDocument();
    const polyline = svg.querySelector("polyline");
    expect(polyline).not.toBeNull();
    // 6 points scaled to width 100 → 5 spans of 20px each: x ∈ {0,20,40,60,80,100}.
    const pts = polyline!.getAttribute("points") ?? "";
    const xs = pts
      .trim()
      .split(/\s+/)
      .map((p) => Number(p.split(",")[0]));
    expect(xs).toHaveLength(6);
    expect(xs[0]).toBe(0);
    expect(xs[xs.length - 1]).toBe(100);
  });

  it("Sparkline draws a flat line for empty input", () => {
    render(
      <Sparkline points={[]} width={50} height={20} testId="empty-spark" />,
    );
    const svg = screen.getByTestId("empty-spark");
    const polyline = svg.querySelector("polyline");
    expect(polyline).not.toBeNull();
    const pts = polyline!.getAttribute("points") ?? "";
    // Two coordinates, both at midline.
    expect(pts.trim().split(/\s+/).length).toBe(2);
  });
});
