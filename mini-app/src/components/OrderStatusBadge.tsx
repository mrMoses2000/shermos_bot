export default function OrderStatusBadge({ status }: { status: string }) {
  const labels: Record<string,string> = {scheduled:"Ждёт решения", confirmed:"Подтверждён", completed:"Выполнен", new:"Новый", cancelled:"Отменён", rejected:"Отклонён"};
  const known = ["scheduled", "new", "confirmed", "completed", "cancelled", "rejected", "in_progress", "processing"];
  const className = known.includes(status) ? `status-${status}` : "status-default";

  return <span className={`status-badge ${className}`}>{labels[status] ?? status}</span>;
}
