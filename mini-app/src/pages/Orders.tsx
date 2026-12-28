import { useEffect, useState } from "react";
import type { ApiAuth } from "../api/client";
import { isMaster } from "../auth";
import Notice from "../components/Notice";
import OrderList, { isOpen } from "../components/OrderList";
import Spinner from "../components/Spinner";
import Undecided, { useUndecided } from "../components/Undecided";
import { useOrders } from "../components/useOrders";

type Tab = "open" | "undecided" | "done";
const fromLink = (): Tab => (location.hash === "#orders/undecided" && !isMaster() ? "undecided" : "open");

export default function Orders({ initData }: { initData: ApiAuth }) {
  const owner = !isMaster();
  const { orders, failed, busy, message, setMessage, setStatus, changed } = useOrders(initData);
  const undecided = useUndecided(initData, changed, owner);
  const [tab, setTab] = useState(fromLink);

  useEffect(() => {
    const follow = () => setTab(fromLink());
    window.addEventListener("hashchange", follow);
    return () => window.removeEventListener("hashchange", follow);
  }, []);

  function show(next: Tab) {
    setTab(next);
    history.replaceState(null, "", next === "undecided" ? "#orders/undecided" : "#orders");
  }

  if (!orders) return <Spinner />;
  const open = orders.filter(isOpen);
  const done = orders.filter((order) => !isOpen(order));
  const visible = tab === "done" ? done : open;
  const count = (list: unknown[]) => (failed && orders.length === 0 ? "—" : list.length);
  const { people } = undecided;

  return (
    <div className="page-stack">
      <div className="section-heading">
        <h1 className="section-title">Заказы</h1>
        <p className="section-subtitle">
          {tab === "undecided" ? "Эти люди писали боту, но замер не назначен и заказ не согласован. Сначала те, кому нужно ответить или написать." : "Нажмите на заказ, чтобы изменить этап."}
        </p>
      </div>
      {failed && <p role="alert" className="error-banner">Не удалось загрузить заказы. Проверьте интернет и обновите страницу.</p>}
      <div className="visit-filters" role="group" aria-label="Что показать">
        <button type="button" aria-pressed={tab === "open"} onClick={() => show("open")}>Текущие <span>{count(open)}</span></button>
        {owner && (
          <button type="button" aria-pressed={tab === "undecided"} onClick={() => show("undecided")}>
            Без замера <span>{undecided.loaded ? people.length : "—"}</span>
          </button>
        )}
        <button type="button" aria-pressed={tab === "done"} onClick={() => show("done")}>Архив <span>{count(done)}</span></button>
      </div>
      <Notice text={message} onClose={() => setMessage("")} />
      {tab === "undecided" ? (
        <>
          {undecided.failed && <p role="alert" className="error-banner">Не удалось загрузить контакты. Проверьте интернет, список обновится сам.</p>}
          {!undecided.loaded && !undecided.failed && <Spinner />}
          <Notice text={undecided.message} onClose={() => undecided.setMessage("")} />
          {people.length > 0 && <Undecided people={people} zone={undecided.zone} busy={undecided.busy} onClose={undecided.close} details />}
          {undecided.more && <p className="section-subtitle">Показаны последние {people.length}. Остальных найдёт поиск в разделе <a href="#chats">Переписки</a>.</p>}
          {undecided.loaded && people.length === 0 && (
            <div className="empty-state"><p>Таких клиентов нет. Со всеми, кто писал, назначен замер или согласован заказ.</p></div>
          )}
        </>
      ) : visible.length > 0 ? <OrderList orders={visible} busy={busy} onStatus={setStatus} /> : !failed && (
        <div className="empty-state">
          <p>{tab === "done" ? "Здесь появятся готовые и отменённые заказы." : "Текущих заказов нет. Когда бот сделает клиенту расчёт в WhatsApp, заказ появится здесь."}</p>
        </div>
      )}
    </div>
  );
}
