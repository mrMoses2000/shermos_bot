import OrderStatusBadge from "./OrderStatusBadge";

export type Order = {
  request_id: string;
  chat_id: number;
  status: string;
  price?: { total_price?: number; currency?: string; total_kgs?: number; usd_kgs?: number };
  created_at?: string;
  preview?: string;
};

export default function OrderTable({ orders }: { orders: Order[] }) {
  return (
    <div className="table-card">
      <table className="data-table order-table">
        <thead>
          <tr>
            <th className="table-header">Заказ</th>
            <th className="table-header">Клиент</th>
            <th className="table-header">Статус</th>
            <th className="table-header text-right">Сумма</th>
          </tr>
        </thead>
        <tbody>
          {orders.map((order) => (
            <tr key={order.request_id}>
              <td className="mono">
                {order.request_id.slice(0, 8)}
                {order.preview && <small><a href={order.preview} target="_blank" rel="noreferrer"
                  className="phone">3D и расчёт ↗</a></small>}
              </td>
              <td className="text-muted">{order.chat_id}</td>
              <td>
                <OrderStatusBadge status={order.status} />
              </td>
              <td className="text-right mono">
                {order.price?.total_price ?? "—"} {order.price?.currency ?? ""}
                {order.price?.total_kgs != null && <small title={"Курс за 1 USD · " + order.price.usd_kgs}>
                  {Number(order.price.total_kgs).toLocaleString("ru-RU")} KGS
                </small>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
