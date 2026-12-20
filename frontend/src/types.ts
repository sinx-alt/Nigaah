export type StateName = "Punjab" | "Uttarakhand" | "Odisha";
export type Sensor = "modis" | "viirs" | "merged";
export type Tab = "Map" | "Burning Calendar" | "Anomaly" | "Method";
export type Filters = { modis: number; viirs: string[]; kind: string };
export type Coverage = { days: number; total_days: number; low: boolean };
export type Month = {
  year: number; month: number;
  modis: number | null; viirs: number | null; merged: number | null;
  coverage: Record<Sensor, Coverage>;
};
export type Geometry = { type: string; coordinates: number[][][] | number[][][][] };
export type Boundary = { features: { geometry: Geometry }[] };
export type Region = { name: StateName; boundary: Boundary };
export type Cell = { latitude: number; longitude: number; count: number };
export type Summary = Record<Sensor, number | null> & {
  total_days: number; coverage_days: Record<"modis" | "viirs", number>;
};
export type Analysis = {
  current: number | null; median: number | null; p10: number | null;
  p90: number | null; p95: number | null; deviation_percent: number | null;
  class: string | null; insufficient_baseline: boolean; warning: string | null;
  years_used: number[]; coverage: Coverage | null; why: string;
};
export type Provenance = {
  years: number[]; files: { file: string; sensor: string; year: number; rows: number }[];
  source: string; method: string;
};
