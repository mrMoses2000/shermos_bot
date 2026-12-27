"""HTML of the client's order page. No scripts, no outside files, no phone or address."""
from datetime import UTC, datetime, timedelta
from html import escape
from urllib.parse import quote, urlencode
from zoneinfo import ZoneInfo

from src.config import settings
from src.engine.business import MATTING, MATTING_STYLES, ceiling_gap, door_extras, door_place, price_label, product_name
from src.engine.order_stages import STAGES, progress
from src.render.photo.layout import on_wall, product
from src.utils.datetime_format import fmt_local

ACTIVE = ("scheduled", "confirmed")
_MONTHS = ("января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа",
           "сентября", "октября", "ноября", "декабря")

CSS = """
:root{--page:#edf0f2;--panel:#fff;--sunk:#e2e7ea;--ink:#14181c;--ink-2:#525c66;--line:#d5dbe0;
--tape:#ffcf1a;--stop:#b3261e}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--page);color:var(--ink);
font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Helvetica Neue",sans-serif}
h1,h2,p,dl,dd,ol,figure{margin:0;padding:0}
a:focus-visible,summary:focus-visible,input:focus-visible+label{outline:3px solid var(--ink);outline-offset:2px}
.wrap{max-width:1120px;margin:0 auto;padding:0 16px 40px}
.top{display:flex;justify-content:space-between;align-items:center;gap:12px;height:56px;font-size:15px}
.brand{display:flex;align-items:center;gap:10px;font-weight:600}
.brand svg{display:block}
.oid{color:var(--ink-2);font-variant-numeric:tabular-nums}
.layout{display:grid;gap:12px}
.status{padding:12px 0 8px}
h1{font-size:clamp(27px,7.4vw,38px);line-height:1.12;letter-spacing:-.022em;font-weight:600;text-wrap:balance}
.lead{margin-top:8px;color:var(--ink-2);text-wrap:pretty}
.tape{margin-top:22px}
.tape-body{position:relative;height:30px;border-radius:3px;background:var(--sunk);overflow:hidden}
.tape-fill{position:absolute;inset:0 auto 0 0;min-width:18px;background:var(--tape);border-right:5px solid var(--ink)}
.tape-body:after{content:"";position:absolute;inset:0;background:
repeating-linear-gradient(90deg,rgba(20,24,28,.75) 0 1px,transparent 1px 25%) 0 0/100% 17px no-repeat,
repeating-linear-gradient(90deg,rgba(20,24,28,.4) 0 1px,transparent 1px 2.5%) 0 0/100% 8px no-repeat}
.tape ol{display:flex;justify-content:space-between;list-style:none;margin-top:8px;font-size:12.5px;color:var(--ink-2)}
.tape li{flex:0 0 0;display:flex;justify-content:center;white-space:nowrap}
.tape li:first-child{justify-content:flex-start}.tape li:last-child{justify-content:flex-end}
.tape .now{color:var(--ink);font-weight:600}
.panel{background:var(--panel);border-radius:14px;padding:18px}
.panel h2{font-size:17px;line-height:1.3;font-weight:600}
.visit{display:grid;gap:12px}
.visit-time{font-size:15px;color:var(--ink-2);margin-top:2px}
.warn{padding:12px 14px;border-radius:10px;background:#fff4c7}
.acts{display:grid;grid-template-columns:1fr 1fr;gap:8px}.btn-main,.btn-wide,.btn-stop{grid-column:1/-1}
.btn{display:flex;align-items:center;justify-content:center;min-height:50px;padding:10px 12px;border-radius:10px;
font-weight:600;text-align:center;text-decoration:none;color:var(--ink);background:var(--page)}
.btn:hover{background:var(--sunk)}
.btn-main{background:var(--ink);color:#fff}.btn-main:hover{background:#2b323a}
.btn-stop{background:none;color:var(--stop);font-weight:500}.btn-stop:hover{background:#fbeceb}
.hint{font-size:14px;color:var(--ink-2)}
.views-note{padding:0 18px 14px}
.views{background:var(--panel);border-radius:14px;overflow:hidden;position:relative}
.wait{padding:18px}
.views input{position:absolute;opacity:0;pointer-events:none}
.shot{display:none;position:relative}
.shot img{display:block;width:100%;aspect-ratio:5/4;object-fit:cover;background:var(--sunk)}
.work img{object-fit:contain}
.mark{position:absolute;top:12px;left:12px;padding:5px 10px;border-radius:6px;background:var(--tape);font-size:14px;font-weight:600}
.shot figcaption{padding:12px 18px 2px;font-size:15px}
.step{position:absolute;top:calc(40% - 40px);width:60px;height:80px;display:flex;align-items:center;cursor:pointer}
.step span{display:grid;place-items:center;width:44px;height:44px;border-radius:50%;background:rgba(255,255,255,.88);font-size:22px;line-height:1}
.step:hover span{background:#fff}.prev{left:0;padding-left:8px}.next{right:0;justify-content:flex-end;padding-right:8px}
.thumbs{display:grid;grid-template-columns:repeat(auto-fit,minmax(56px,1fr));gap:8px;padding:10px}
.thumb{display:contents}
.thumb label{display:block;max-width:92px;border-radius:8px;overflow:hidden;cursor:pointer;border:2px solid transparent}
.thumb label img{display:block;width:100%;aspect-ratio:5/4;object-fit:cover;border-radius:5px}
.thumb small{display:block;font-size:11.5px;line-height:1.5;text-align:center;color:var(--ink-2)}
.price{font-size:32px;line-height:1.15;font-weight:600;letter-spacing:-.02em;font-variant-numeric:tabular-nums;margin-top:6px;white-space:nowrap;word-spacing:.09em}
.kgs{font-size:17px;margin-top:4px;font-variant-numeric:tabular-nums}
.rate{font-size:14px;color:var(--ink-2)}
details{margin-top:12px;border-top:1px solid var(--line)}
summary{padding:14px 0 0;cursor:pointer;font-weight:500;min-height:44px}
dl{display:grid;margin-top:8px}
dl div{display:grid;grid-template-columns:minmax(92px,36%) 1fr;gap:12px;padding:9px 0;border-top:1px solid var(--line)}
dl div:first-child{border-top:0}
dt{color:var(--ink-2)}dd{overflow-wrap:anywhere}
.sum dl div{grid-template-columns:1fr auto;font-variant-numeric:tabular-nums}
.foot{margin-top:32px;font-size:13px;color:var(--ink-2)}
@media(min-width:860px){
.wrap{padding:0 32px 56px}.top{height:72px}
.layout{grid-template-columns:minmax(0,1.3fr) minmax(340px,.9fr);column-gap:36px;align-items:start}
.views{grid-column:1;grid-row:1/span 8;position:sticky;top:20px}
.status,.visit,.sum,.specs{grid-column:2}
.status{padding-top:0}}
@media(prefers-reduced-motion:no-preference){
.tape-fill{animation:pull .7s cubic-bezier(.2,.8,.2,1) both}
@keyframes pull{from{width:0}}}
"""


