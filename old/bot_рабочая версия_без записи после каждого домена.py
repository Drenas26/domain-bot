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
    """
    Основной текст страницы.
    Важно: trafilatura часто удаляет footer, поэтому footer достаем отдельно.
    """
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
    text = re.sub(r"\n+", "\n", text)

    return text.strip()


def extract_footer_text(html: str) -> str:
    """
    Отдельный сбор футера.
    Часто именно там лежат адрес, телефон, email и юридическое название.
    """
    soup = BeautifulSoup(html, "html.parser")
    footer_parts = []

    # 1. Стандартный тег <footer>
    for footer in soup.find_all("footer"):
        text = footer.get_text("\n", strip=True)
        if text:
            footer_parts.append(text)

    # 2. Любые блоки, где class/id содержит footer/rodape/rodapé
    for tag in soup.find_all(True):
        class_value = " ".join(tag.get("class", [])) if tag.get("class") else ""
        id_value = tag.get("id", "")
        marker = f"{class_value} {id_value}".lower()

        if "footer" in marker or "rodape" in marker or "rodapé" in marker:
            text = tag.get_text("\n", strip=True)
            if text:
                footer_parts.append(text)

    # 3. Убираем дубли, сохраняя порядок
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

    # Телефоны из href="tel:..."
    for match in re.findall(r'href=["\']tel:([^"\']+)["\']', html, flags=re.I):
        phone = match.strip()
        if phone:
            phones.add(phone)

    # Более аккуратные шаблоны, чтобы не собирать SVG/JS числа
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

            # Отсекаем даты вида 2024-10-10 / 20260615
            if re.fullmatch(r"20\d{2}[-/ ]?\d{2}[-/ ]?\d{2}", phone):
                continue

            if re.fullmatch(r"20\d{6,}", digits):
                continue

            phones.add(phone)

    cleaned = []

    for phone in phones:
        phone = re.sub(r"\s+", " ", phone).strip()
        digits = re.sub(r"\D", "", phone)

        if len(phone) > 45:
            continue

        if len(digits) < 7:
            continue

        cleaned.append(phone)

    return sorted(set(cleaned))


def extract_emails_from_html(html: str) -> list[str]:
    emails = set()

    for match in re.findall(
        r'[a-zA-Z0-9_.+-]+@[a-zA-Z0-9-]+\.[a-zA-Z0-9-.]+',
        html
    ):
        emails.add(match.strip())

    return sorted(emails)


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
            clean_url = full_url.split("#")[0].strip()
            links.add(clean_url)

    return list(links)[:25]


def collect_domain_text(domain: str) -> str:
    output = []

    output.append("=== DOMAIN ===")
    output.append(domain)
    output.append("")

    homepage_url, homepage_html = try_homepage(domain)

    if not homepage_url or not homepage_html:
        output.append("STATUS: homepage_not_loaded")
        output.append(f"Could not load homepage for {domain}")
        return "\n".join(output)

    base_parsed = urlparse(homepage_url)
    base_url = f"{base_parsed.scheme}://{base_parsed.netloc}"

    urls_to_check = []

    # 1. Главная
    urls_to_check.append(homepage_url)

    # 2. Ссылки, найденные на главной
    found_links = find_internal_links(homepage_html, homepage_url, domain)
    urls_to_check.extend(found_links)

    # 3. Принудительные стандартные страницы
    for path in FORCED_PATHS:
        forced_url = urljoin(base_url, path)
        urls_to_check.append(forced_url)

    # 4. Убираем дубли, сохраняя порядок
    seen = set()
    unique_urls = []

    for url in urls_to_check:
        clean_url = url.split("#")[0].strip()

        if clean_url not in seen:
            seen.add(clean_url)
            unique_urls.append(clean_url)

    output.append("=== URLS TO CHECK ===")
    for url in unique_urls:
        output.append(url)
    output.append("")

    checked_count = 0

    for url in unique_urls:
        html, error = fetch_url(url)

        if error or not html:
            output.append("=== PAGE ERROR ===")
            output.append(url)
            output.append(f"ERROR: {error or 'not loaded'}")
            output.append("")
            continue

        text = extract_text(html, url)
        footer_text = extract_footer_text(html)
        phones = extract_phones_from_html(html)
        emails = extract_emails_from_html(html)

        if not text and not footer_text and not phones and not emails:
            continue

        output.append("=== PAGE ===")
        output.append(url)
        output.append("")

        if text:
            output.append("=== MAIN TEXT ===")
            output.append(text[:9000])
            output.append("")

        if footer_text:
            output.append("=== FOOTER TEXT ===")
            output.append(footer_text[:5000])
            output.append("")

        if phones:
            output.append("=== EXTRACTED PHONES FROM HTML ===")
            for phone in phones:
                output.append(phone)
            output.append("")

        if emails:
            output.append("=== EXTRACTED EMAILS FROM HTML ===")
            for email in emails:
                output.append(email)
            output.append("")

        checked_count += 1

        # Ограничение, чтобы не раздувать запрос к OpenAI
        if checked_count >= 18:
            break

    if checked_count == 0:
        output.append("STATUS: no_pages_loaded")

    return "\n".join(output)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Пришли список доменов, каждый с новой строки.\n\n"
        "Я проверю главную страницу, футер, внутренние страницы "
        "Contact/About/Privacy/Legal, отдельно извлеку FOOTER TEXT, "
        "телефоны из HTML и верну TXT с корпоративными данными.\n\n"
        "Также я отправлю debug-файл с собранным текстом страниц до OpenAI."
    )


async def handle_domains(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text
    domains = clean_domains(text)

    if not domains:
        await update.message.reply_text("Не нашел домены в сообщении.")
        return

    await update.message.reply_text(
        f"Начинаю обработку. Доменов: {len(domains)}"
    )

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    result_path = RESULTS_DIR / f"company_data_{timestamp}.txt"
    debug_path = RESULTS_DIR / f"debug_pages_{timestamp}.txt"

    all_results = []
    debug_results = []

    for i, domain in enumerate(domains, start=1):
        await update.message.reply_text(
            f"Проверяю {i}/{len(domains)}: {domain}"
        )

        try:
            collected = collect_domain_text(domain)

            debug_results.append(collected)
            debug_results.append("\n" + "=" * 100 + "\n")

            extracted = extract_company_lines(
                domain=domain,
                collected_text=collected,
            )

            all_results.append(extracted)

        except Exception as e:
            error_line = (
                f"{domain} | требуется ручная проверка | ошибка: {str(e)}"
            )

            all_results.append(error_line)

            debug_results.append("=== DOMAIN ===")
            debug_results.append(domain)
            debug_results.append("")
            debug_results.append(f"ERROR: {str(e)}")
            debug_results.append("\n" + "=" * 100 + "\n")

    result_path.write_text(
        "\n".join(all_results),
        encoding="utf-8"
    )

    debug_path.write_text(
        "\n".join(debug_results),
        encoding="utf-8"
    )

    await update.message.reply_document(
        document=result_path.open("rb"),
        filename=result_path.name,
        caption=f"Готово. Обработано доменов: {len(domains)}"
    )

    await update.message.reply_document(
        document=debug_path.open("rb"),
        filename=debug_path.name,
        caption="Debug-файл: собранный текст страниц до OpenAI"
    )


def main():
    if not BOT_TOKEN:
        raise RuntimeError("Не найден TELEGRAM_BOT_TOKEN в .env")

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_domains))

    print("Bot started...")
    app.run_polling()


if __name__ == "__main__":
    main()
