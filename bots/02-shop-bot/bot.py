"""
ÜRBAN Store — Telegram-бот интернет-магазина одежды.
Каталог, корзина, промокоды, оплата через Telegram Payments (провайдер ЮKassa),
резерв остатков на складе и уведомления менеджеру.
Стек: Python 3.12, aiogram 3, SQLAlchemy 2 (async), Redis.
Автор: Никита Кустов (концепт-проект для портфолио).
"""
import asyncio
import os
from dataclasses import dataclass

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.filters import CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (CallbackQuery, InlineKeyboardButton, LabeledPrice,
                           Message, PreCheckoutQuery)
from aiogram.utils.keyboard import InlineKeyboardBuilder
from redis.asyncio import Redis
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from models import Order, OrderItem, Product, Stock  # модели SQLAlchemy

BOT_TOKEN = os.environ["BOT_TOKEN"]
PAYMENT_TOKEN = os.environ["YOOKASSA_PROVIDER_TOKEN"]
MANAGER_CHAT_ID = int(os.environ["MANAGER_CHAT_ID"])
engine = create_async_engine(os.environ["DATABASE_URL"])
Session = async_sessionmaker(engine, expire_on_commit=False)
redis = Redis.from_url(os.environ.get("REDIS_URL", "redis://localhost"))
router = Router()

PROMOCODES = {"WINTER10": 0.10, "FRIEND15": 0.15}
FREE_SHIPPING_FROM = 3000
RESERVE_SECONDS = 30 * 60


class Checkout(StatesGroup):
    promo = State()


@dataclass
class CartLine:
    product_id: int
    size: str
    qty: int
    price: int
    title: str


def ikb(rows):
    b = InlineKeyboardBuilder()
    for row in rows:
        b.row(*[InlineKeyboardButton(text=t, callback_data=d) for t, d in row])
    return b.as_markup()


async def get_cart(user_id: int) -> list[CartLine]:
    raw = await redis.hgetall(f"cart:{user_id}")
    lines = []
    for key, qty in raw.items():
        pid, size = key.decode().split(":")
        async with Session() as s:
            p = await s.get(Product, int(pid))
        lines.append(CartLine(p.id, size, int(qty), p.price, p.title))
    return lines


@router.message(CommandStart())
async def start(message: Message):
    await message.answer(
        "Привет! Это <b>ÜRBAN Store</b> 🖤\nНовая коллекция «Зима 26» уже в каталоге. Что ищем?",
        reply_markup=ikb([[("🧥 Куртки", "cat:jackets"), ("👕 Худи", "cat:hoodies")],
                          [("👟 Обувь", "cat:shoes"), ("🎒 Аксессуары", "cat:acc")],
                          [("🔥 Скидки до −40%", "cat:sale")]]),
    )


async def show_product(target: Message, category: str, index: int):
    async with Session() as s:
        products = (await s.scalars(select(Product).where(Product.category == category))).all()
    p = products[index % len(products)]
    sizes = [(sz, f"size:{p.id}:{sz}") for sz in p.sizes]
    nav = [("◀️", f"nav:{category}:{index - 1}"), (f"{index % len(products) + 1} / {len(products)}", "noop"),
           ("▶️", f"nav:{category}:{index + 1}")]
    old = f"Было {p.old_price:,} ₽ → ".replace(",", " ") if p.old_price else ""
    await target.answer_photo(
        p.photo_file_id,
        caption=f"<b>{p.title}</b>\n{p.description}\n\n{old}<b>{p.price:,} ₽</b>".replace(",", " "),
        reply_markup=ikb([sizes, nav]),
    )


@router.callback_query(F.data.startswith("cat:"))
async def open_category(cb: CallbackQuery):
    await show_product(cb.message, cb.data[4:], 0)
    await cb.answer()


@router.callback_query(F.data.startswith("nav:"))
async def paginate(cb: CallbackQuery):
    _, category, index = cb.data.split(":")
    await cb.message.delete()
    await show_product(cb.message, category, int(index))
    await cb.answer()


