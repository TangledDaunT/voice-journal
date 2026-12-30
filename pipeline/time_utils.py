from datetime import datetime, time, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30), "IST")


def parse_journal_time(value):
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, IST)
    text = str(value).strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed_time = time.fromisoformat(text)
        except ValueError:
            return None
        return datetime.combine(datetime.now(IST).date(), parsed_time, IST)
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=IST)
    return parsed.astimezone(IST)


def format_ist(value, include_date=False):
    parsed = parse_journal_time(value)
    if parsed is None:
        return str(value or "")
    pattern = "%d %b %Y, %H:%M:%S" if include_date else "%H:%M:%S"
    return parsed.strftime(pattern) + " IST"
