import os
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
import trafilatura
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from telegram import Update
from telegram.ext import Application, CommandHandler, MessageHandler, ContextTypes, filters

from extractor import extract_company_lines
from fallback_engine import ask_openai_web
from scorer import score_result, needs_fallback, choose_best_line, dedupe_lines


load_dotenv()

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")

RESULTS_DIR = Path("results")
RESULTS_DIR.mkdir(exist_ok=True)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0 Safari/537.36"
    )
}

KEYWORDS = [
    "contact", "contact-us", "contacts",
    "kontakt", "contato", "contacto", "contatti", "contattaci",
    "iletisim", "liên hệ", "lien-he", "lienhe",
    "about", "about-us", "empresa", "o-nas", "o-firmie",
    "hakkimizda", "hakkımızda",
    "impressum", "legal", "mentions-legales", "mentions-légales",
    "aviso-legal", "aviso legal",
    "privacy", "datenschutz", "politica", "polityka", "kvkk",
    "company", "company-profile", "会社概要",
    "quem-somos", "sobre", "sobre-nos", "nosotros",
    "terms", "regulamin", "gdpr",
    "footer", "support", "help", "customer-service",
    "fale-conosco", "atendimento", "localizacao", "localização",
    "endereco", "endereço", "enderecos", "endereços"
]

FORCED_PATHS = [
    "",
    "/contact", "/contact/", "/contact-us", "/contact-us/",
    "/contacts", "/contacts/", "/support", "/support/", "/help", "/help/",
    "/about", "/about/", "/about-us", "/about-us/",
    "/company", "/company/",
    "/impressum", "/impressum/",
    "/legal", "/legal/",
    "/mentions-legales", "/mentions-legales/",
    "/mentions-légales", "/mentions-légales/",
    "/aviso-legal", "/aviso-legal/",
    "/privacy", "/privacy/", "/privacy-policy", "/privacy-policy/",
    "/datenschutz", "/datenschutz/",
    "/kontakt", "/kontakt/",
    "/contato", "/contato/",
    "/contacto", "/contacto/",
    "/contatti", "/contatti/",
    "/iletisim", "/iletisim/",
    "/lien-he", "/lien-he/",
    "/sobre", "/sobre/",
    "/sobre-nos", "/sobre-nos/",
    "/quem-somos", "/quem-somos/",
    "/fale-conosco", "/fale-conosco/",
    "/atendimento", "/atendimento/",
    "/localizacao", "/localizacao/",
    "/localização", "/localização/",
    "/endereco", "/endereco/",
    "/endereço", "/endereço/",
    "/会社概要",
]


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


def normalize_domain(domain: str) -> str:
    return domain.replace("www.", "").lower().strip()


def fetch_url(url: str, timeout: int = 15) -> tuple[str | None, str | None]:
    try:
        response = requests.get(
            url,
            headers=HEADERS,
            timeout=timeout,
            allow_redirects=True,
            verify=True,
        )
        if response.status_code >= 400:
            return None, f"HTTP {response.status_code}"
        return response.text, None
    except Exception as e:
        return None, str(e)


def try_homepage(domain: str) -> tuple[str | None, str | None]:
    variants = [
        f"https://www.{domain}",
        f"https://{domain}",
        f"http://www.{domain}",
        f"http://{domain}",
    ]
    for url in variants:
        html, error = fetch_url(url)
        if html:
            return url, html
    return None, None


def extract_text(html: str, url: str) -> str:
    try:
        text = trafilatura.extract(html, url=url)
        if text and len(text.strip()) > 50:
            return text.strip()
    except Exception:
        pass

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = soup.get_text("\n", strip=True)
    return re.sub(r"\n+", "\n", text).strip()


