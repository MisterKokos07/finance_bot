import asyncio
import os
from datetime import date, datetime
from pathlib import Path

from aiogram import Bot, Dispatcher, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import Message
from dotenv import load_dotenv
from sqlalchemy import delete, select

from database import SessionLocal, init_db
from models import Expense, Revenue, UserTotal


router = Router()


class RevenueForm(StatesGroup):
    waiting_date = State()
    waiting_amount = State()


class ExpenseForm(StatesGroup):
    waiting_date = State()
    waiting_amount = State()
    waiting_reason = State()


def parse_operation_date(value: str) -> date | None:
    text = value.strip().casefold()
    if text == "сегодня":
        return date.today()

    try:
        return datetime.strptime(value.strip(), "%d.%m.%Y").date()
    except ValueError:
        return None


def parse_amount(value: str) -> int | None:
    normalized = value.strip().replace(" ", "")
    if not normalized.isdigit():
        return None

    amount = int(normalized)
    if amount <= 0:
        return None
    return amount


def format_date(value: date) -> str:
    return value.strftime("%d.%m.%Y")


def get_or_create_total(session, user_id: int) -> UserTotal:
    total = session.get(UserTotal, user_id)
    if total is None:
        total = UserTotal(user_id=user_id, total_revenue=0, total_expense=0)
        session.add(total)
        session.flush()
    return total


def split_long_message(text: str, limit: int = 3900) -> list[str]:
    if len(text) <= limit:
        return [text]

    messages = []
    current = []
    current_length = 0

    for line in text.splitlines():
        line_length = len(line) + 1
        if current and current_length + line_length > limit:
            messages.append("\n".join(current))
            current = []
            current_length = 0
        current.append(line)
        current_length += line_length

    if current:
        messages.append("\n".join(current))
    return messages


@router.message(Command("start"))
async def start_command(message: Message) -> None:
    user_name = message.from_user.full_name if message.from_user else "пользователь"
    await message.answer(f"Привет, {user_name}")


@router.message(Command("help"))
async def help_command(message: Message) -> None:
    await message.answer(
        "Команды бота:\n\n"
        "/start - начать работу. Бот поприветствует вас по имени.\n\n"
        "Доход - начать добавление дохода. Можно написать Доход, доход, ДОХОД "
        "или любым другим сочетанием регистра. Бот задаст вопросы, на которые "
        "вы отвечаете по очереди: день дохода, сумма дохода. На вопрос дня "
        "Доход/Расход вы отвечаете сегодня или дд.мм.гггг, например 10.06.2026. "
        "Сумму пишите целым числом, например 2000.\n\n"
        "Расход - начать добавление расхода. Можно написать Расход, расход, "
        "РАСХОД или любым другим сочетанием регистра. Бот задаст вопросы, "
        "на которые вы отвечаете по очереди: день расхода, сумма расхода, "
        "на что вы потратили эти деньги. Причину напишите обычным текстом. "
        "Все, что вы напишите, будете видеть только вы.\n\n"
        "/info - показать общую статистику:\n"
        "Сумма доходов, сумма расходов и остаток.\n\n"
        "/list_revenues - вывести список доходов в формате день - доход.\n\n"
        "/list_expenses - вывести список расходов в формате "
        "день - расход - на что потратил.\n\n"
        "/reset - удалить все ваши доходы и расходы, чтобы начать заново."
    )


@router.message(Command("info"))
async def info_command(message: Message) -> None:
    user_id = message.from_user.id

    with SessionLocal() as session:
        total = get_or_create_total(session, user_id)
        session.commit()

        total_revenue = total.total_revenue
        total_expense = total.total_expense
        balance = total_revenue - total_expense

    await message.answer(
        f"Сумма доходов: {total_revenue}₽\n"
        f"Сумма расходов: {total_expense}₽\n"
        f"Остаток: {balance}₽"
    )


@router.message(Command("list_revenues"))
async def list_revenues_command(message: Message) -> None:
    user_id = message.from_user.id

    with SessionLocal() as session:
        revenues = session.scalars(
            select(Revenue)
            .where(Revenue.user_id == user_id)
            .order_by(Revenue.operation_date, Revenue.id)
        ).all()

    if not revenues:
        await message.answer("Доходов пока нет.")
        return

    text = "\n".join(
        f"{format_date(revenue.operation_date)} - {revenue.amount}₽"
        for revenue in revenues
    )
    for part in split_long_message(text):
        await message.answer(part)


@router.message(Command("list_expenses"))
async def list_expenses_command(message: Message) -> None:
    user_id = message.from_user.id

    with SessionLocal() as session:
        expenses = session.scalars(
            select(Expense)
            .where(Expense.user_id == user_id)
            .order_by(Expense.operation_date, Expense.id)
        ).all()

    if not expenses:
        await message.answer("Расходов пока нет.")
        return

    text = "\n".join(
        f"{format_date(expense.operation_date)} - {expense.amount}₽ - {expense.reason}"
        for expense in expenses
    )
    for part in split_long_message(text):
        await message.answer(part)


