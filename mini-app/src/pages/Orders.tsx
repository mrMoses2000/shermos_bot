import { useState } from "react";
import type { ApiAuth } from "../api/client";
import Notice from "../components/Notice";
import OrderList, { isOpen } from "../components/OrderList";
import Spinner from "../components/Spinner";
import { useOrders } from "../components/useOrders";

export default function Orders({ initData }: { initData: ApiAuth }) {
  const { orders, failed, busy, message, setMessage, setStatus } = useOrders(initData);
  const [closed, setClosed] = useState(false);
  if (!orders) return <Spinner />;
  const open = orders.filter(isOpen);
  const done = orders.filter((order) => !isOpen(order));
  const visible = closed ? done : open;
  const count = (list: unknown[]) => (failed && orders.length === 0 ? "—" : list.length);

  return (
    <div className="page-stack">
      <div className="section-heading">
        <h1 className="section-title">Заказы</h1>
        <p className="section-subtitle">Нажмите на заказ, чтобы изменить этап.</p>
      </div>
      {failed && <p role="alert" className="error-banner">Не удалось загрузить заказы. Проверьте интернет и обновите страницу.</p>}
      <div className="visit-filters" role="group" aria-label="Какие заказы показать">
        <button type="button" aria-pressed={!closed} onClick={() => setClosed(false)}>Текущие <span>{count(open)}</span></button>
        <button type="button" aria-pressed={closed} onClick={() => setClosed(true)}>Готовые и отменённые <span>{count(done)}</span></button>
      </div>
      <Notice text={message} onClose={() => setMessage("")} />
      {visible.length > 0 ? <OrderList orders={visible} busy={busy} onStatus={setStatus} /> : !failed && (
        <div className="empty-state">
          <p>{closed ? "Здесь появятся готовые и отменённые заказы." : "Текущих заказов нет. Когда бот сделает клиенту расчёт в WhatsApp, заказ появится здесь."}</p>
        </div>
      )}
    </div>
  );
}
