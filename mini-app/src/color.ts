import RAL from "./ral.json";

/** "RAL 7016", "7016", "#373F43" or "373F43" -> "#373f43". Nothing when there is no such code. */
export function hexOf(code: string): string | undefined {
  const text = code.trim().toUpperCase().replace(/^(RAL|РАЛ)[\s-]*/, "").replace(/^#/, "");
  const hex = (RAL as Record<string, string>)[text] ?? (/^[0-9A-F]{6}$/.test(text) ? text : undefined);
  return hex && "#" + hex.toLowerCase();
}

/** "RAL 7016" when the colour is one of them, otherwise nothing. */
export function ralOf(hex: string): string | undefined {
  const found = Object.entries(RAL).find(([, value]) => value === hex.slice(1).toUpperCase());
  return found && "RAL " + found[0];
}

export function colorToHex(color?: number[] | null): string {
  return "#" + (color && color.length >= 3 ? color : [0.8, 0.8, 0.8]).slice(0, 3)
    .map((v) => Math.round(Math.max(0, Math.min(1, v)) * 255).toString(16).padStart(2, "0")).join("");
}

export function hexToColor(hex: string, alpha: number): number[] {
  return [1, 3, 5].map((at) => parseInt(hex.slice(at, at + 2), 16) / 255).concat(alpha);
}
