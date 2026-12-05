"""
Клуб «Инвестор» — бот платного сообщества.
Продажа подписки, одноразовые приглашения в закрытый канал и чат, автопродление,
исключение неплательщиков, напоминания и админ-панель со статистикой и рассылками.
Стек: Python 3.12, aiogram 3, asyncpg, ЮKassa (рекуррентные платежи).
Автор: Никита Кустов (концепт-проект для портфолио).
"""
import asyncio
import os
from datetime import datetime, timedelta

import asyncpg
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.filters import Command, CommandStart
from aiogram.types import (CallbackQuery, ChatJoinRequest, InlineKeyboardButton, LabeledPrice,
                           Message, PreCheckoutQuery)
from aiogram.utils.keyboard import InlineKeyboardBuilder

CHANNEL_ID = int(os.environ["CHANNEL_ID"])
CHAT_ID = int(os.environ["CHAT_ID"])
ADMINS = {int(x) for x in os.environ["ADMIN_IDS"].split(",")}
PAY_TOKEN = os.environ["YOOKASSA_PROVIDER_TOKEN"]
PLANS = {"m1": ("1 месяц", 990, 30), "m3": ("3 месяца", 2490, 90), "m12": ("12 месяцев", 7990, 365)}

router = Router()
pool: asyncpg.Pool | None = None


def ikb(rows):
    b = InlineKeyboardBuilder()
    for row in rows:
        b.row(*[InlineKeyboardButton(text=t, url=d) if d.startswith("http") else
                InlineKeyboardButton(text=t, callback_data=d) for t, d in row])
    return b.as_markup()


@router.message(CommandStart())
async def start(message: Message):
    await pool.execute("INSERT INTO users (id, username) VALUES ($1, $2) ON CONFLICT DO NOTHING",
                       message.from_user.id, message.from_user.username)
    await message.answer(
        "Добро пожаловать в <b>Клуб «Инвестор»</b> 💎\n\nВнутри:\n📈 ежедневная аналитика рынка\n"
        "💬 закрытый чат участников\n🎥 эфиры с разбором портфелей каждую среду",
        reply_markup=ikb([[("💳 Тарифы и оплата", "plans")], [("🎁 7 дней бесплатно", "trial")],
                          [("❓ Частые вопросы", "faq")]]))


@router.callback_query(F.data == "plans")
async def plans(cb: CallbackQuery):
    await cb.message.answer("Выберите тариф:", reply_markup=ikb(
        [[(f"{'⭐ ' if k == 'm12' else ''}{n} · {p:,} ₽".replace(",", " "), f"buy:{k}")] for k, (n, p, _) in PLANS.items()]))
    await cb.answer()


@router.callback_query(F.data.startswith("buy:"))
async def buy(cb: CallbackQuery, bot: Bot):
    plan = cb.data[4:]
    name, price, _ = PLANS[plan]
    await bot.send_invoice(
        cb.message.chat.id, title=f"Клуб «Инвестор» · {name}",
        description="Автопродление можно отключить в любой момент", payload=f"sub:{plan}",
        provider_token=PAY_TOKEN, currency="RUB", prices=[LabeledPrice(label=name, amount=price * 100)],
        provider_data='{"save_payment_method": true}')
    await cb.answer()


@router.callback_query(F.data == "trial")
async def trial(cb: CallbackQuery, bot: Bot):
    used = await pool.fetchval("SELECT trial_used FROM users WHERE id=$1", cb.from_user.id)
    if used:
        await cb.answer("Пробный период уже использован", show_alert=True)
        return
    await activate(bot, cb.from_user.id, days=7, plan="trial")
    await pool.execute("UPDATE users SET trial_used = true WHERE id=$1", cb.from_user.id)
    await cb.answer()


@router.pre_checkout_query()
async def pre_checkout(q: PreCheckoutQuery):
    await q.answer(ok=True)


@router.message(F.successful_payment)
async def paid(message: Message, bot: Bot):
    plan = message.successful_payment.invoice_payload.split(":")[1]
    await pool.execute(
        "INSERT INTO payments (user_id, plan, amount, charge_id) VALUES ($1, $2, $3, $4)",
        message.from_user.id, plan, message.successful_payment.total_amount // 100,
        message.successful_payment.provider_payment_charge_id)
    await activate(bot, message.from_user.id, days=PLANS[plan][2], plan=plan)


