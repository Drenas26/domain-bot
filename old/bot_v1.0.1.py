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
    "terms", "regulamin", "gdpr"
]

FORCED_PATHS = [
    "",
    "/contact",
    "/contact/",
    "/contact-us",
    "/contact-us/",
    "/contacts",
    "/contacts/",
    "/about",
    "/about/",
    "/about-us",
    "/about-us/",
    "/company",
    "/company/",
    "/impressum",
    "/impressum/",
    "/legal",
    "/legal/",
    "/mentions-legales",
    "/mentions-legales/",
    "/aviso-legal",
    "/aviso-legal/",
    "/privacy",
    "/privacy/",
    "/privacy-policy",
    "/privacy-policy/",
    "/datenschutz",
    "/datenschutz/",
    "/kontakt",
    "/kontakt/",
    "/contato",
    "/contato/",
    "/contacto",
    "/contacto/",
    "/contatti",
    "/contatti/",
    "/iletisim",
    "/iletisim/",
    "/lien-he",
    "/lien-he/",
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
    text = re.sub(r"\n+", "\n", text)

    return text.strip()


def extract_phones_from_html(html: str) -> list[str]:
    phones = set()

    for match in re.findall(r'href=["\']tel:([^"\']+)["\']', html, flags=re.I):
        phone = match.strip()
        if phone:
            phones.add(phone)

    patterns = [
        r'\+?\d[\d\s()./-]{6,}\d',
        r'\(?\d{2,5}\)?[\s.-]?\d{3,5}[\s.-]?\d{3,5}',
    ]

    for pattern in patterns:
        for match in re.findall(pattern, html):
            phone = match.strip()
            digits = re.sub(r"\D", "", phone)

            if len(digits) >= 7:
                phones.add(phone)

    cleaned = []

    for phone in phones:
        phone = re.sub(r"\s+", " ", phone).strip()

        if len(phone) > 40:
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

    return list(links)[:20]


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

    urls_to_check.append(homepage_url)

    found_links = find_internal_links(homepage_html, homepage_url, domain)
    urls_to_check.extend(found_links)

    for path in FORCED_PATHS:
        forced_url = urljoin(base_url, path)
        urls_to_check.append(forced_url)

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
            continue

        text = extract_text(html, url)

        phones = extract_phones_from_html(html)
        emails = extract_emails_from_html(html)

        if not text and not phones and not emails:
            continue

        output.append("=== PAGE ===")
        output.append(url)
        output.append("")

        if text:
            output.append(text[:9000])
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

        if checked_count >= 15:
            break

    if checked_count == 0:
        output.append("STATUS: no_pages_loaded")

    return "\n".join(output)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Пришли список доменов, каждый с новой строки.\n\n"
        "Я проверю главную страницу, футер, внутренние страницы "
        "Contact/About/Privacy/Legal и дополнительно извлеку телефоны из HTML."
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

    all_results = []

    for i, domain in enumerate(domains, start=1):
        await update.message.reply_text(
            f"Проверяю {i}/{len(domains)}: {domain}"
        )

        try:
            collected = collect_domain_text(domain)

            extracted = extract_company_lines(
                domain=domain,
                collected_text=collected,
            )

            all_results.append(extracted)

        except Exception as e:
            all_results.append(
                f"{domain} | требуется ручная проверка | ошибка: {str(e)}"
            )

    result_path.write_text(
        "\n".join(all_results),
        encoding="utf-8"
    )

    await update.message.reply_document(
        document=result_path.open("rb"),
        filename=result_path.name,
        caption=f"Готово. Обработано доменов: {len(domains)}"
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