def e(value) -> str:
    return escape(str(value), quote=True)


def _day(moment, now=None) -> str:
    zone = ZoneInfo(settings.timezone)
    local = moment.astimezone(zone)
    today = (now or datetime.now(UTC)).astimezone(zone).date()
    if local.date() == today:
        return "сегодня"
    if local.date() == today + timedelta(days=1):
        return "завтра"
    return f"{local.day}\u00a0{_MONTHS[local.month - 1]}"


def _when(moment, now=None) -> str:
    return f"{_day(moment, now)} в\u00a0{fmt_local(moment, '%H:%M')}"


def headline(order_status, visit, now=None) -> tuple[str, str]:
    """What happens now and what the client can expect next."""
    now = now or datetime.now(UTC)
    if order_status in ("cancelled", "rejected"):
        return "Заказ отменён", "Если это ошибка, напишите нам в WhatsApp."
    if order_status == "completed":
        return "Заказ готов", "Если остались вопросы, напишите нам в WhatsApp."
    if visit and visit["status"] in ACTIVE and visit["scheduled_time"] > now:
        when = _when(visit["scheduled_time"], now)
        if visit["pending_reschedule_at"] and not visit.get("pending_address"):
            return ("Мастер предлагает другое время",
                    f"Приехать {_when(visit['pending_reschedule_at'], now)} вместо {when}. Выберите ниже, как вам удобнее.")
        if visit["status"] == "confirmed":
            return f"Мастер приедет {when}", "На месте мастер уточнит размеры. Время указано по Бишкеку."
        return "Мастер проверяет время", f"Вы выбрали замер {when}. Дождитесь подтверждения в WhatsApp."
    if order_status == "in_progress":
        return "Заказ в работе", "Когда этап изменится, вы увидите это на этой странице."
    if order_status == "confirmed":
        return "Заказ согласован", "Следующий этап — работа над вашей перегородкой."
    if visit and visit["status"] == "completed":
        return "Замер выполнен", "Теперь согласуем детали заказа в WhatsApp."
    if visit and visit["status"] in ACTIVE:
        return "Время замера прошло", "Если мастер не приехал, напишите нам в WhatsApp."
    if visit and visit["status"] in ("cancelled", "rejected"):
        return "Замер отменён", "Чтобы выбрать новое время, напишите нам в WhatsApp."
    return "Расчёт готов", "Следующий шаг — замер. Мастер приедет и уточнит размеры."


