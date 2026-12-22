export const MATTING: Record<string, string> = {
  none: "Без матировки", matting_solid: "Сплошная матировка",
  matting_stripes: "Матовые полосы", matting_logo: "Рисунок",
};

export function mattingLabel(code?: string | null) {
  return code && Object.hasOwnProperty.call(MATTING, code) ? MATTING[code] : code;
}
