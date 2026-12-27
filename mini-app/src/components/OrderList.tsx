import { useState } from "react";
import { isMaster } from "../auth";
import { amount, clock, dayInText } from "../format";
import { useChat } from "./ChatHost";
import ConfirmButton from "./ConfirmButton";
import OrderStatusBadge from "./OrderStatusBadge";
import OrderTape from "./OrderTape";
import PrivateImage from "./PrivateImage";

export type Order = {
  request_id: string;
  chat_id: number;
  status: string;
  title?: string;
  client_name?: string | null;
  progress?: number | null;
  visit_status?: string | null;
  visit_time?: string | null;
  details_json?: Record<string, unknown>;
  render_paths?: Record<string, string>;
  price?: { total_price?: number | null; on_request?: boolean; currency?: string; total_kgs?: number; usd_kgs?: number };
  created_at?: string;
  preview?: string;
};

const NEXT: Record<string, [string, string]> = {
  new: ["confirmed", "Заказ согласован"],
  confirmed: ["in_progress", "Взять в работу"],
  in_progress: ["completed", "Заказ готов"],
};
const BACK: Record<string, [string, string]> = {
  confirmed: ["new", "Вернуть в расчёт"],
  in_progress: ["confirmed", "Вернуть в «Согласован»"],
  completed: ["in_progress", "Вернуть в работу"],
  cancelled: ["new", "Вернуть заказ в расчёт"],
};

/** The server writes "scheduled" when a visit is booked. For staff it is still the quote stage. */
const stage = (order: Order) => (order.status === "scheduled" ? "new" : order.status);

export const isOpen = (order: Order) => ["new", "confirmed", "in_progress"].includes(stage(order));

function size(order: Order) {
  const d = order.details_json ?? {};
  const widths = [d.width_a, d.width_b, d.width_c].filter(Boolean).join(" + ");
  if (!widths || !d.height) return "";
  const gap = Number(d.ceiling_gap_mm);
  return `${widths} × ${d.height} м`.replace(/\./g, ",") + (gap > 0 ? `, до потолка ${String(gap / 10).replace(".", ",")} см` : "");
}

function picture(order: Order, key = "photo", width = 320) {
  // Only the pictures in the interior are for people. The 3D drafts stay on the server.
  return order.preview && order.render_paths?.[key] ? `${order.preview}/render/${key}?w=${width}` : null;
}

type RowProps = {
  order: Order;
  busy: boolean;
  zone?: string;
  onStatus: (order: Order, status: string) => void;
};

function OrderRow({ order, busy, zone, onStatus }: RowProps) {
  const [open, setOpen] = useState(false);
  const openChat = useChat();
  const number = order.request_id.slice(0, 8);
  const image = picture(order);
  const next = NEXT[stage(order)];
  const back = BACK[stage(order)];
  const visitActive = ["scheduled", "confirmed"].includes(order.visit_status ?? "");

  return (
    <article className={open ? "order is-open" : "order"}>
      <button type="button" className="order-top" aria-expanded={open} aria-controls={"order-" + number} onClick={() => setOpen(!open)}>
        <span className="order-pic">
          {image && <img src={image} alt="" loading="lazy" decoding="async" width="88" height="70" />}
        </span>
        <span className="order-name">
          <strong>{order.title ?? "Перегородка"}</strong>
          <span>{[size(order), order.client_name || "Клиент"].filter(Boolean).join(" · ")}</span>
          <OrderStatusBadge kind="order" status={stage(order) === "new" && order.visit_status ? "visit_" + order.visit_status : stage(order)} />
        </span>
        <span className="order-sum">
          {order.price?.on_request ? <span>Цена после замера</span>
            : <strong>{amount(order.price?.total_price, order.price?.currency ?? "USD")}</strong>}
          {order.price?.total_kgs != null && <span>{amount(order.price.total_kgs, "KGS")}</span>}
        </span>
        <svg className="order-arrow" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M6 9l6 6 6-6" /></svg>
      </button>
      {open && (
        <div className="order-more" id={"order-" + number}>
          <OrderTape position={order.progress} />
          <p className="note">
            Заказ {number}{order.created_at && `, создан ${dayInText(order.created_at, zone)}`}.
            {visitActive && order.visit_time && ` Замер ${dayInText(order.visit_time, zone)}, ${clock(order.visit_time, zone)}.`}
            {order.visit_status === "completed" && " Замер выполнен."}
          </p>
          <div className="links">
            {order.preview && <a href={order.preview} target="_blank" rel="noreferrer">Страница клиента</a>}
            {order.preview && <a href={"https://wa.me/" + order.chat_id} target="_blank" rel="noreferrer">WhatsApp</a>}
            {!isMaster() && <button type="button" onClick={() => openChat(`/api/chats/${order.chat_id}`)}>Переписка</button>}
          </div>
          {picture(order, "photo_open") && (
            <div className="order-states">
              {[["photo", "Закрыта"], ["photo_open", "Открыта"]].map(([key, label]) => (
                <figure key={key}>
                  <img src={picture(order, key, 960) ?? ""} alt={"Перегородка в интерьере: " + label.toLowerCase()} loading="lazy" decoding="async" />
                  <figcaption>{label}</figcaption>
                </figure>
              ))}
            </div>
          )}
          {Boolean(order.details_json?.client_example) && (
            <figure className="client-example">
              <PrivateImage path={`/api/orders/${encodeURIComponent(order.request_id)}/example`} alt="Фото, которое прислал клиент" />
              <figcaption>Клиент прислал это фото и хочет похожую перегородку.</figcaption>
            </figure>
          )}
          <div className="acts">
            {next && <button type="button" className="btn btn-primary" disabled={busy} onClick={() => onStatus(order, next[0])}>{next[1]}</button>}
            {back && <button type="button" className="btn btn-secondary" disabled={busy} onClick={() => onStatus(order, back[0])}>{back[1]}</button>}
            {isOpen(order) && (
              <ConfirmButton label="Отменить заказ" disabled={busy}
                question={visitActive ? "Отменить заказ? Замер останется в календаре, его отменяют отдельно." : "Отменить заказ? Его можно будет вернуть."}
                confirmLabel="Да, отменить" onConfirm={() => onStatus(order, "cancelled")} />
            )}
          </div>
          <p className="note">Клиент видит этап на своей странице. Сообщение в WhatsApp при смене этапа не отправляется.</p>
        </div>
      )}
    </article>
  );
}

export default function OrderList({ orders, ...rest }: { orders: Order[] } & Omit<RowProps, "order">) {
  return <div className="sheet">{orders.map((order) => <OrderRow key={order.request_id} order={order} {...rest} />)}</div>;
}
