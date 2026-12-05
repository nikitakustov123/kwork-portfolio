"""
РемонтКалькулятор — бот-квиз для ремонтной компании.
6 вопросов → расчёт сметы → PDF → сделка в amoCRM с UTM-метками → догоняющие сообщения.
Стек: Python 3.12, aiogram 3, Redis (FSM storage), httpx (amoCRM API v4), ReportLab.
Автор: Никита Кустов (концепт-проект для портфолио).
"""
import asyncio
import io
import os

import httpx
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.filters import CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.redis import RedisStorage
from aiogram.types import (BufferedInputFile, CallbackQuery, InlineKeyboardButton, KeyboardButton,
                           Message, ReplyKeyboardMarkup, ReplyKeyboardRemove)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

AMO_DOMAIN = os.environ["AMO_DOMAIN"]           # company.amocrm.ru
AMO_TOKEN = os.environ["AMO_LONG_TOKEN"]
PIPELINE_ID = int(os.environ["AMO_PIPELINE_ID"])
pdfmetrics.registerFont(TTFont("Golos", "fonts/GolosText-Regular.ttf"))

router = Router()
amo = httpx.AsyncClient(base_url=f"https://{AMO_DOMAIN}/api/v4",
                        headers={"Authorization": f"Bearer {AMO_TOKEN}"}, timeout=15)

PRICE_M2 = {"cosmetic": 7500, "capital": 14000, "design": 22000}
K_HOUSING = {"new": 1.0, "old": 1.15}
DESIGN_PROJECT_M2 = 4000


class Quiz(StatesGroup):
    kind = State()
    housing = State()
    area = State()
    design = State()
    start = State()
    phone = State()


def progress(n: int) -> str:
    return "▓" * n + "░" * (6 - n) + f" {n}/6\n"


def ikb(rows):
    b = InlineKeyboardBuilder()
    for row in rows:
        b.row(*[InlineKeyboardButton(text=t, callback_data=d) for t, d in row])
    return b.as_markup()


@router.message(CommandStart())
async def start(message: Message, command: CommandObject, state: FSMContext):
    # deep-link вида t.me/remont_calc_bot?start=yandex__remont_msk сохраняем как UTM
    utm = (command.args or "direct__none").split("__")
    await state.clear()
    await state.update_data(utm_source=utm[0], utm_campaign=utm[-1])
    await message.answer(
        "Здравствуйте! 👷 Посчитаю стоимость ремонта за <b>1 минуту</b> и пришлю смету в PDF.\n\n"
        "Готовы? Всего 6 вопросов.", reply_markup=ikb([[("🚀 Начать расчёт", "go")]]))


@router.callback_query(F.data == "go")
async def q1(cb: CallbackQuery, state: FSMContext):
    await state.set_state(Quiz.kind)
    await cb.message.answer(progress(1) + "<b>Какой тип ремонта нужен?</b>", reply_markup=ikb(
        [[("Косметический", "k:cosmetic")], [("Капитальный", "k:capital")], [("Дизайнерский", "k:design")]]))
    await cb.answer()


@router.callback_query(Quiz.kind, F.data.startswith("k:"))
async def q2(cb: CallbackQuery, state: FSMContext):
    await state.update_data(kind=cb.data[2:])
    await state.set_state(Quiz.housing)
    await cb.message.answer(progress(2) + "<b>Тип жилья?</b>",
                            reply_markup=ikb([[("🏢 Новостройка", "h:new"), ("🏚 Вторичка", "h:old")]]))
    await cb.answer()


@router.callback_query(Quiz.housing, F.data.startswith("h:"))
async def q3(cb: CallbackQuery, state: FSMContext):
    await state.update_data(housing=cb.data[2:])
    await state.set_state(Quiz.area)
    await cb.message.answer(progress(3) + "<b>Площадь квартиры, м²?</b>\nНапишите число 👇")
    await cb.answer()


@router.message(Quiz.area)
async def q4(message: Message, state: FSMContext):
    try:
        area = float(message.text.replace(",", "."))
        assert 10 <= area <= 1000
    except (ValueError, AssertionError):
        await message.answer("Введите площадь числом, например <b>64</b>")
        return
    await state.update_data(area=area)
    await state.set_state(Quiz.design)
    await message.answer(progress(4) + "<b>Нужен дизайн-проект?</b>", reply_markup=ikb(
        [[("Да, нужен", "d:1"), ("Уже есть", "d:0"), ("Не нужен", "d:0")]]))


