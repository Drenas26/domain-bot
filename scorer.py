def parse_line(line: str) -> list[str]:
    parts = [p.strip() for p in line.strip().split('|')]
    if parts and parts[-1] == '':
        parts = parts[:-1]
    while len(parts) < 9:
        parts.append('-')
    return parts[:9]


def build_line(parts: list[str]) -> str:
    while len(parts) < 9:
        parts.append('-')
    return ' | '.join(parts[:9]) + ' |'


def field_is_empty(value: str) -> bool:
    if value is None:
        return True
    value = str(value).strip()
    return value == '' or value == '-'


def score_result(line: str) -> int:
    parts = parse_line(line)
    company = parts[2]
    address = parts[3]
    city = parts[4]
    region = parts[5]
    postal_code = parts[6]

    score = 0
    if not field_is_empty(address):
        score += 50
    if not field_is_empty(company):
        score += 20
    if not field_is_empty(city):
        score += 15
    if not field_is_empty(region):
        score += 8
    if not field_is_empty(postal_code):
        score += 7
    return score


def needs_fallback(line: str) -> bool:
    parts = parse_line(line)
    address = parts[3]
    if field_is_empty(address):
        return True
    return score_result(line) < 70


def merge_results(main_line: str, fallback_line: str) -> str:
    """
    Основной бот — источник истины.
    Fallback используется только для дозаполнения пустых полей.

    Важно: address + city + region + postal_code считаются единым адресным блоком.
    Если main.address пустой, а fallback.address найден, весь адресный блок берется из fallback.
    Это не допускает смешивания города из main и региона из fallback.
    """
    main = parse_line(main_line)
    fallback = parse_line(fallback_line)
    result = main.copy()

    # domain, country, company
    for idx in [0, 1, 2]:
        if field_is_empty(result[idx]) and not field_is_empty(fallback[idx]):
            result[idx] = fallback[idx]

    # address block: address, city, region, postal
    if field_is_empty(main[3]) and not field_is_empty(fallback[3]):
        result[3] = fallback[3]
        result[4] = fallback[4]
        result[5] = fallback[5]
        result[6] = fallback[6]
    else:
        # Если адрес в main уже есть — не заменяем его, но пустые части можно дозаполнить.
        for idx in [4, 5, 6]:
            if field_is_empty(result[idx]) and not field_is_empty(fallback[idx]):
                result[idx] = fallback[idx]

    # extra, phone
    for idx in [7, 8]:
        if field_is_empty(result[idx]) and not field_is_empty(fallback[idx]):
            result[idx] = fallback[idx]

    return build_line(result)


def choose_best_line(main_line: str, fallback_text: str) -> str:
    fallback_lines = [line.strip() for line in fallback_text.splitlines() if line.strip() and '|' in line]
    if not fallback_lines:
        return main_line

    best_line = main_line
    best_score = score_result(main_line)

    for fallback_line in fallback_lines:
        merged = merge_results(main_line, fallback_line)
        merged_score = score_result(merged)
        if merged_score > best_score:
            best_line = merged
            best_score = merged_score
    return best_line


def dedupe_lines(lines: list[str]) -> list[str]:
    seen = set()
    unique = []
    for line in lines:
        normalized = ' '.join(line.strip().split())
        if not normalized:
            continue
        if normalized in seen:
            continue
        seen.add(normalized)
        unique.append(line)
    return unique