def tape(position: float | None) -> str:
    if position is None:
        return ""
    current = int(position + 0.5)
    marks = "".join(
        f'<li{" class=now aria-current=step" if index == current else ""}>{e(label)}</li>'
        for index, label in enumerate(STAGES))
    return (f'<div class="tape"><div class="tape-body" aria-hidden="true">'
            f'<div class="tape-fill" style="width:{position / (len(STAGES) - 1) * 100:g}%"></div></div>'
            f'<ol aria-label="Этапы заказа">{marks}</ol></div>')


def _wa(label: str, message: str, cls: str = "btn") -> str:
    href = f"https://wa.me/{e(settings.waha_phone)}?{e(urlencode({'text': message}))}"
    return f'<a class="{cls}" rel="noreferrer noopener" href="{href}">{e(label)}</a>'


def _visit_panel(order_number: str, order_status, visit) -> str:
    from src.engine.visit_decisions import acceptance, cancellation, rejection

    has_wa = settings.waha_phone.isdigit()
    active = bool(visit and visit["status"] in ACTIVE and visit["scheduled_time"] > datetime.now(UTC))
    if active:
        note = ('<p class="warn">Мастер проверяет новый адрес. Дождитесь ответа в WhatsApp.</p>'
                if visit.get("pending_address") else "")
        head = (f'<div><h2>Замер №{e(visit["id"])}</h2><p class="visit-time">'
                f'{e(fmt_local(visit["scheduled_time"], "%d.%m.%Y %H:%M"))} · Бишкек</p></div>')
        if not has_wa:
            return (f'<section class="panel visit">{head}{note}'
                    '<p class="hint">Чтобы изменить запись, ответьте менеджеру в WhatsApp.</p></section>')
        buttons = []
        if visit["pending_reschedule_at"] and not visit.get("pending_address"):
            buttons += [_wa("Принять перенос", acceptance(visit), "btn btn-main"),
                        _wa("Оставить прежнее время", rejection(visit), "btn btn-wide")]
        buttons += [
            _wa("Изменить адрес", f"Адрес {visit['id']} "),
            _wa("Задать вопрос", f"Здравствуйте! У меня вопрос по замеру №{visit['id']}, заказ {order_number}."),
            _wa("Отменить замер", cancellation(visit), "btn btn-stop"),
        ]
        return (f'<section class="panel visit">{head}{note}<div class="acts">{"".join(buttons)}</div>'
                '<p class="hint">Кнопка откроет WhatsApp с готовым сообщением. Отправьте его со своего номера. '
                'Для смены адреса допишите улицу и дом.</p></section>')
    if not has_wa:
        return '<section class="panel visit"><p>Чтобы согласовать замер или изменить проект, ответьте менеджеру в WhatsApp.</p></section>'
    wants_visit = order_status in ("new", "scheduled") and not (visit and visit["status"] in ("completed", *ACTIVE))
    if wants_visit:
        button = _wa("Спросить про замер",
                     f"Здравствуйте! Подскажите, пожалуйста, когда мастер может приехать на замер. Заказ {order_number}.", "btn btn-main")
        hint = "Кнопка откроет WhatsApp с вопросом. Время замера вы согласуете в переписке."
    else:
        button = _wa("Задать вопрос", f"Здравствуйте! У меня вопрос по заказу {order_number}.", "btn btn-main")
        hint = "Кнопка откроет WhatsApp с готовым сообщением."
    return f'<section class="panel visit"><div class="acts">{button}</div><p class="hint">{hint}</p></section>'


def _work_title(work) -> str:
    return work["title"] or " · ".join(
        str(work[k]) for k in ("object_type", "shape", "glass_type", "matting") if work[k]) or "Похожая перегородка"


DRAWING = ("Рисуем, как ваша перегородка будет смотреться в интерьере. Через несколько минут картинка появится "
           "на этой странице и придёт вам в WhatsApp.")


