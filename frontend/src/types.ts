// The editor's model: mirrors backend/studio/autolayout.py + codegen.py (layout.json).

export type Kind = "text" | "field" | "image" | "crop" | "chart" | "table" | "cards" | "box" | "rule";
export type Role = "body" | "header" | "footer" | "hidden";
export type Slot = "left" | "center" | "right";
export type BBox = [number, number, number, number];

export interface TextStyle {
  font?: string;
  size?: number;
  weight?: number;
  italic?: boolean;
  color?: string;
  align?: "left" | "center" | "right" | "justify";
  uppercase?: boolean;
  letter_spacing?: number;
  // box / rule / table
  bg?: string | null;
  border_color?: string | null;
  border_width?: number;
  radius?: number;
  thickness?: number;
  header_bg?: string;
  header_color?: string;
  zebra?: string;
  rule_color?: string;
  card_bg?: string;
  card_border?: string;
}

export interface FieldCfg {
  path?: string;
  format?: "text" | "number" | "currency" | "percent" | "date";
  decimals?: number | string;
  currency?: string;
  currency_field?: string;
  date_format?: string;
  percent_scale?: "fraction" | "whole";
  compact?: boolean;
  empty?: string;
  prefix?: string;
  suffix?: string;
  optional?: boolean;
  placeholder?: string;
}

export interface Column extends FieldCfg {
  label?: string;
  align?: "left" | "right" | "center";
  width?: number;
}

export interface Series {
  name?: string;
  path?: string;
  field?: string;
  mark?: "bar" | "line";
  axis?: "left" | "right";
  format?: string;
  dash?: boolean;
  gaps?: "break" | "connect";
}

export interface ChartCfg {
  type?: string;
  data?: { category?: string; rows?: string; sort?: "asc" | "desc" };
  series?: Series[];
  style?: Record<string, unknown>;
}

export interface Block {
  id: string;
  page: number;
  kind: Kind;
  role: Role;
  bbox: BBox;
  slot?: Slot;
  text?: string;
  note?: string;
  anchor?: string;
  style?: TextStyle;
  field?: FieldCfg;
  image?: { path?: string; fit?: "contain" | "cover" };
  chart?: ChartCfg;
  table?: { path?: string; columns?: Column[]; empty?: string };
  cards?: {
    path?: string; image_path?: string; label_path?: string; columns?: number;
    image_height?: number; fit?: "contain" | "cover"; empty?: string; gap?: number;
  };
  detected?: { chart: string; style: Record<string, unknown>; bars?: number; lines?: number };
}

export interface PageInfo {
  number: number;
  width: number;
  height: number;
  break_before?: boolean;
  margin?: [number, number, number, number];
  background?: string;
}

export interface Layout {
  version: number;
  name?: string;
  source?: { file: string; pages: number };
  page: { width: number; height: number };
  base: { font: string; size: number; color: string };
  pages: PageInfo[];
  blocks: Block[];
  warnings?: string[];
}

export interface ProjectMeta {
  id: string;
  name: string;
  file: string;
  created: number;
  pages: number;
  warnings?: string[];
}

export interface Project {
  meta: ProjectMeta;
  layout: Layout;
  data: unknown;
  page_scale: number;
  preview_scale: number;
}

export interface BindWarning {
  level: string;
  code: string;
  path?: string;
  component?: string;
  message: string;
}

export interface PreviewResult {
  pages: number;
  shown: number;
  stamp: number;
  seconds: number;
  layout_warnings: string[];
  warnings: BindWarning[];
}

export interface TemplateInfo {
  slug: string;
  name: string;
  version?: number;
  editable: boolean;
}
