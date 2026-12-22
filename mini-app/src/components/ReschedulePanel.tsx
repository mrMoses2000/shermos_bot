import { useEffect, useState } from "react";
import { apiGet, type ApiAuth } from "../api/client";
import { clock, dateKey } from "../format";

const DAY = 86400000;
const PARTS: Array<[string, (hour: number) => boolean]> = [
  ["Утро", (hour) => hour < 12],
  ["День", (hour) => hour >= 12 && hour < 16],
  ["Вечер", (hour) => hour >= 16],
];

function workingDays(zone: string, now = Date.now()) {
  // The last visit starts at 19:00, so in the evening the list starts from tomorrow.
  const skip = Number(clock(now, zone).slice(0, 2)) >= 19 ? 1 : 0;
  return Array.from({ length: 15 - skip }, (_, i) => dateKey(now + (i + skip) * DAY, zone))
    .filter((key) => new Date(key + "T12:00:00Z").getUTCDay() !== 0)
    .map((key) => {
      const noon = new Date(key + "T12:00:00Z");
      return {
        key,
        weekday: noon.toLocaleDateString("ru-RU", { weekday: "short", timeZone: "UTC" }),
        date: noon.toLocaleDateString("ru-RU", { day: "numeric", month: "short", timeZone: "UTC" }).replace(".", ""),
      };
    });
}

type Props = {
  initData?: ApiAuth;
  zone: string;
  busy: boolean;
  onPropose: (date: string, time: string) => void;
};

/** Only free slots are shown, so the master cannot offer a time that is already taken. */
export default function ReschedulePanel({ initData, zone, busy, onPropose }: Props) {
  const [days] = useState(() => workingDays(zone));
  const [day, setDay] = useState(days[0].key);
  const [slots, setSlots] = useState<string[] | null>(null);
  const [failed, setFailed] = useState(!initData);
  const [time, setTime] = useState("");

  useEffect(() => {
    if (!initData) return;
    let ignore = false;
    setSlots(null);
    setTime("");
    apiGet<{ slots?: string[] }>("/api/measurements/slots/" + day, initData)
      .then((data) => { if (!ignore) { setSlots(Array.isArray(data.slots) ? data.slots : []); setFailed(false); } })
      .catch(() => { if (!ignore) setFailed(true); });
    return () => { ignore = true; };
  }, [day, initData]);

  if (failed) {
    return (
      <form className="move" onSubmit={(event) => {
        event.preventDefault();
        const [date, at] = String(new FormData(event.currentTarget).get("slot")).split("T");
        onPropose(date, at);
      }}>
        <p className="note">Свободное время не загрузилось. Введите дату и время вручную.</p>
        <input className="form-input" aria-label="Новые дата и время" name="slot" required type="datetime-local" step="900" />
        <button disabled={busy} className="btn btn-primary">Предложить клиенту</button>
      </form>
    );
  }

  const chosen = days.find((item) => item.key === day)!;
  return (
    <div className="move">
      <div className="move-days" role="group" aria-label="День">
        {days.map((item) => (
          <button type="button" key={item.key} aria-pressed={item.key === day} onClick={() => setDay(item.key)}>
            <span>{item.weekday}</span><strong>{item.date}</strong>
          </button>
        ))}
      </div>
      <div className="move-slots" aria-busy={slots === null}>
        {slots === null && <p className="note">Загружаем свободное время…</p>}
        {slots?.length === 0 && <p className="note">В этот день свободного времени нет. Выберите другой день.</p>}
        {slots && PARTS.map(([title, fits]) => {
          const part = slots.filter((slot) => fits(Number(slot.slice(0, 2))));
          return part.length ? (
            <div key={title} className="move-part" role="group" aria-label={title}>
              <span>{title}</span>
              <div>{part.map((slot) => (
                <button type="button" key={slot} aria-pressed={slot === time} onClick={() => setTime(slot)}>{slot}</button>
              ))}</div>
            </div>
          ) : null;
        })}
      </div>
      <button type="button" className="btn btn-primary" disabled={busy || !time} onClick={() => onPropose(day, time)}>
        {time ? `Предложить ${chosen.date}, ${time}` : "Выберите время"}
      </button>
      <p className="note">Клиент получит вопрос в WhatsApp. Пока он не ответит, действует прежнее время.</p>
    </div>
  );
}
