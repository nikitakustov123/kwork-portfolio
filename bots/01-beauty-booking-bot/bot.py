"""
Лаванда · запись — Telegram-бот онлайн-записи в салон красоты.
Стек: Python 3.12, aiogram 3, PostgreSQL (asyncpg), APScheduler.
Автор: Никита Кустов (концепт-проект для портфолио).
"""
import asyncio
import logging
import os
from datetime import datetime, timedelta

import asyncpg
from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.client.default import DefaultBotProperties
from aiogram.types import (CallbackQuery, InlineKeyboardButton, KeyboardButton, Message,
                           ReplyKeyboardMarkup, ReplyKeyboardRemove)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from apscheduler.schedulers.asyncio import AsyncIOScheduler

BOT_TOKEN = os.environ["BOT_TOKEN"]
ADMIN_CHAT_ID = int(os.environ["ADMIN_CHAT_ID"])
DATABASE_URL = os.environ["DATABASE_URL"]

SERVICES = {
    "manicure": ("Маникюр + покрытие", 2400, 90),
    "pedicure": ("Педикюр", 2900, 90),
    "color": ("Окрашивание", 4500, 150),
    "haircut": ("Стрижка", 1800, 60),
}
MASTERS = {"olga": "Ольга", "maria": "Мария", "dina": "Дина"}
WORK_HOURS = ["10:00", "12:30", "14:00", "16:30", "18:00"]

router = Router()
scheduler = AsyncIOScheduler(timezone="Europe/Moscow")
pool: asyncpg.Pool | None = None


class Booking(StatesGroup):
    service = State()
    master = State()
    day = State()
    time = State()
    phone = State()


def kb(rows: list[list[tuple[str, str]]]):
    b = InlineKeyboardBuilder()
    for row in rows:
        b.row(*[InlineKeyboardButton(text=t, callback_data=d) for t, d in row])
    return b.as_markup()


async def busy_slots(master: str, day: str) -> set[str]:
    rows = await pool.fetch(
        "SELECT to_char(starts_at, 'HH24:MI') AS t FROM bookings "
        "WHERE master = $1 AND starts_at::date = $2::date AND status = 'active'",
        master, day,
    )
    return {r["t"] for r in rows}


@router.message(CommandStart())
async def start(message: Message, state: FSMContext):
    await state.clear()
    await message.answer(
        f"Здравствуйте, {message.from_user.first_name}! 👋\n"
        "Я бот салона <b>«Лаванда»</b>. Запишу вас к мастеру за минуту.",
        reply_markup=kb([[("💅 Записаться", "book")],
                         [("📋 Мои записи", "my"), ("📍 Как добраться", "map")]]),
    )


@router.callback_query(F.data == "book")
async def choose_service(cb: CallbackQuery, state: FSMContext):
    await state.set_state(Booking.service)
    rows = [[(f"{name} · {price:,} ₽".replace(",", " "), f"svc:{key}")]
            for key, (name, price, _) in SERVICES.items()]
    await cb.message.answer("Выберите услугу:", reply_markup=kb(rows))
    await cb.answer()


@router.callback_query(Booking.service, F.data.startswith("svc:"))
async def choose_master(cb: CallbackQuery, state: FSMContext):
    await state.update_data(service=cb.data.split(":")[1])
    await state.set_state(Booking.master)
    rows = [[(f"⭐ {MASTERS['olga']} · топ-мастер", "m:olga")],
            [(MASTERS["maria"], "m:maria"), (MASTERS["dina"], "m:dina")],
            [("Любой свободный", "m:any")]]
    await cb.message.answer("Кто из мастеров вам ближе?", reply_markup=kb(rows))
    await cb.answer()


@router.callback_query(Booking.master, F.data.startswith("m:"))
async def choose_day(cb: CallbackQuery, state: FSMContext):
    await state.update_data(master=cb.data.split(":")[1])
    await state.set_state(Booking.day)
    today = datetime.now()
    days = [today + timedelta(days=i) for i in range(1, 5)]
    names = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
    btns = [(f"{names[d.weekday()]}, {d.day:02d}.{d.month:02d}", f"d:{d:%Y-%m-%d}") for d in days]
    await cb.message.answer("Свободные даты:", reply_markup=kb([btns[:2], btns[2:]]))
    await cb.answer()