def _views_html(token: str, keys: list[str], works=(), drawing: bool = False) -> str:
    """One strip: the ordered partition in the interior first, then photos of real works with a mark."""
    wait = f'<p class="wait">{DRAWING}</p>' if drawing else ""
    # One picture needs no word about its door: old ones show it half open.
    states = {"photo": "Закрыта", "photo_open": "Открыта"} if "photo_open" in keys else {}
    items = [("Вид в интерьере", f"/o/{token}/render/{quote(str(key), safe='')}", states.get(key, "")) for key in keys]
    items += [(_work_title(work), f"/o/{token}/photo/{quote(str(work['photo_id']), safe='')}", None) for work in works]
    if not items:
        return f'<section class="views">{wait}</section>' if wait else ""
    rules, inputs, shots, thumbs = [], [], [], []
    last = len(items) - 1
    for index, (name, src, state) in enumerate(items):
        name, src, real = e(name), e(src), state is None
        load = 'fetchpriority="high"' if index == 0 else 'loading="lazy"'
        about = f"Пример работы. {name}" if real else f"Ваша перегородка{f' {state.lower()}' if state else ''}. {name}"
        steps = "".join(
            f'<label class="step {cls}" for="v{target}" aria-hidden="true"><span>{sign}</span></label>'
            for cls, target, sign in (("prev", index - 1, "‹"), ("next", index + 1, "›")) if 0 <= target <= last)
        mark = '<span class="mark">Пример работы</span>' if real else ""
        caption = f"<figcaption>{name if real else state}</figcaption>" if real or state else ""
        shots.append(f'<figure class="shot s{index}{" work" if real else ""}"><img {load} decoding="async" alt="{about}" '
                     f'src="{src}?w=960">{mark}{steps}{caption}</figure>')
        if last:
            rules.append(f"#v{index}:checked~.s{index}{{display:block}}"
                         f"#v{index}:checked~.thumbs label[for=v{index}]{{border-color:var(--ink)}}"
                         f"#v{index}:focus-visible~.thumbs label[for=v{index}]{{outline:3px solid var(--ink);outline-offset:2px}}")
            inputs.append(f'<input type="radio" name="view" id="v{index}" aria-label="{about}"{" checked" if index == 0 else ""}>')
            note = f"<small>{'Пример' if real else state}</small>" if real or state else ""
            thumbs.append(f'<div class="thumb"><label for="v{index}"><img loading="lazy" decoding="async" alt="{about}" '
                          f'src="{src}?w=320">{note}</label></div>')
        else:
            rules.append(".s0{display:block}")
    strip = f'<div class="thumbs">{"".join(thumbs)}</div>' if thumbs else ""
    notes = ["На виде в интерьере обстановка условная, размеры и стекло из вашего заказа."] if "photo" in keys else []
    if works:
        notes.append("Фото с пометкой «Пример работы» — наши готовые перегородки похожего типа.")
    if notes:
        strip += f'<p class="hint views-note">{" ".join(notes)}</p>'
    return (f'<style>{"".join(rules)}</style><section class="views" aria-label="Картинки и примеры работ">{wait}'
            f'{"".join(inputs)}{"".join(shots)}{strip}</section>')


def _specs(params: dict, price: dict) -> str:
    rows = [("Тип", product_name(params))] if params.get("partition_type") else []
    if params.get("shape"):
        rows.append(("Форма", params["shape"]))
    widths = " + ".join(str(params[k]) for k in ("width_a", "width_b", "width_c") if params.get(k))
    size = [f"Ширина {widths} м"] if params.get("width_a") else []
    if params.get("height"):
        size.append(f"Высота {params['height']} м")
    if gap := ceiling_gap(params):
        size.append(gap[:1].upper() + gap[1:])
    if size:
        rows.append(("Размеры", " · ".join(size)))
    if place := ", ".join(filter(None, (door_place(params), "" if on_wall(params) else door_extras(params)))):
        rows.append(("Дверь", place[:1].upper() + place[1:]))
    if on_wall(params):
        rows.append(("Открывание", "Створки едут вдоль стены перед проёмом"))
    if params.get("pane_width"):
        rows.append(("Створки", f"По {params['pane_width']:g} м".replace(".", ",")))
    metal = "Фурнитура" if product(params)[0] == "bathroom" else "Профиль"
    for key, item in (price.get("materials") or {}).items():
        if isinstance(item, dict) and item.get("name"):
            rows.append(("Стекло" if str(key).startswith("glass_") else metal, item["name"]))
    if params.get("matting") in MATTING:
        rows.append(("Матировка", MATTING_STYLES.get(params.get("matting_style"), MATTING[params["matting"]])))
    if params.get("add_handle") and params.get("handle_style") and product(params)[1] == "framed":
        rows.append(("Ручка", " · ".join(str(params[k]) for k in ("handle_style", "handle_position") if params.get(k)) or "Да"))
    if isinstance(params.get("rows"), int) and isinstance(params.get("cols"), int):
        rows.append(("Секции", f"{params['rows']} × {params['cols']}"))
    if not rows:
        return ""
    note = ('<p class="warn" style="margin-top:8px">Стоимость включает рисунок. На визуализации рисунок не показан.</p>'
            if params.get("matting") == "matting_logo" else "")
    body = "".join(f"<div><dt>{e(k)}</dt><dd>{e(v)}</dd></div>" for k, v in rows)
    return f'<section class="panel specs"><h2>Ваша перегородка</h2><dl>{body}</dl>{note}</section>'


