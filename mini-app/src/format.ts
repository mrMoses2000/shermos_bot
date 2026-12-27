export const ZONE = "Asia/Bishkek";
const DAY = 86400000;

export function plural(n: number, one: string, few: string, many: string): string {
  const tens = n % 100;
  const last = n % 10;
  if (last === 1 && tens !== 11) return one;
  return last >= 2 && last <= 4 && (tens < 12 || tens > 14) ? few : many;
}

/** YYYY-MM-DD in the working time zone. */
export function dateKey(value: string | number, zone = ZONE): string {
  return new Date(value).toLocaleDateString("en-CA", { timeZone: zone });
}

export function clock(value: string | number, zone = ZONE): string {
  return new Date(value).toLocaleTimeString("ru-RU", {
    hour: "2-digit", minute: "2-digit", hour12: false, timeZone: zone,
  });
}

export function dayLabel(value: string | number, zone = ZONE, now = Date.now()): string {
  const date = new Date(value).toLocaleDateString("ru-RU", { day: "numeric", month: "long", timeZone: zone });
  const key = dateKey(value, zone);
  if (key === dateKey(now, zone)) return `Сегодня, ${date}`;
  if (key === dateKey(now + DAY, zone)) return `Завтра, ${date}`;
  const weekday = new Date(value).toLocaleDateString("ru-RU", { weekday: "long", timeZone: zone });
  return `${weekday[0].toUpperCase()}${weekday.slice(1)}, ${date}`;
}

/** The same label inside a sentence. */
export function dayInText(...args: Parameters<typeof dayLabel>): string {
  const label = dayLabel(...args);
  return label[0].toLowerCase() + label.slice(1);
}

/** «сегодня, 14:03», «25 декабря, 09:10»: short, because a name stands beside it on a phone. */
export function moment(at: string, zone = ZONE): string {
  const day = dateKey(at, zone) === dateKey(Date.now(), zone) ? "сегодня"
    : new Date(at).toLocaleDateString("ru-RU", { day: "numeric", month: "long", timeZone: zone });
  return `${day}, ${clock(at, zone)}`;
}

export function span(ms: number): string {
  const minutes = Math.max(1, Math.round(ms / 60000));
  if (minutes < 60) return `${minutes}\u00a0мин`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  if (hours < 24) return rest ? `${hours}\u00a0ч ${rest}\u00a0мин` : `${hours}\u00a0ч`;
  const days = Math.round(hours / 24);
  return `${days} ${plural(days, "день", "дня", "дней")}`;
}

export function amount(value: number | null | undefined, currency: string): string {
  if (value == null || !Number.isFinite(Number(value))) return "—";
  const digits = Number.isInteger(Number(value)) ? 0 : 2;
  return `${Number(value).toLocaleString("ru-RU", { minimumFractionDigits: digits, maximumFractionDigits: digits })} ${currency}`;
}

export function digits(phone: string | number | undefined | null): string {
  return String(phone ?? "").replace(/\D/g, "");
}
