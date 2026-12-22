"""Owner settings and a rate snapshot for each new estimate."""
from decimal import Decimal, ROUND_HALF_UP


async def get_policy(pool):
    return dict(await pool.fetchrow("""
        SELECT usd_kgs::float, followup_hours FROM business_policy WHERE singleton
    """))


async def convert_price(pool, price):
    rate = (await get_policy(pool))["usd_kgs"]
    if rate and price["currency"] == "USD":
        total = Decimal(str(rate)) * Decimal(str(price["total_price"]))
        price.update(usd_kgs=rate, total_kgs=float(total.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)))


def price_label(price):
    result = f"{price.get('total_price', '—')} {price.get('currency', 'USD')}"
    if price.get("total_kgs") is not None and price.get("usd_kgs"):
        result += f" · {price['total_kgs']:,.2f} KGS (1 USD = {price['usd_kgs']} KGS)".replace(",", " ")
    return result


async def due_followups(pool):
    """Read the last turn on demand. No automatic sales messages."""
    rows = await pool.fetch("""
        SELECT c.chat_id, coalesce(nullif(c.name,''),c.first_name,'') AS name,
               msg.created_at AS last_at, msg.id AS last_id
        FROM clients c JOIN conversation_state s USING(chat_id)
        CROSS JOIN business_policy p
        CROSS JOIN LATERAL (
            SELECT id, role, created_at, followup_closed_at FROM chat_messages
            WHERE chat_id=c.chat_id ORDER BY created_at DESC, id DESC LIMIT 1
        ) msg
        WHERE p.followup_hours > 0 AND msg.role='assistant' AND msg.followup_closed_at IS NULL
          AND msg.created_at <= now() - p.followup_hours * interval '1 hour'
          AND (s.mode IN ('collecting','confirming','scheduling') OR s.collected_params ? '_rendered_order_id')
          AND NOT EXISTS (SELECT FROM measurements m WHERE m.client_chat_id=c.chat_id
              AND (m.status IN ('scheduled','confirmed') OR m.updated_at >= msg.created_at))
          AND NOT EXISTS (SELECT FROM inbound_events i WHERE i.chat_id=c.chat_id AND i.created_at > msg.created_at)
          AND NOT EXISTS (SELECT FROM orders o WHERE o.request_id=s.collected_params->>'_rendered_order_id'
              AND o.status IN ('completed','cancelled'))
        ORDER BY msg.created_at LIMIT 100
    """)
    return [dict(row) for row in rows]