def extract_footer_text(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    footer_parts = []

    for footer in soup.find_all("footer"):
        text = footer.get_text("\n", strip=True)
        if text:
            footer_parts.append(text)

    for tag in soup.find_all(True):
        class_value = " ".join(tag.get("class", [])) if tag.get("class") else ""
        id_value = tag.get("id", "")
        marker = f"{class_value} {id_value}".lower()
        if "footer" in marker or "rodape" in marker or "rodapé" in marker:
            text = tag.get_text("\n", strip=True)
            if text:
                footer_parts.append(text)

    seen = set()
    unique_parts = []
    for part in footer_parts:
        clean = re.sub(r"\n+", "\n", part).strip()
        if clean and clean not in seen:
            seen.add(clean)
            unique_parts.append(clean)
    return "\n\n".join(unique_parts).strip()


def extract_phones_from_html(html: str) -> list[str]:
    phones = set()

    for match in re.findall(r'href=["\']tel:([^"\']+)["\']', html, flags=re.I):
        phone = match.strip()
        if phone:
            phones.add(phone)

    patterns = [
        r'\+\d{1,4}[\s()./-]?\d[\d\s()./-]{6,}\d',
        r'\(\d{2,4}\)\s?\d{3,5}[-\s]?\d{3,5}',
        r'\b\d{2,5}[-\s]\d{3,5}[-\s]\d{3,5}\b',
        r'\b\d{4,5}[-\s]\d{4}\b',
    ]

    for pattern in patterns:
        for match in re.findall(pattern, html):
            phone = match.strip()
            digits = re.sub(r"\D", "", phone)
            if len(digits) < 7:
                continue
            if re.fullmatch(r"20\d{2}[-/ ]?\d{2}[-/ ]?\d{2}", phone):
                continue
            if re.fullmatch(r"20\d{6,}", digits):
                continue
            phones.add(phone)

    cleaned = []
    for phone in phones:
        phone = re.sub(r"\s+", " ", phone).strip()
        digits = re.sub(r"\D", "", phone)
        if len(phone) <= 45 and len(digits) >= 7:
            cleaned.append(phone)
    return sorted(set(cleaned))


def extract_emails_from_html(html: str) -> list[str]:
    return sorted(set(re.findall(
        r'[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+',
        html
    )))


def find_internal_links(html: str, base_url: str, original_domain: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    links = set()
    original_domain_norm = normalize_domain(original_domain)

    for a in soup.find_all("a", href=True):
        href = a.get("href", "").strip()
        link_text = a.get_text(" ", strip=True).lower()
        if not href:
            continue
        full_url = urljoin(base_url, href)
        parsed = urlparse(full_url)
        if not parsed.netloc:
            continue
        link_domain = normalize_domain(parsed.netloc)
        if not link_domain.endswith(original_domain_norm):
            continue
        combined = f"{href} {link_text}".lower()
        if any(keyword.lower() in combined for keyword in KEYWORDS):
            links.add(full_url.split("#")[0].strip())
    return list(links)[:25]


def collect_domain_text(domain: str) -> str:
    output = ["=== DOMAIN ===", domain, ""]
    homepage_url, homepage_html = try_homepage(domain)

    if not homepage_url or not homepage_html:
        output.append("STATUS: homepage_not_loaded")
        output.append(f"Could not load homepage for {domain}")
        return "\n".join(output)

    base_parsed = urlparse(homepage_url)
    base_url = f"{base_parsed.scheme}://{base_parsed.netloc}"

    urls_to_check = [homepage_url]
    urls_to_check.extend(find_internal_links(homepage_html, homepage_url, domain))
    for path in FORCED_PATHS:
        urls_to_check.append(urljoin(base_url, path))

    seen = set()
    unique_urls = []
    for url in urls_to_check:
        clean_url = url.split("#")[0].strip()
        if clean_url not in seen:
            seen.add(clean_url)
            unique_urls.append(clean_url)

    output.append("=== URLS TO CHECK ===")
    output.extend(unique_urls)
    output.append("")

    checked_count = 0
    for url in unique_urls:
        html, error = fetch_url(url)
        if error or not html:
            output.extend(["=== PAGE ERROR ===", url, f"ERROR: {error or 'not loaded'}", ""])
            continue

        text = extract_text(html, url)
        footer_text = extract_footer_text(html)
        phones = extract_phones_from_html(html)
        emails = extract_emails_from_html(html)

        if not text and not footer_text and not phones and not emails:
            continue

        output.extend(["=== PAGE ===", url, ""])
        if text:
            output.extend(["=== MAIN TEXT ===", text[:9000], ""])
        if footer_text:
            output.extend(["=== FOOTER TEXT ===", footer_text[:5000], ""])
        if phones:
            output.append("=== EXTRACTED PHONES FROM HTML ===")
            output.extend(phones)
            output.append("")
        if emails:
            output.append("=== EXTRACTED EMAILS FROM HTML ===")
            output.extend(emails)
            output.append("")

        checked_count += 1
        if checked_count >= 18:
            break

    if checked_count == 0:
        output.append("STATUS: no_pages_loaded")
    return "\n".join(output)


def get_latest_progress_file() -> Path | None:
    files = sorted(RESULTS_DIR.glob("progress_*.txt"), key=lambda p: p.stat().st_mtime, reverse=True)
    return files[0] if files else None


def load_processed_domains(progress_path: Path | None) -> set[str]:
    if not progress_path or not progress_path.exists():
        return set()
    return {line.strip() for line in progress_path.read_text(encoding="utf-8").splitlines() if line.strip()}


def save_partial_files(
    final_path: Path,
    main_path: Path,
    debug_path: Path,
    progress_path: Path,
    fallback_used_path: Path,
    manual_review_path: Path,
    final_results: list[str],
    main_results: list[str],
    debug_results: list[str],
    processed_domains: list[str],
    fallback_used: list[str],
    manual_review: list[str],
) -> None:
    final_results[:] = dedupe_lines(final_results)
    main_results[:] = dedupe_lines(main_results)
    processed_domains[:] = dedupe_lines(processed_domains)
    manual_review[:] = dedupe_lines(manual_review)

    final_path.write_text("\n".join(final_results), encoding="utf-8")
    main_path.write_text("\n".join(main_results), encoding="utf-8")
    debug_path.write_text("\n".join(debug_results), encoding="utf-8")
    progress_path.write_text("\n".join(processed_domains), encoding="utf-8")
    fallback_used_path.write_text("\n\n".join(fallback_used), encoding="utf-8")
    manual_review_path.write_text("\n".join(manual_review), encoding="utf-8")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Пришли список доменов, каждый с новой строки.\n\n"
        "Я выполню двухэтапную проверку:\n"
        "1. Основной парсер по сайту.\n"
        "2. Если адрес отсутствует или score < 70 — fallback через Web Search.\n\n"
        "Итоговый формат:\n"
        "домен | страна | компания | адрес | город | регион | индекс | доп инфо | телефон |\n\n"
        "Прогресс сохраняется после каждого домена.\n"
        "Чтобы продолжить после обрыва, отправь: /resume"
    )


async def resume(update: Update, context: ContextTypes.DEFAULT_TYPE):
    latest = get_latest_progress_file()
    if not latest:
        await update.message.reply_text("Не нашел progress-файлы в папке results.")
        return

    processed = load_processed_domains(latest)
    context.user_data["resume_progress_file"] = str(latest)

    await update.message.reply_text(
        f"Последний progress-файл: {latest.name}\n"
        f"Уже обработано доменов: {len(processed)}\n\n"
        "Теперь пришли полный исходный список доменов ещё раз. "
        "Я пропущу уже обработанные домены и продолжу только по оставшимся."
    )


async def handle_domains(update: Update, context: ContextTypes.DEFAULT_TYPE):
    domains = clean_domains(update.message.text)
    if not domains:
        await update.message.reply_text("Не нашел домены в сообщении.")
        return

    resume_progress_file = context.user_data.pop("resume_progress_file", None)
    already_processed = set()

    if resume_progress_file:
        already_processed = load_processed_domains(Path(resume_progress_file))
        domains_to_process = [d for d in domains if d not in already_processed]
        await update.message.reply_text(
            f"Режим продолжения.\n"
            f"В исходном списке: {len(domains)}\n"
            f"Уже было обработано: {len(already_processed)}\n"
            f"Осталось обработать: {len(domains_to_process)}"
        )
    else:
        domains_to_process = domains
        await update.message.reply_text(f"Начинаю двухэтапную обработку. Доменов: {len(domains_to_process)}")

    if not domains_to_process:
        await update.message.reply_text("Все домены из списка уже были обработаны.")
        return

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    final_path = RESULTS_DIR / f"company_data_final_{timestamp}.txt"
    main_path = RESULTS_DIR / f"company_data_main_{timestamp}.txt"
    debug_path = RESULTS_DIR / f"debug_pages_{timestamp}.txt"
    progress_path = RESULTS_DIR / f"progress_{timestamp}.txt"
    fallback_used_path = RESULTS_DIR / f"fallback_used_{timestamp}.txt"
    manual_review_path = RESULTS_DIR / f"manual_review_{timestamp}.txt"

    final_results = []
    main_results = []
    debug_results = []
    processed_domains = list(already_processed) if already_processed else []
    fallback_used = []
    manual_review = []

    for i, domain in enumerate(domains_to_process, start=1):
        await update.message.reply_text(f"Проверяю {i}/{len(domains_to_process)}: {domain}")
        try:
            collected = collect_domain_text(domain)
            debug_results.append(collected)
            debug_results.append("\n" + "=" * 100 + "\n")

            main_result = extract_company_lines(domain=domain, collected_text=collected).strip()
            main_result = main_result.replace("```text", "").replace("```", "").strip()
            main_results.append(main_result)

            final_result = main_result
            main_score = score_result(main_result)

            if needs_fallback(main_result):
                await update.message.reply_text(f"Fallback для {domain}: score={main_score}")
                fallback_text = ask_openai_web(domain)
                final_result = choose_best_line(main_result, fallback_text)
                fallback_used.append(
                    f"DOMAIN: {domain}\n"
                    f"MAIN_SCORE: {main_score}\n\n"
                    f"MAIN:\n{main_result}\n\n"
                    f"FALLBACK:\n{fallback_text}\n\n"
                    f"FINAL:\n{final_result}\n"
                    f"{'=' * 100}"
                )

            final_results.append(final_result)
            processed_domains.append(domain)

            if needs_fallback(final_result):
                manual_review.append(final_result)

        except Exception as e:
            error_line = f"{domain} | - | требуется ручная проверка | - | - | - | - | ошибка: {str(e)} | - |"
            final_results.append(error_line)
            main_results.append(error_line)
            processed_domains.append(domain)
            manual_review.append(error_line)
            debug_results.extend(["=== DOMAIN ===", domain, "", f"ERROR: {str(e)}", "\n" + "=" * 100 + "\n"])

        save_partial_files(
            final_path=final_path,
            main_path=main_path,
            debug_path=debug_path,
            progress_path=progress_path,
            fallback_used_path=fallback_used_path,
            manual_review_path=manual_review_path,
            final_results=final_results,
            main_results=main_results,
            debug_results=debug_results,
            processed_domains=processed_domains,
            fallback_used=fallback_used,
            manual_review=manual_review,
        )

    await update.message.reply_document(document=final_path.open("rb"), filename=final_path.name, caption=f"Готово. Итоговый файл. Обработано доменов: {len(domains_to_process)}")
    await update.message.reply_document(document=main_path.open("rb"), filename=main_path.name, caption="Результат только основного парсера")
    await update.message.reply_document(document=fallback_used_path.open("rb"), filename=fallback_used_path.name, caption="Домены, по которым использовался fallback")
    await update.message.reply_document(document=manual_review_path.open("rb"), filename=manual_review_path.name, caption="Домены, которые всё ещё требуют ручной проверки")
    await update.message.reply_document(document=progress_path.open("rb"), filename=progress_path.name, caption="Progress-файл")


def main():
    if not BOT_TOKEN:
        raise RuntimeError("Не найден TELEGRAM_BOT_TOKEN в .env")

    app = Application.builder().token(BOT_TOKEN).build()
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("resume", resume))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_domains))

    print("Combined domain bot started...")
    app.run_polling()


if __name__ == "__main__":
    main()