async def activate(bot: Bot, user_id: int, days: int, plan: str):
    until = await pool.fetchval(
        "UPDATE users SET plan=$2, paid_until = GREATEST(COALESCE(paid_until, now()), now()) + $3::interval "
        "WHERE id=$1 RETURNING paid_until", user_id, plan, timedelta(days=days))
    links = []
    for chat in (CHANNEL_ID, CHAT_ID):  # одноразовые ссылки на 24 часа
        await bot.unban_chat_member(chat, user_id, only_if_banned=True)
        link = await bot.create_chat_invite_link(chat, member_limit=1, expire_date=datetime.now() + timedelta(days=1))
        links.append(link.invite_link)
    await bot.send_message(
        user_id, f"🎉 <b>Подписка активна до {until:%d.%m.%Y}</b>\n\nВаши персональные ссылки (24 часа, одно вступление):",
        reply_markup=ikb([[("📢 Вступить в канал", links[0])], [("💬 Вступить в чат", links[1])]]))
    for admin in ADMINS:
        await bot.send_message(admin, f"💰 Новая оплата: id {user_id} · {plan}")


@router.chat_join_request()
async def join_request(req: ChatJoinRequest):
    active = await pool.fetchval("SELECT paid_until > now() FROM users WHERE id=$1", req.from_user.id)
    await (req.approve() if active else req.decline())


@router.message(Command("profile"))
async def profile(message: Message):
    u = await pool.fetchrow("SELECT * FROM users WHERE id=$1", message.from_user.id)
    if not u or not u["paid_until"]:
        await message.answer("Подписки пока нет. /start — посмотреть тарифы")
        return
    await message.answer(
        f"👤 <b>Ваш профиль</b>\n\nТариф: {PLANS.get(u['plan'], ('пробный',))[0]}\n"
        f"Действует до: {u['paid_until']:%d.%m.%Y}\nАвтопродление: {'✅' if u['autorenew'] else '❌'}")


@router.message(Command("admin"), F.from_user.id.in_(ADMINS))
async def admin(message: Message):
    s = await pool.fetchrow("""
        SELECT count(*) FILTER (WHERE paid_until > now()) AS active,
               (SELECT coalesce(sum(amount), 0) FROM payments WHERE created_at > now() - interval '30 days') AS mrr,
               count(*) FILTER (WHERE paid_until BETWEEN now() - interval '30 days' AND now()) AS churn
        FROM users""")
    await message.answer(f"📊 Активных: <b>{s['active']}</b>\nВыручка за 30 дней: <b>{s['mrr']:,} ₽</b>\n"
                         f"Не продлили за 30 дней: {s['churn']}\n\n/broadcast текст — рассылка активным".replace(",", " "))


@router.message(Command("broadcast"), F.from_user.id.in_(ADMINS))
async def broadcast(message: Message, bot: Bot):
    text = message.text.partition(" ")[2]
    ids = await pool.fetch("SELECT id FROM users WHERE paid_until > now()")
    sent = 0
    for row in ids:
        try:
            await bot.send_message(row["id"], text)
            sent += 1
        except Exception:
            pass
        await asyncio.sleep(0.04)  # лимит Telegram ~30 сообщений/сек
    await message.answer(f"📣 Рассылка отправлена: {sent} из {len(ids)}")


async def watchdog(bot: Bot):
    """Каждый час: напоминания за 3 дня и исключение тех, у кого подписка закончилась."""
    while True:
        soon = await pool.fetch("SELECT id FROM users WHERE paid_until::date = (now() + interval '3 days')::date "
                                "AND NOT reminded")
        for u in soon:
            await bot.send_message(u["id"], "⏰ Подписка заканчивается через 3 дня. Продлим со скидкой 10%?",
                                   reply_markup=ikb([[("🔁 Продлить за 891 ₽", "buy:m1")]]))
            await pool.execute("UPDATE users SET reminded = true WHERE id=$1", u["id"])
        expired = await pool.fetch("SELECT id FROM users WHERE paid_until < now() AND in_channel")
        for u in expired:
            for chat in (CHANNEL_ID, CHAT_ID):
                await bot.ban_chat_member(chat, u["id"])
                await bot.unban_chat_member(chat, u["id"])  # исключаем без вечного бана
            await pool.execute("UPDATE users SET in_channel = false, reminded = false WHERE id=$1", u["id"])
        await asyncio.sleep(3600)


async def main():
    global pool
    pool = await asyncpg.create_pool(os.environ["DATABASE_URL"])
    bot = Bot(os.environ["BOT_TOKEN"], default=DefaultBotProperties(parse_mode="HTML"))
    dp = Dispatcher()
    dp.include_router(router)
    asyncio.create_task(watchdog(bot))
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