@router.message(Command("reset"))
async def reset_command(message: Message, state: FSMContext) -> None:
    user_id = message.from_user.id

    with SessionLocal() as session:
        session.execute(delete(Revenue).where(Revenue.user_id == user_id))
        session.execute(delete(Expense).where(Expense.user_id == user_id))

        total = get_or_create_total(session, user_id)
        total.total_revenue = 0
        total.total_expense = 0

        session.commit()

    await state.clear()
    await message.answer("Ваши доходы и расходы обнулены.")


@router.message(F.text.casefold() == "доход")
async def start_revenue_flow(message: Message, state: FSMContext) -> None:
    await state.set_state(RevenueForm.waiting_date)
    await message.answer("Какого числа был доход? Напишите сегодня или дату в формате дд.мм.гггг.")


@router.message(RevenueForm.waiting_date)
async def revenue_date_received(message: Message, state: FSMContext) -> None:
    operation_date = parse_operation_date(message.text or "")
    if operation_date is None:
        await message.answer("Не понял дату. Напишите сегодня или дату в формате дд.мм.гггг.")
        return

    await state.update_data(operation_date=operation_date.isoformat())
    await state.set_state(RevenueForm.waiting_amount)
    await message.answer("Сумма дохода")


@router.message(RevenueForm.waiting_amount)
async def revenue_amount_received(message: Message, state: FSMContext) -> None:
    amount = parse_amount(message.text or "")
    if amount is None:
        await message.answer("Сумма должна быть целым положительным числом, например 2000.")
        return

    user_id = message.from_user.id
    data = await state.get_data()
    operation_date = date.fromisoformat(data["operation_date"])

    with SessionLocal() as session:
        session.add(Revenue(user_id=user_id, operation_date=operation_date, amount=amount))

        total = get_or_create_total(session, user_id)
        total.total_revenue += amount

        session.commit()

    await state.clear()
    await message.answer(f"Доход {amount}₽ за {format_date(operation_date)} сохранен.")


@router.message(F.text.casefold() == "расход")
async def start_expense_flow(message: Message, state: FSMContext) -> None:
    await state.set_state(ExpenseForm.waiting_date)
    await message.answer("Какого числа был расход? Напишите сегодня или дату в формате дд.мм.гггг.")


@router.message(ExpenseForm.waiting_date)
async def expense_date_received(message: Message, state: FSMContext) -> None:
    operation_date = parse_operation_date(message.text or "")
    if operation_date is None:
        await message.answer("Не понял дату. Напишите сегодня или дату в формате дд.мм.гггг.")
        return

    await state.update_data(operation_date=operation_date.isoformat())
    await state.set_state(ExpenseForm.waiting_amount)
    await message.answer("Сумма расхода")


@router.message(ExpenseForm.waiting_amount)
async def expense_amount_received(message: Message, state: FSMContext) -> None:
    amount = parse_amount(message.text or "")
    if amount is None:
        await message.answer("Сумма должна быть целым положительным числом, например 2000.")
        return

    await state.update_data(amount=amount)
    await state.set_state(ExpenseForm.waiting_reason)
    await message.answer("На что вы потратили эти деньги?")


@router.message(ExpenseForm.waiting_reason)
async def expense_reason_received(message: Message, state: FSMContext) -> None:
    reason = (message.text or "").strip()
    if not reason:
        await message.answer("Напишите причину расхода обычным текстом.")
        return

    user_id = message.from_user.id
    data = await state.get_data()
    operation_date = date.fromisoformat(data["operation_date"])
    amount = int(data["amount"])

    with SessionLocal() as session:
        session.add(
            Expense(
                user_id=user_id,
                operation_date=operation_date,
                amount=amount,
                reason=reason[:255],
            )
        )

        total = get_or_create_total(session, user_id)
        total.total_expense += amount

        session.commit()

    await state.clear()
    await message.answer(f"Расход {amount}₽ за {format_date(operation_date)} сохранен.")


@router.message()
async def unknown_message(message: Message) -> None:
    await message.answer(
        "Я понимаю команды /start, /help, /info, /list_revenues, "
        "/list_expenses, /reset, а также слова Доход и Расход."
    )


async def main() -> None:
    load_dotenv(dotenv_path=Path(__file__).with_name(".env"))
    token = os.getenv("BOT_TOKEN")
    if not token:
        raise RuntimeError("Добавьте BOT_TOKEN в файл .env или переменные окружения.")

    init_db()

    bot = Bot(token=token)
    dispatcher = Dispatcher(storage=MemoryStorage())
    dispatcher.include_router(router)

    await dispatcher.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