@router.callback_query(F.data.startswith("size:"))
async def add_to_cart(cb: CallbackQuery):
    _, pid, size = cb.data.split(":")
    async with Session() as s:
        stock = await s.scalar(select(Stock).where(Stock.product_id == int(pid), Stock.size == size))
        if not stock or stock.available < 1:
            await cb.answer("Этот размер закончился 😔", show_alert=True)
            return
        await s.execute(update(Stock).where(Stock.id == stock.id).values(reserved=Stock.reserved + 1))
        await s.commit()
    await redis.hincrby(f"cart:{cb.from_user.id}", f"{pid}:{size}", 1)
    await redis.expire(f"cart:{cb.from_user.id}", RESERVE_SECONDS)
    await cb.message.answer(f"Размер <b>{size}</b> в корзине 🛒",
                            reply_markup=ikb([[("🛍 Перейти в корзину", "cart")]]))
    await cb.answer("Добавлено!")


@router.callback_query(F.data == "cart")
async def show_cart(cb: CallbackQuery, state: FSMContext):
    lines = await get_cart(cb.from_user.id)
    if not lines:
        await cb.answer("Корзина пуста", show_alert=True)
        return
    data = await state.get_data()
    subtotal = sum(l.price * l.qty for l in lines)
    discount = int(subtotal * PROMOCODES.get(data.get("promo", ""), 0))
    shipping = 0 if subtotal >= FREE_SHIPPING_FROM else 350
    text = "🛍 <b>Ваша корзина</b>\n\n" + "\n".join(
        f"{i}. {l.title}, {l.size} — {l.price * l.qty:,} ₽" for i, l in enumerate(lines, 1))
    text += f"\n\nДоставка СДЭК: {shipping} ₽\n<b>Итого: {subtotal - discount + shipping:,} ₽</b>"
    await cb.message.answer(text.replace(",", " "), reply_markup=ikb(
        [[("🎟 Ввести промокод", "promo")], [("💳 Оформить заказ", "pay")]]))
    await cb.answer()


@router.callback_query(F.data == "promo")
async def ask_promo(cb: CallbackQuery, state: FSMContext):
    await state.set_state(Checkout.promo)
    await cb.message.answer("Введите промокод:")
    await cb.answer()


@router.message(Checkout.promo)
async def apply_promo(message: Message, state: FSMContext):
    code = message.text.strip().upper()
    if code not in PROMOCODES:
        await message.answer("Такого промокода нет 🤔 Попробуйте ещё раз.")
        return
    await state.update_data(promo=code)
    await state.set_state(None)
    await message.answer(f"Промокод <b>{code}</b> применён 🎉",
                         reply_markup=ikb([[("💳 Оплатить", "pay")]]))


@router.callback_query(F.data == "pay")
async def send_invoice(cb: CallbackQuery, state: FSMContext, bot: Bot):
    lines = await get_cart(cb.from_user.id)
    promo = (await state.get_data()).get("promo")
    k = 1 - PROMOCODES.get(promo or "", 0)
    prices = [LabeledPrice(label=f"{l.title}, {l.size}", amount=int(l.price * l.qty * k) * 100) for l in lines]
    await bot.send_invoice(
        cb.message.chat.id, title="Заказ ÜRBAN Store", description="Оплата заказа картой или через СБП",
        payload=f"order:{cb.from_user.id}:{promo or ''}", provider_token=PAYMENT_TOKEN,
        currency="RUB", prices=prices, need_shipping_address=True, need_phone_number=True,
    )
    await cb.answer()


@router.pre_checkout_query()
async def pre_checkout(q: PreCheckoutQuery):
    await q.answer(ok=True)


@router.message(F.successful_payment)
async def paid(message: Message, bot: Bot, state: FSMContext):
    lines = await get_cart(message.from_user.id)
    pay = message.successful_payment
    async with Session() as s:
        order = Order(user_id=message.from_user.id, total=pay.total_amount // 100,
                      address=pay.order_info.shipping_address.street_line1,
                      phone=pay.order_info.phone_number, status="paid")
        order.items = [OrderItem(product_id=l.product_id, size=l.size, qty=l.qty, price=l.price) for l in lines]
        s.add(order)
        await s.commit()
    await redis.delete(f"cart:{message.from_user.id}")
    await state.clear()
    await message.answer(f"✅ <b>Заказ №{order.id} оплачен!</b>\nТрек-номер пришлю сюда же 🖤")
    await bot.send_message(MANAGER_CHAT_ID,
                           f"💰 Новый заказ #{order.id} · {order.total} ₽\n" +
                           "\n".join(f"• {l.title} {l.size} × {l.qty}" for l in lines))


async def main():
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
    dp = Dispatcher()
    dp.include_router(router)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
