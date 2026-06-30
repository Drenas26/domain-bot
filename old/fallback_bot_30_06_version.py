import os
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from openai import OpenAI
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, ContextTypes, filters


load_dotenv()

BOT_TOKEN = os.getenv("TELEGRAM_FALLBACK_BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
OPENAI_MODEL = os.getenv("OPENAI_WEB_MODEL", os.getenv("OPENAI_MODEL", "gpt-4.1"))

RESULTS_DIR = Path("results_fallback")
RESULTS_DIR.mkdir(exist_ok=True)

client = OpenAI(api_key=OPENAI_API_KEY)


SYSTEM_PROMPT = """
Ты ищешь корпоративные данные компании по домену.

Задача:
Найти:
- название компании;
- адрес офиса;
- город;
- регион / область / штат / провинцию;
- почтовый индекс;
- дополнительную информацию об адресе;
- номер телефона.

Формат ответа строго один или несколько рядов:

домен | название компании | адрес | город | регион | индекс | доп инфо об адресе | телефон |

Правила:
1. Используй веб-поиск.
2. В первую очередь ищи данные на самом домене и его внутренних страницах:
   Contact, Contact Us, Kontakt, Contacto, İletişim, Contatti, About, Impressum,
   Mentions légales, Aviso Legal, Privacy, Footer, Company, 会社概要.
3. Если на самом домене данных недостаточно, можно использовать другие открытые источники.
4. Приоритет у полного юридического названия компании.
5. Если есть несколько офисов, выведи каждый офис отдельной строкой.
6. Если данные по полю не найдены — ставь "-".
7. Телефон указывай в том виде, как найден.
8. Если телефонов несколько, выбери основной телефон компании.
9. Не добавляй пояснения, ссылки, Markdown, списки и комментарии.
10. Возвращай только итоговые строки.
"""


def clean_domains(text: str) -> list[str]:
    domains = []

    for line in text.splitlines():
        domain = line.strip()

        if not domain:
            continue

        domain = domain.replace("https://", "").replace("http://", "")
        domain = domain.replace("www.", "")
        domain = domain.split("/")[0].strip()

        if "." in domain:
            domains.append(domain)

    return domains


def ask_openai_web(domain: str) -> str:
    user_prompt = f"""
Собери корпоративные данные компании по сайту:

{domain}

Верни только строки в формате:
домен | название компании | адрес | город | регион | индекс | доп инфо об адресе | телефон |
"""

    response = client.responses.create(
        model=OPENAI_MODEL,
        tools=[{"type": "web_search_preview"}],
        input=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        temperature=0,
    )

    text = response.output_text.strip()

    if not text:
        return f"{domain} | - | - | - | - | - | - | - |"

    text = text.replace("```text", "").replace("```", "").strip()

    return text


def save_partial_files(
    result_path: Path,
    progress_path: Path,
    all_results: list[str],
    processed_domains: list[str],
) -> None:
    result_path.write_text(
        "\n".join(all_results),
        encoding="utf-8"
    )

    progress_path.write_text(
        "\n".join(processed_domains),
        encoding="utf-8"
    )


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Fallback-бот готов.\n\n"
        "Пришли список доменов, каждый с новой строки.\n"
        "Я буду искать данные через OpenAI Web Search и верну TXT-файл.\n\n"
        "Прогресс сохраняется после каждого домена."
    )


async def handle_domains(update: Update, context: ContextTypes.DEFAULT_TYPE):
    domains = clean_domains(update.message.text)

    if not domains:
        await update.message.reply_text("Не нашел домены в сообщении.")
        return

    await update.message.reply_text(
        f"Начинаю fallback-проверку. Доменов: {len(domains)}"
    )

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    result_path = RESULTS_DIR / f"fallback_company_data_{timestamp}.txt"
    progress_path = RESULTS_DIR / f"fallback_progress_{timestamp}.txt"

    all_results = []
    processed_domains = []

    for i, domain in enumerate(domains, start=1):
        await update.message.reply_text(
            f"Fallback-проверка {i}/{len(domains)}: {domain}"
        )

        try:
            result = ask_openai_web(domain)
            all_results.append(result)
            processed_domains.append(domain)

        except Exception as e:
            all_results.append(
                f"{domain} | требуется ручная проверка | ошибка fallback web search: {str(e)}"
            )
            processed_domains.append(domain)

        save_partial_files(
            result_path=result_path,
            progress_path=progress_path,
            all_results=all_results,
            processed_domains=processed_domains,
        )

    await update.message.reply_document(
        document=result_path.open("rb"),
        filename=result_path.name,
        caption=f"Fallback готов. Обработано доменов: {len(domains)}"
    )

    await update.message.reply_document(
        document=progress_path.open("rb"),
        filename=progress_path.name,
        caption="Progress-файл fallback-проверки"
    )


def main():
    if not BOT_TOKEN:
        raise RuntimeError(
            "Не найден TELEGRAM_FALLBACK_BOT_TOKEN или TELEGRAM_BOT_TOKEN в .env"
        )

    if not OPENAI_API_KEY:
        raise RuntimeError("Не найден OPENAI_API_KEY в .env")

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_domains))

    print("Fallback bot started...")
    app.run_polling()


if __name__ == "__main__":
    main()
