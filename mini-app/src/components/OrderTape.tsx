export const STAGES = ["Расчёт", "Замер", "Согласован", "В работе", "Готово"];

/** The order's path as a tape measure. Yellow is pulled out to where the order is now. */
export default function OrderTape({ position }: { position: number | null | undefined }) {
  if (position == null) return null;
  const current = Math.floor(position + 0.5);
  return (
    <div className="tape">
      <div className="tape-body" aria-hidden="true">
        <div className="tape-fill" style={{ width: `${(position / (STAGES.length - 1)) * 100}%` }} />
      </div>
      <ol aria-label="Этапы заказа">
        {STAGES.map((label, index) => (
          <li key={label} aria-current={index === current ? "step" : undefined}>{label}</li>
        ))}
      </ol>
    </div>
  );
}
