"""Read-only client view. A scoped, expiring link never grants CMS access."""
from datetime import UTC, datetime, timedelta
from html import escape
from pathlib import Path
from urllib.parse import urlencode

import jwt
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, HTMLResponse

from src.api.deps import get_pool
from src.config import settings
from src.db import postgres
from src.engine.business import price_label
from src.utils.datetime_format import fmt_local

router = APIRouter()
PRIVATE = {"Cache-Control": "private, no-store", "Referrer-Policy": "no-referrer",
           "X-Robots-Tag": "noindex, nofollow", "X-Content-Type-Options": "nosniff"}
STATUS = {"new": "Расчёт готов", "scheduled": "Ожидает мастера", "confirmed": "Замер подтверждён",
          "completed": "Замер выполнен", "cancelled": "Отменён", "rejected": "Отклонён"}
TYPES = {"fixed": "Стационарная", "sliding_2": "Раздвижная · 2 створки",
         "sliding_3": "Раздвижная · 3 створки", "sliding_4": "Раздвижная · 4 створки"}


def order_link(order_id: str) -> str:
    if len(settings.jwt_secret) < 32:
        raise ValueError("Не настроена подпись ссылок")
    token = jwt.encode({"sub": order_id, "aud": "order", "exp": datetime.now(UTC) + timedelta(days=30)},
                       settings.jwt_secret, algorithm="HS256")
    return f"{settings.mini_app_url.rstrip('/')}/o/{token}"


async def _order(token: str, pool):
    try:
        claims = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"], audience="order",
                            options={"require": ["exp", "sub", "aud"]})
    except jwt.InvalidTokenError:
        raise HTTPException(404)
    order = await postgres.get_order(pool, claims["sub"]) if len(settings.jwt_secret) >= 32 else None
    if not order:
        raise HTTPException(404)
    return order


def views(order):
    paths = order["render_paths"]
    if order["details_json"].get("shape") == "Прямая":
        return [v for v in ("0deg", "30deg") if v in paths] or list(paths)[:1]
    return sorted(paths, key=lambda k: int(k[:-3]) if k[:-3].isdigit() else 0)


def media(root, name):
    path = Path(name).resolve()
    if not path.is_relative_to(Path(root).resolve()) or not path.is_file():
        raise HTTPException(404)
    return FileResponse(path, headers=PRIVATE)


@router.get("/o/{token}/render/{view}")
async def render(token: str, view: str, pool=Depends(get_pool)):
    order = await _order(token, pool)
    if view not in views(order):
        raise HTTPException(404)
    return media(settings.renders_dir, order["render_paths"][view])


@router.get("/o/{token}/photo/{photo_id}")
async def photo(token: str, photo_id: str, pool=Depends(get_pool)):
    order = await _order(token, pool)
    works = await examples(pool, order["details_json"])
    path = next((w["file_path"] for w in works if w["photo_id"] == photo_id), None)
    if not path:
        raise HTTPException(404)
    return media(settings.gallery_dir, Path(settings.gallery_dir) / path)


async def examples(pool, params):
    return await pool.fetch("""
        SELECT w.title, w.object_type, w.shape, w.glass_type,
            CASE w.matting WHEN 'none' THEN 'Без матировки'
              WHEN 'matting_solid' THEN 'Сплошная матировка'
              WHEN 'matting_stripes' THEN 'Матовые полосы'
              WHEN 'matting_logo' THEN 'Рисунок' ELSE w.matting END AS matting,
            p.id AS photo_id, p.file_path
        FROM gallery_works w JOIN LATERAL (
            SELECT id, file_path FROM gallery_photos WHERE work_id=w.id ORDER BY sort_order,id LIMIT 1
        ) p ON true
        WHERE w.is_published AND w.partition_type=$1
        ORDER BY (w.shape=$2) DESC NULLS LAST,
                 (lower(w.object_type)=lower(nullif($5,''))) DESC NULLS LAST,
                 (lower(NULLIF(w.glass_type,'')) IN (lower($3),(SELECT lower(name) FROM materials WHERE id='glass_'||$3))) DESC NULLS LAST,
                 (w.matting=$4) DESC NULLS LAST, w.updated_at DESC, w.id LIMIT 3
    """, params.get("partition_type"), params.get("shape"), str(params.get("glass_type") or ""),
        params.get("matting"), params.get("object_type") or "")