@router.callback_query(Booking.day, F.data.startswith("d:"))
async def choose_time(cb: CallbackQuery, state: FSMContext):
    day = cb.data.split(":", 1)[1]
    data = await state.update_data(day=day)
    taken = await busy_slots(data["master"], day)
    free = [t for t in WORK_HOURS if t not in taken]
    if not free:
        await cb.answer("На этот день всё занято 😔", show_alert=True)
        return
    await state.set_state(Booking.time)
    await cb.message.answer("Выберите время:",
                            reply_markup=kb([[(t, f"t:{t}") for t in free[:3]], [(t, f"t:{t}") for t in free[3:]]]))
    await cb.answer()


@router.callback_query(Booking.time, F.data.startswith("t:"))
async def ask_phone(cb: CallbackQuery, state: FSMContext):
    await state.update_data(time=cb.data[2:])
    await state.set_state(Booking.phone)
    await cb.message.answer(
        "Остался номер телефона для подтверждения 👇",
        reply_markup=ReplyKeyboardMarkup(
            keyboard=[[KeyboardButton(text="📱 Отправить номер", request_contact=True)]],
            resize_keyboard=True, one_time_keyboard=True),
    )
    await cb.answer()


@router.message(Booking.phone, F.contact)
async def confirm(message: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    name, price, duration = SERVICES[data["service"]]
    starts_at = datetime.fromisoformat(f"{data['day']}T{data['time']}")
    booking_id = await pool.fetchval(
        "INSERT INTO bookings (user_id, phone, service, master, starts_at, duration_min) "
        "VALUES ($1, $2, $3, $4, $5, $6) RETURNING id",
        message.from_user.id, message.contact.phone_number, data["service"],
        data["master"], starts_at, duration,
    )
    master = MASTERS.get(data["master"], "любой свободный")
    await message.answer(
        f"✅ <b>Готово! Вы записаны.</b>\n\n💅 {name}\n👩 Мастер: {master}\n"
        f"📅 {starts_at:%d.%m, %H:%M}\n💰 {price:,} ₽\n\nНапомню за день и за 2 часа до визита.".replace(",", " "),
        reply_markup=ReplyKeyboardRemove(),
    )
    await bot.send_message(
        ADMIN_CHAT_ID,
        f"🆕 Новая запись #{booking_id}\n{message.from_user.full_name} · {message.contact.phone_number}\n"
        f"{name} · {master}\n📅 {starts_at:%d.%m %H:%M}",
    )
    for delta in (timedelta(hours=24), timedelta(hours=2)):
        run_at = starts_at - delta
        if run_at > datetime.now():
            scheduler.add_job(remind, "date", run_date=run_at,
                              args=[bot, message.chat.id, booking_id], id=f"r{booking_id}-{delta}")
    await state.clear()


async def remind(bot: Bot, chat_id: int, booking_id: int):
    row = await pool.fetchrow("SELECT * FROM bookings WHERE id=$1 AND status='active'", booking_id)
    if not row:
        return
    await bot.send_message(
        chat_id,
        f"⏰ Напоминаем: {row['starts_at']:%d.%m в %H:%M} вас ждёт мастер. Всё в силе?",
        reply_markup=kb([[("✅ Да, приду", f"ok:{booking_id}"), ("🔁 Перенести", "book")]]),
    )


@router.callback_query(F.data.startswith("ok:"))
async def visit_confirmed(cb: CallbackQuery):
    await pool.execute("UPDATE bookings SET confirmed = true WHERE id = $1", int(cb.data[3:]))
    await cb.message.answer("Отлично, ждём вас! 💜 Адрес: ул. Пушкина, 12, вход со двора.")
    await cb.answer()


async def main():
    global pool
    logging.basicConfig(level=logging.INFO)
    pool = await asyncpg.create_pool(DATABASE_URL)
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
    dp = Dispatcher()
    dp.include_router(router)
    scheduler.start()
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