@router.callback_query(Quiz.design, F.data.startswith("d:"))
async def q5(cb: CallbackQuery, state: FSMContext):
    await state.update_data(design=cb.data == "d:1")
    await state.set_state(Quiz.start)
    await cb.message.answer(progress(5) + "<b>Когда планируете начать?</b>", reply_markup=ikb(
        [[("В этом месяце", "s:hot")], [("1–3 месяца", "s:warm"), ("Просто прицениваюсь", "s:cold")]]))
    await cb.answer()


@router.callback_query(Quiz.start, F.data.startswith("s:"))
async def q6(cb: CallbackQuery, state: FSMContext):
    await state.update_data(start=cb.data[2:])
    await state.set_state(Quiz.phone)
    await cb.message.answer(
        progress(6) + "Отлично! Смета готова 🎉\nКуда отправить расчёт и подарок — <b>3D-визуализацию комнаты</b>?",
        reply_markup=ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text="📱 Поделиться номером", request_contact=True)]],
                                         resize_keyboard=True, one_time_keyboard=True))
    await cb.answer()


def estimate(d: dict) -> tuple[int, float]:
    total = d["area"] * PRICE_M2[d["kind"]] * K_HOUSING[d["housing"]]
    if d["design"]:
        total += d["area"] * DESIGN_PROJECT_M2
    months = round(1 + d["area"] / 25 * (1.4 if d["kind"] != "cosmetic" else .6), 1)
    return int(round(total, -3)), months


def make_pdf(d: dict, total: int, months: float) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    c.setFont("Golos", 22)
    c.drawString(60, 780, "Смета на ремонт")
    c.setFont("Golos", 13)
    lines = [f"Площадь: {d['area']:g} м²", f"Тип ремонта: {d['kind']}", f"Жильё: {d['housing']}",
             f"Дизайн-проект: {'да' if d['design'] else 'нет'}", f"Стоимость: от {total:,} ₽".replace(",", " "),
             f"Срок: {months} мес."]
    for i, line in enumerate(lines):
        c.drawString(60, 730 - i * 26, line)
    c.save()
    return buf.getvalue()


async def create_lead(d: dict, name: str, phone: str, total: int):
    tags = [{"name": "telegram-квиз"}, {"name": {"hot": "горячий", "warm": "тёплый", "cold": "холодный"}[d["start"]]}]
    payload = [{
        "name": f"Ремонт {d['area']:g} м² — {name}", "price": total, "pipeline_id": PIPELINE_ID,
        "_embedded": {"tags": tags, "contacts": [{"first_name": name, "custom_fields_values": [
            {"field_code": "PHONE", "values": [{"value": phone, "enum_code": "MOB"}]}]}]},
        "custom_fields_values": [
            {"field_code": "UTM_SOURCE", "values": [{"value": d["utm_source"]}]},
            {"field_code": "UTM_CAMPAIGN", "values": [{"value": d["utm_campaign"]}]}],
    }]
    r = await amo.post("/leads/complex", json=payload)
    r.raise_for_status()


@router.message(Quiz.phone, F.contact)
async def finish(message: Message, state: FSMContext):
    d = await state.get_data()
    total, months = estimate(d)
    await message.answer(
        f"📄 <b>Ваш расчёт:</b>\n\n💰 <b>от {total:,} ₽</b>\n⏱ Срок: {months} мес.\n"
        "🎁 3D-визуализация комнаты — бесплатно".replace(",", " "), reply_markup=ReplyKeyboardRemove())
    await message.answer_document(BufferedInputFile(make_pdf(d, total, months), "smeta_remont.pdf"))
    await create_lead(d, message.contact.first_name, message.contact.phone_number, total)
    await message.answer("Прораб позвонит вам в течение 15 минут 👷‍♂️")
    await state.clear()


async def follow_up(bot: Bot, storage: RedisStorage):
    """Раз в час напоминаем тем, кто начал квиз, но не дошёл до конца (больше 2 часов назад)."""
    while True:
        async for key in storage.redis.scan_iter("fsm:*:state"):
            state = (await storage.redis.get(key) or b"").decode()
            if state.startswith("Quiz:") and await storage.redis.ttl(key) < 0:
                chat_id = int(key.decode().split(":")[1])
                await bot.send_message(chat_id, "Вы почти посчитали ремонт 🙂 Осталось пару вопросов — продолжим?",
                                       reply_markup=ikb([[("Продолжить", "go")]]))
                await storage.redis.expire(key, 60 * 60 * 24)
        await asyncio.sleep(3600)


async def main():
    storage = RedisStorage.from_url(os.environ.get("REDIS_URL", "redis://localhost"))
    bot = Bot(os.environ["BOT_TOKEN"], default=DefaultBotProperties(parse_mode="HTML"))
    dp = Dispatcher(storage=storage)
    dp.include_router(router)
    asyncio.create_task(follow_up(bot, storage))
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