def _amount(value) -> str:
    return f"{float(value):,.2f}".replace(",", " ").removesuffix(".00")


def _breakdown(price: dict) -> str:
    details, currency = price.get("details") or {}, price.get("currency", "USD")
    lines = []
    try:
        if details.get("area_sq_m") and details.get("base_rate_per_sqm") and details.get("base_price"):
            lines.append((f"{_amount(details['area_sq_m'])} м² × {_amount(details['base_rate_per_sqm'])} {currency}",
                          _amount(details["base_price"])))
        for key, label, sign in (("glass_price", "Цвет и фактура стекла", ""), ("matting_price", "Матировка", ""), ("complex_pattern_price", "Сложный рисунок", ""),
                                 ("frame_surcharge", "Цвет профиля", ""), ("handle_price", "Ручка", ""),
                                 ("volume_discount", "Скидка за площадь", "−")):
            if details.get(key):
                lines.append((label, sign + _amount(details[key])))
    except (TypeError, ValueError):
        return ""
    if not lines:
        return ""
    rows = "".join(f"<div><dt>{e(k)}</dt><dd>{e(v)} {e(currency)}</dd></div>" for k, v in lines)
    return f"<details><summary>Из чего сложилась цена</summary><dl>{rows}</dl></details>"


def _price(price: dict) -> str:
    if price.get("on_request"):
        return ('<section class="panel sum"><h2>Стоимость</h2><p>Мастер назовёт цену после замера. '
                'Она зависит от точных размеров, стекла и фурнитуры.</p></section>')
    main, _, extra = price_label(price).partition(" · ")
    if isinstance(price.get("total_price"), (int, float)):
        main = f"{_amount(price['total_price'])} {price.get('currency', 'USD')}"
    kgs, _, rate = extra.partition(" (")
    second = f'<p class="kgs">{e(kgs)}</p>' if kgs else ""
    third = f'<p class="rate">Курс {e(rate.rstrip(")"))}</p>' if rate else ""
    return (f'<section class="panel sum"><h2>Предварительная стоимость</h2><p class="price">{e(main)}</p>'
            f"{second}{third}{_breakdown(price)}</section>")


_MARK = ('<svg width="24" height="24" viewBox="0 0 24 24" fill="none" aria-hidden="true">'
         '<path d="M3 3h18v18H3zM12 3v18M3 9h18" stroke="#14181c" stroke-width="2.2"/></svg>')


def render_page(token: str, order: dict, visit, works, view_keys: list[str], drawing: bool = False) -> str:
    params, price = order.get("details_json") or {}, order.get("price") or {}
    number = str(order["request_id"])[:8]
    status = order.get("status")
    safe = e(quote(str(token), safe=""))
    title, lead = headline(status, visit)
    return (
        '<!doctype html><html lang="ru"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1"><meta name="theme-color" content="#edf0f2">'
        f"<title>Мир Стекла · {e(number)}</title><style>{CSS}</style></head><body><div class=\"wrap\">"
        f'<header class="top"><span class="brand">{_MARK}Мир Стекла</span><span class="oid">Заказ {e(number)}</span></header>'
        f'<main><div class="layout"><section class="status"><h1>{e(title)}</h1><p class="lead">{e(lead)}</p>'
        f'{tape(progress(status, visit["status"] if visit else None))}</section>'
        f"{_visit_panel(number, status, visit)}"
        f'{_views_html(safe, view_keys, works, drawing)}'
        f"{_price(price)}"
        f"{_specs(params, price)}"
        f"</div></main>"
        '<footer class="foot">Ссылка действует 30 дней. Не передавайте её другим людям.</footer></div></body></html>'
    )
