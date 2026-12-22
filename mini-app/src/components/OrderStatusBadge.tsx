const VISIT: Record<string, [string, string]> = {
  scheduled: ["Ждёт решения", "now"],
  confirmed: ["Подтверждён", "go"],
  completed: ["Выполнен", "done"],
  cancelled: ["Отменён", "stop"],
  rejected: ["Отклонён", "stop"],
};
const ORDER: Record<string, [string, string]> = {
  new: ["Новый расчёт", "now"],
  visit_scheduled: ["Назначен замер", "now"],
  visit_confirmed: ["Назначен замер", "now"],
  visit_completed: ["Замер выполнен", "now"],
  visit_cancelled: ["Замер отменён", "now"],
  visit_rejected: ["Замер отменён", "now"],
  confirmed: ["Согласован", "go"],
  in_progress: ["В работе", "go"],
  completed: ["Готов", "done"],
  cancelled: ["Отменён", "stop"],
  rejected: ["Отменён", "stop"],
};

export default function OrderStatusBadge({ status, kind = "visit" }: { status: string; kind?: "visit" | "order" }) {
  const [label, tone] = (kind === "order" ? ORDER : VISIT)[status] ?? [status, "done"];
  return <span className={`state is-${tone}`}>{label}</span>;
}
