"""
Помощник Нетика — ИИ-бот поддержки интернет-провайдера.
RAG по базе знаний (pgvector + OpenAI), инструменты для проверки договора и аварий,
распознавание голосовых, тикеты в Helpdesk и передача оператору.
Стек: Python 3.12, aiogram 3, OpenAI API, asyncpg + pgvector, httpx.
Автор: Никита Кустов (концепт-проект для портфолио).
"""
import asyncio
import json
import os

import asyncpg
import httpx
from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.types import CallbackQuery, InlineKeyboardButton, Message
from aiogram.utils.keyboard import InlineKeyboardBuilder
from openai import AsyncOpenAI

BOT_TOKEN = os.environ["BOT_TOKEN"]
BILLING_URL = os.environ["BILLING_API_URL"]
HELPDESK_URL = os.environ["HELPDESK_API_URL"]
OPERATORS_CHAT = int(os.environ["OPERATORS_CHAT_ID"])
MODEL = os.environ.get("LLM_MODEL", "gpt-4o-mini")

ai = AsyncOpenAI()
http = httpx.AsyncClient(timeout=10)
router = Router()
pool: asyncpg.Pool | None = None

SYSTEM = """Ты — вежливый помощник поддержки интернет-провайдера «Нетика».
Отвечай кратко, по-русски, с эмпатией. Используй только факты из контекста базы знаний
и результаты инструментов. Если не уверен или клиент просит человека — вызови handoff."""

TOOLS = [
    {"type": "function", "function": {
        "name": "check_contract", "description": "Статус договора, баланс и аварии на узле",
        "parameters": {"type": "object", "properties": {"contract": {"type": "string"}}, "required": ["contract"]}}},
    {"type": "function", "function": {
        "name": "create_ticket", "description": "Создать тикет в Helpdesk",
        "parameters": {"type": "object", "properties": {
            "category": {"type": "string"}, "summary": {"type": "string"}}, "required": ["category", "summary"]}}},
    {"type": "function", "function": {
        "name": "handoff", "description": "Передать диалог живому оператору",
        "parameters": {"type": "object", "properties": {"reason": {"type": "string"}}}}},
]


async def search_kb(query: str, k: int = 4) -> str:
    emb = (await ai.embeddings.create(model="text-embedding-3-small", input=query)).data[0].embedding
    rows = await pool.fetch(
        "SELECT title, body FROM kb_articles ORDER BY embedding <=> $1::vector LIMIT $2", str(emb), k)
    return "\n\n".join(f"## {r['title']}\n{r['body']}" for r in rows)


async def history(chat_id: int) -> list[dict]:
    rows = await pool.fetch(
        "SELECT role, content FROM messages WHERE chat_id=$1 ORDER BY id DESC LIMIT 12", chat_id)
    return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]


async def remember(chat_id: int, role: str, content: str):
    await pool.execute("INSERT INTO messages (chat_id, role, content) VALUES ($1, $2, $3)", chat_id, role, content)


async def call_tool(name: str, args: dict, message: Message, bot: Bot) -> str:
    if name == "check_contract":
        r = await http.get(f"{BILLING_URL}/contracts/{args['contract']}")
        return r.text
    if name == "create_ticket":
        r = await http.post(f"{HELPDESK_URL}/tickets", json={
            "source": "telegram", "user_id": message.from_user.id, **args})
        return r.text
    if name == "handoff":
        await bot.send_message(OPERATORS_CHAT,
                               f"🙋 Клиент {message.from_user.full_name} (id {message.from_user.id}) "
                               f"просит оператора: {args.get('reason', '')}")
        await pool.execute("UPDATE chats SET mode='operator' WHERE chat_id=$1", message.chat.id)
        return '{"ok": true}'
    return "{}"


async def answer(message: Message, bot: Bot, text: str):
    await bot.send_chat_action(message.chat.id, "typing")
    context = await search_kb(text)
    msgs = [{"role": "system", "content": SYSTEM + "\n\nБаза знаний:\n" + context},
            *await history(message.chat.id), {"role": "user", "content": text}]
    await remember(message.chat.id, "user", text)
    for _ in range(4):  # цикл вызова инструментов
        resp = await ai.chat.completions.create(model=MODEL, messages=msgs, tools=TOOLS, temperature=.3)
        choice = resp.choices[0].message
        if not choice.tool_calls:
            await remember(message.chat.id, "assistant", choice.content)
            kb = InlineKeyboardBuilder()
            kb.row(InlineKeyboardButton(text="👨‍💻 Позвать оператора", callback_data="human"))
            await message.answer(choice.content, reply_markup=kb.as_markup())
            return
        msgs.append(choice.model_dump(exclude_none=True))
        for call in choice.tool_calls:
            result = await call_tool(call.function.name, json.loads(call.function.arguments), message, bot)
            msgs.append({"role": "tool", "tool_call_id": call.id, "content": result})


@router.message(F.voice)
async def voice(message: Message, bot: Bot):
    file = await bot.download(message.voice.file_id)
    text = (await ai.audio.transcriptions.create(model="whisper-1", file=("voice.ogg", file))).text
    await message.reply(f"🎙 <i>{text}</i>")
    await answer(message, bot, text)


@router.message(F.text)
async def text(message: Message, bot: Bot):
    mode = await pool.fetchval("SELECT mode FROM chats WHERE chat_id=$1", message.chat.id)
    if mode == "operator":  # диалог ведёт человек — пересылаем в чат операторов
        await message.forward(OPERATORS_CHAT)
        return
    await answer(message, bot, message.text)


@router.callback_query(F.data == "human")
async def human(cb: CallbackQuery, bot: Bot):
    await call_tool("handoff", {"reason": "кнопка в чате"}, cb.message, bot)
    await cb.message.answer("Передал диалог оператору — он ответит здесь в течение 5 минут 👨‍💻")
    await cb.answer()


async def main():
    global pool
    pool = await asyncpg.create_pool(os.environ["DATABASE_URL"])
    bot = Bot(BOT_TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
    dp = Dispatcher()
    dp.include_router(router)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