@router.get("/o/{token}", response_class=HTMLResponse)
async def page(token: str, pool=Depends(get_pool)):
    order = await _order(token, pool)
    price, params = order["price"], order["details_json"]
    visit = await pool.fetchrow("""
        SELECT id, scheduled_time, status, pending_reschedule_at, pending_address FROM measurements
        WHERE order_request_id=$1 AND client_chat_id=$2 ORDER BY id DESC LIMIT 1
    """, order["request_id"], order["chat_id"])
    status = STATUS.get(visit["status"] if visit else order["status"], "В работе")
    appointment = ""
    if visit:
        appointment = f'Замер №{visit["id"]} · {fmt_local(visit["scheduled_time"], "%d.%m.%Y %H:%M")}'
        appointment += " · Бишкек"
        if visit.get("pending_address") and visit["status"] in ("scheduled", "confirmed"):
            appointment += "<br>Мастер проверяет новый адрес. Дождитесь ответа в WhatsApp."
        if visit["pending_reschedule_at"] and visit["status"] in ("scheduled", "confirmed"):
            appointment += f'<br>Мастер предлагает {fmt_local(visit["pending_reschedule_at"])}. Ответьте в WhatsApp.'
    controls = ""
    if settings.waha_phone.isdigit() and visit and visit["status"] in ("scheduled", "confirmed"):
        from src.engine.visit_decisions import acceptance, cancellation, rejection

        def action(label, message):
            query = urlencode({"text": message})
            return f'<a rel="noreferrer" href="https://wa.me/{settings.waha_phone}?{query}">{label}</a>'

        if visit["pending_reschedule_at"] and not visit.get("pending_address"):
            controls += action("Принять перенос", acceptance(visit))
            controls += action("Оставить прежнее время", rejection(visit))
        controls += action("Изменить адрес", f"Адрес {visit['id']} ")
        controls += action("Отменить замер", cancellation(visit))
        controls = ("<p>Откройте WhatsApp и отправьте сообщение со своего номера. "
                    "Для смены адреса допишите улицу и номер дома.</p>" + controls)
    images = "".join(f'<img alt="Визуализация перегородки" src="/o/{token}/render/{escape(v)}">'
                     for v in views(order))
    works = []
    for work in await examples(pool, params):
        label = " · ".join(str(work[k]) for k in ("object_type", "title", "shape", "glass_type", "matting") if work[k])
        works.append(f'<figure><img loading="lazy" alt="Пример работы" src="/o/{token}/photo/{work["photo_id"]}">'
                     f'<figcaption>{escape(label)}</figcaption></figure>')
    kind = TYPES.get(params.get("partition_type"), "Перегородка")
    number = escape(order["request_id"][:8])
    total = escape(price_label(price))
    summary = [params.get("shape")]
    if params.get("width_a") and params.get("height"):
        widths = " + ".join(str(params[k]) for k in ("width_a","width_b","width_c") if params.get(k))
        summary.append(f"Ширина {widths} м")
        summary.append(f"Высота {params['height']} м")
    summary.extend(item.get("name") for item in (price.get("materials") or {}).values())
    spec = escape(" · ".join(s for s in summary if s))
    if params.get("matting") == "matting_logo":
        spec += "<br>Стоимость включает рисунок. На визуализации рисунок не показан."
    intro = "Реальные работы этого типа" if works else ""
    html = f"""<!doctype html><html lang="ru"><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1"><title>Мир Стекла · {number}</title>
    <style>body{{background:#f5f5f0;color:#172f31;font:16px/1.55 system-ui;margin:auto;padding:5vw;max-width:890px}}
    header{{display:flex;justify-content:space-between;border-bottom:1px solid #bfcac6;padding-bottom:1rem}}
    h1{{font-size:clamp(25px,5vw,42px);line-height:1.15}}figure{{margin:0}}img{{width:100%;border-radius:14px}}
    aside{{background:#e1ebe6;padding:18px;border-radius:14px;margin:1em 0}}section{{display:grid;gap:18px;
    grid-template-columns:repeat(auto-fit,minmax(min(100%,230px),1fr))}}small{{color:#496363}}
    aside a{{display:inline-block;margin:4px 8px 4px 0;padding:10px 14px;color:white;background:#204c49;
    border-radius:12px;text-decoration:none}}aside a:last-child{{color:#8a3329;background:white}}</style>
    <header><strong>Мир Стекла</strong> Заказ {number}</header><h1>{kind}</h1>
    {spec}<p>Предварительно <b>{total}</b></p>
    <aside><b>{status}</b><br>{appointment}{controls}</aside>{images}
    <h2>{intro}</h2><section>{''.join(works)}</section>
    <p>Чтобы согласовать замер или изменить проект, ответьте менеджеру в WhatsApp.</p>
    <small>Ссылка действует 30 дней. Не передавайте её другим людям.</small></html>"""
    return HTMLResponse(html, headers=PRIVATE)
