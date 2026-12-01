import os
import re
import time
import json
import imaplib
import email
import tempfile
import threading
import html
import base64
import math
from io import BytesIO
from datetime import datetime, date, timezone, timedelta
from email.header import decode_header
from zoneinfo import ZoneInfo

import requests
from telegram import ReplyKeyboardMarkup
from telegram.ext import Updater, CommandHandler, MessageHandler, Filters
from docx import Document

# ---------------- ENV ----------------
TOKEN = os.getenv("BOT_TOKEN")
EMAIL_USER = os.getenv("EMAIL_USER")
EMAIL_PASS = os.getenv("EMAIL_PASS")
IMS_API_TOKEN = os.getenv("IMS_API_TOKEN", "").strip()

# ---------------- CACHE ----------------
# DATA_DIR - папка постоянного диска Railway (Volume). Если не задана,
# всё лежит там же, где раньше.
DATA_DIR = os.getenv("DATA_DIR", "").strip() or "."
os.makedirs(DATA_DIR, exist_ok=True)
CACHE_FILE = os.path.join(DATA_DIR, "cache.json")
TAIL_SCAN_LIMIT = 40

# ---------------- GMAIL FILTERS ----------------
SENDER_KEYWORD = "mot.gov.il"

SUBJECT_VARIANTS = [
    "notice to mariner",
    "notice-to-mariner",
    "notice to-mariner",
    "notice-to mariner",
    "notice to mariners",
    "notice-to-mariners",
    "notice to-mariners",
    "notice-to mariners",
]

# ---------------- METAREA ----------------
METAREA_URL = "https://wwmiws.wmo.int/index.php/metareas/bulletinset_download/3/json"

# ---------------- SEALAGOM / NAVAREA III ----------------
SEALAGOM_URL = "https://www.sealagom.com/navarea/3/"
NAVAREA_BOX_LAT_MIN = 30.0
NAVAREA_BOX_LAT_MAX = 38.5
NAVAREA_BOX_LON_MIN = 26.0
NAVAREA_BOX_LON_MAX = 36.5

# ---------------- CAMERI BUOYS ----------------
HAIFA_BUOY_BUTTON = "🛟 Haifa buoy"
ASHDOD_BUOY_BUTTON = "🛟 Ashdod buoy"

CAMERI_QUERY_URL = "https://adva.cameri-eng.com/api/ds/query"
CAMERI_DATASOURCE_UID = "d4fb9d12-3057-41b7-9ce2-36c7320d8a58"
CAMERI_BUOY_LOCATIONS = {
    HAIFA_BUOY_BUTTON: {"name": "Haifa buoy", "location_id": 1},
    ASHDOD_BUOY_BUTTON: {"name": "Ashdod buoy", "location_id": 2},
}

# ---------------- IMS WEATHER ----------------
IMS_API_BASE = "https://api.ims.gov.il/v1/Envista"
IMS_STATION_CACHE_TTL = 6 * 60 * 60
IMS_STATION_INFO_CACHE = {}
IMS_STATIONS_CACHE = {
    "fetched_at": 0,
    "stations": [],
}
ISRAEL_TZ = ZoneInfo("Asia/Jerusalem")

IMS_STATIONS = {
    "🌤 Haifa Technion": "HAIFA TECHNION",
    "🌤 Hadera Port": "HADERA PORT",
    "🏝 Tel Aviv Coast": "TEL AVIV COAST",
    "🌤 Ashdod Port": "ASHDOD PORT",
    "🌤 Ashqelon Port": "ASHQELON PORT",
}

IMS_PRESSURE_STATIONS = {
    "HAIFA TECHNION": "AFEQ",
    "HADERA PORT": "BET DAGAN",
    "TEL AVIV COAST": "BET DAGAN",
    "ASHDOD PORT": "BET DAGAN",
    "ASHQELON PORT": "BET DAGAN",
}

IMS_CHANNEL_ALIASES = {
    "TD": [
        "TD", "TEMP", "TEMPERATURE", "AIR TEMPERATURE", "DRY TEMPERATURE",
        "DRY BULB", "DRYBULB", "TA"
    ],
    "RH": [
        "RH", "HUMIDITY", "RELATIVE HUMIDITY", "RELATIVEHUMIDITY"
    ],
    "BP": [
        "BP", "PRESSURE", "BAROMETRIC PRESSURE", "STATION PRESSURE",
        "SEA LEVEL PRESSURE", "BAROMETER"
    ],
    "Rain": [
        "RAIN", "RAINFALL", "PRECIPITATION", "RR"
    ],
    "WS": [
        "WS", "WIND SPEED", "WINDSPEED", "WIND VELOCITY", "WINDVELOCITY",
        "FF", "VELOCITY"
    ],
    "WD": [
        "WD", "WIND DIRECTION", "WINDDIRECTION", "DD", "DIRECTION"
    ],
    "WSmax": [
        "WSMAX", "MAX WIND SPEED", "MAXWINDSPEED", "MAX GUST", "GUST",
        "WIND GUST", "WINDGUST", "WG", "MAX VELOCITY"
    ],
    "WDmax": [
        "WDMAX", "MAX WIND DIRECTION", "MAXWINDDIRECTION",
        "GUST DIRECTION", "DIRECTION OF MAX GUST"
    ],
}

# ---------------- WEATHER / FORECAST BUTTONS ----------------
FORECAST_BUTTON = "🌤 Forecast Taurus Delta Crusade"
GOV_BUTTON = "📜 Raspan"
NAVAREA_BUTTON = "📜 Navarea III"

WEATHER_BUTTONS = [
    GOV_BUTTON,
    NAVAREA_BUTTON,
    FORECAST_BUTTON,
    HAIFA_BUOY_BUTTON,
    ASHDOD_BUOY_BUTTON,
    "🌤 Haifa Technion",
    "🌤 Hadera Port",
    "🏝 Tel Aviv Coast",
    "🌤 Ashdod Port",
    "🌤 Ashqelon Port",
]

# Временно: кнопки буёв и станций IMS скрыты (код не удалён).
# Чтобы вернуть их, поставь True.
SHOW_LIVE_WEATHER = False

WEATHER_KEYBOARD = [
    [GOV_BUTTON, NAVAREA_BUTTON],
    [FORECAST_BUTTON],
]

if SHOW_LIVE_WEATHER:
    WEATHER_KEYBOARD += [
        ["🌤 Haifa Technion", HAIFA_BUOY_BUTTON],
        ["🌤 Hadera Port", "🌤 Ashqelon Port"],
        ["🌤 Ashdod Port", ASHDOD_BUOY_BUTTON],
        ["🏝 Tel Aviv Coast"],
    ]

# ---------------- LOCK ----------------
MAIL_LOCK = threading.Lock()


def get_main_keyboard():
    return ReplyKeyboardMarkup(
        WEATHER_KEYBOARD,
        resize_keyboard=True,
        one_time_keyboard=False
    )


def load_cache():
    if not os.path.exists(CACHE_FILE):
        return {
            "gmail": [],
            "gmail_initialized": False,
            "gmail_last_uid": 0,
            "raspan": {
                "notices": {},
                "cancellations": {},
                "initialized": False,
            },
            "sealagom": [],
            "sealagom_initialized": False,
        }

    try:
        with open(CACHE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)

        if "gmail" not in data or not isinstance(data["gmail"], list):
            data["gmail"] = []

        if "gmail_initialized" not in data:
            data["gmail_initialized"] = False

        if "gmail_last_uid" not in data:
            data["gmail_last_uid"] = 0

        if "raspan" not in data or not isinstance(data["raspan"], dict):
            data["raspan"] = {}

        if "notices" not in data["raspan"] or not isinstance(data["raspan"]["notices"], dict):
            data["raspan"]["notices"] = {}

        if "cancellations" not in data["raspan"] or not isinstance(data["raspan"]["cancellations"], dict):
            data["raspan"]["cancellations"] = {}

        if "initialized" not in data["raspan"]:
            data["raspan"]["initialized"] = False

        if "sealagom" not in data or not isinstance(data["sealagom"], list):
            data["sealagom"] = []

        if "sealagom_initialized" not in data:
            data["sealagom_initialized"] = False

        return data

    except Exception:
        return {
            "gmail": [],
            "gmail_initialized": False,
            "gmail_last_uid": 0,
            "raspan": {
                "notices": {},
                "cancellations": {},
                "initialized": False,
            },
            "sealagom": [],
            "sealagom_initialized": False,
        }


def save_cache(data):
    tmp_path = CACHE_FILE + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, CACHE_FILE)


cache = load_cache()


# ---------------- HELPERS ----------------
def decode_mime_words(value):
    if not value:
        return ""

    decoded = []
    for part, enc in decode_header(value):
        if isinstance(part, bytes):
            decoded.append(part.decode(enc or "utf-8", errors="ignore"))
        else:
            decoded.append(part)

    return "".join(decoded).strip()


def normalize_message_id(msg):
    raw = (msg.get("Message-ID") or "").strip()
    return raw.strip("<>").strip().lower()


def normalize_subject_for_match(text):
    text = decode_mime_words(text or "").lower().strip()
    text = text.replace("_", " ")
    text = re.sub(r"[-–—]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def subject_matches_notice(subject):
    raw = decode_mime_words(subject or "").lower().strip()
    normalized = normalize_subject_for_match(subject)

    for variant in SUBJECT_VARIANTS:
        if variant in raw:
            return True

    if "notice to mariner" in normalized or "notice to mariners" in normalized:
        return True

    if re.search(r"\bnotice\b.*\bmariner(?:s)?\b", raw, re.I):
        return True

    if re.search(r"\bnotice\b.*\bmariner(?:s)?\b", normalized, re.I):
        return True

    return False


def is_open_ended_valid_text(value):
    norm = re.sub(r"\s+", " ", str(value or "")).strip().lower()
    norm = norm.replace("-", " ")
    return norm in {
        "till further notice",
        "until further notice",
        "valid till further notice",
        "valid until further notice",
    }


def normalize_valid_value(value):
    value = re.sub(r"\s+", " ", str(value or "")).strip()
    if is_open_ended_valid_text(value):
        return "Till further notice"
    return value or "N/A"


def normalize_spaces(text):
    return re.sub(r"\s+", " ", str(text or "")).strip()


def format_parsed_date(dt):
    if not dt:
        return "N/A"
    return dt.strftime("%d %B %Y")


def parse_date_flexible(text):
    text = normalize_spaces(text)
    if not text:
        return None

    cleaned = text.replace(",", " ")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()

    for fmt in (
        "%d %B %Y",
        "%d %b %Y",
        "%d %B %y",
        "%d %b %y",
        "%d/%m/%Y",
        "%d/%m/%y",
        "%d.%m.%Y",
        "%d.%m.%y",
        "%Y-%m-%d",
        "%d-%m-%Y",
        "%d-%m-%y",
    ):
        try:
            return datetime.strptime(cleaned, fmt)
        except Exception:
            pass

    patterns = [
        (r"\b(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})\b", ("%d %B %Y", "%d %b %Y")),
        (r"\b(\d{1,2})\s+([A-Za-z]+)\s+(\d{2})\b", ("%d %B %y", "%d %b %y")),
        (r"\b(\d{1,2}[./-]\d{1,2}[./-]\d{4})\b", ("%d/%m/%Y", "%d.%m.%Y", "%d-%m-%Y")),
        (r"\b(\d{1,2}[./-]\d{1,2}[./-]\d{2})\b", ("%d/%m/%y", "%d.%m.%y", "%d-%m-%y")),
    ]

    for pattern, formats in patterns:
        m = re.search(pattern, cleaned)
        if not m:
            continue
        candidate = m.group(1)
        for fmt in formats:
            try:
                return datetime.strptime(candidate, fmt)
            except Exception:
                pass

    return None


def clean_date_value(value):
    value = normalize_spaces(value)
    if not value:
        return "N/A"
    dt = parse_date_flexible(value)
    if dt:
        return format_parsed_date(dt)
    return value


def find_labeled_date(doc_text, label):
    lines = [line.strip() for line in str(doc_text or "").splitlines() if line.strip()]
    label_pattern = re.compile(rf"\b{label}(?:ity)?\b", re.I)

    for idx, line in enumerate(lines):
        if not label_pattern.search(line):
            continue

        m_inline = re.search(rf"\b{label}(?:ity)?\b\s*[:\-]?\s*(.+)$", line, re.I)
        candidate = m_inline.group(1).strip() if m_inline else ""
        if candidate:
            dt = parse_date_flexible(candidate)
            if dt:
                return format_parsed_date(dt)

            if label.lower() == "valid" and is_open_ended_valid_text(candidate):
                return normalize_valid_value(candidate)

        if idx + 1 < len(lines):
            next_line = lines[idx + 1].strip()
            dt = parse_date_flexible(next_line)
            if dt:
                return format_parsed_date(dt)

            if label.lower() == "valid" and is_open_ended_valid_text(next_line):
                return normalize_valid_value(next_line)

    return None


def html_escape(text):
    return (
        str(text or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def split_html_message(text, limit=4000):
    parts = []
    text = text or ""

    while text:
        if len(text) <= limit:
            parts.append(text)
            break

        cut = text.rfind("\n", 0, limit)
        if cut == -1:
            cut = limit

        parts.append(text[:cut])
        text = text[cut:].lstrip()

    return parts or [""]


def split_plain_message(text, limit=4000):
    parts = []
    text = text or ""

    while text:
        if len(text) <= limit:
            parts.append(text)
            break

        cut = text.rfind("\n", 0, limit)
        if cut == -1:
            cut = text.rfind(" ", 0, limit)
        if cut == -1:
            cut = limit

        parts.append(text[:cut])
        text = text[cut:].lstrip()

    return parts or [""]


def deg_to_compass(deg):
    if deg in (None, "", "N/A"):
        return "N/A"
    try:
        deg = float(deg)
    except Exception:
        return "N/A"

    dirs = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"]
    return dirs[int((deg + 22.5) / 45.0) % 8]


def ms_to_knots(value):
    if value in (None, "", "N/A"):
        return None
    try:
        return round(float(value) * 1.94384, 1)
    except Exception:
        return None


def format_direction_with_degrees(deg_value):
    if deg_value in (None, "", "N/A"):
        return "N/A"

    try:
        deg_float = float(deg_value)
        deg_int = int(round(deg_float))
        return f"{deg_to_compass(deg_float)} ({deg_int}°)"
    except Exception:
        return "N/A"


def format_float(value, decimals=1):
    try:
        return f"{float(value):.{decimals}f}"
    except Exception:
        return "N/A"


def normalize_key(text):
    return re.sub(r"[^A-Z0-9]+", "", str(text or "").upper())


def first_not_none(*values):
    for value in values:
        if value not in (None, "", []):
            return value
    return None


def safe_float(value):
    if value in (None, "", "N/A"):
        return None
    try:
        return float(value)
    except Exception:
        return None


def utc_to_israel_local(dt_utc):
    if not dt_utc:
        return None
    return dt_utc.replace(tzinfo=timezone.utc).astimezone(ISRAEL_TZ)


def format_full_datetime_with_isr(dt_utc):
    if not dt_utc:
        return "N/A"

    dt_isr = utc_to_israel_local(dt_utc)
    return (
        f"Updated: {dt_utc.strftime('%d %B %Y').upper()}\n"
        f"{dt_utc.strftime('%H:%M')} UTC / {dt_isr.strftime('%H:%M')} LT"
    )


# ---------------- COORDINATES ----------------
def dms_to_decimal(deg, minutes, seconds, direction):
    value = float(deg) + float(minutes) / 60 + float(seconds) / 3600
    if direction.upper() in ["S", "W"]:
        value = -value
    return value


def dm_to_decimal(deg, minutes, direction):
    value = float(deg) + float(minutes) / 60
    if direction.upper() in ["S", "W"]:
        value = -value
    return value


def decimal_signed(value, direction):
    value = float(value)
    if direction.upper() in ["S", "W"]:
        return -abs(value)
    return abs(value)


def replace_coordinates(text, pattern, parser):
    matches = list(pattern.finditer(text))
    replacements = []

    for m in matches:
        try:
            lat, lon = parser(m)
            url = f"https://maps.google.com/?q={lat},{lon}"
            original = m.group(0)
            html_link = f'<a href="{url}">{original}</a>'
            replacements.append((m.start(), m.end(), html_link))
        except Exception:
            pass

    for start, end, html_link in reversed(replacements):
        text = text[:start] + html_link + text[end:]

    return text


def add_mmsi_links(text):
    # MMSI 123456789 / MMSI: 123456789 / MMSI | 123456789 (таблица) / MMSI No. 123 456 789
    pattern = re.compile(
        r'(?P<prefix>\bMMSI\b(?:\s*(?:No\.?|number|nr\.?))?[\s:#=\-|.()]*)'
        r'(?P<mmsi>\d{3}[ ]?\d{3}[ ]?\d{3})(?!\d)',
        re.I
    )

    def repl(m):
        prefix = m.group("prefix")
        mmsi = re.sub(r"\D", "", m.group("mmsi"))
        url = f"https://www.marinetraffic.com/en/ais/details/ships/mmsi:{mmsi}"
        return f'{prefix}<a href="{url}">{mmsi}</a>'

    text = pattern.sub(repl, text)

    # IMO 9726217 / IMO: 9726217 / IMO No. 9726217 - тоже ссылка на MarineTraffic
    imo_pattern = re.compile(
        r'(?P<prefix>\bIMO\b(?:\s*(?:No\.?|number|nr\.?))?[\s:#=\-|.()]*)'
        r'(?P<imo>\d{7})(?!\d)',
        re.I
    )

    def imo_repl(m):
        imo = m.group("imo")
        url = f"https://www.marinetraffic.com/en/ais/details/ships/imo:{imo}"
        return f'{m.group("prefix")}<a href="{url}">{imo}</a>'

    return imo_pattern.sub(imo_repl, text)


def add_coordinate_links(text):
    """Делает координаты ссылками на карту, без вложенных и неверных ссылок."""
    text = text or ""
    parts = []
    pos = 0
    for start, end, lat, lon in coord_spans(text):
        parts.append(html_escape(text[pos:start]))
        url = f"https://maps.google.com/?q={lat:.6f},{lon:.6f}"
        parts.append(f'<a href="{url}">{html_escape(text[start:end].strip())}</a>')
        if text[start:end] != text[start:end].rstrip():
            parts.append(html_escape(text[start:end][len(text[start:end].rstrip()):]))
        pos = end
    parts.append(html_escape(text[pos:]))
    return add_mmsi_links("".join(parts))


def extract_coordinates_for_filter(text):
    uniq = []
    seen = set()
    for lat, lon in coords_in_order(text or ""):
        key = (round(lat, 6), round(lon, 6))
        if key in seen:
            continue
        seen.add(key)
        uniq.append((lat, lon))
    return uniq


def in_navarea_box(lat, lon):
    return (
        NAVAREA_BOX_LAT_MIN <= lat <= NAVAREA_BOX_LAT_MAX
        and NAVAREA_BOX_LON_MIN <= lon <= NAVAREA_BOX_LON_MAX
    )


# ---------------- VALID STATUS ----------------
def get_status_icon(valid):
    if not valid or valid == "N/A" or is_open_ended_valid_text(valid):
        return "✅"

    dt = parse_date_flexible(valid)
    if dt:
        return "❌" if dt.date() < date.today() else "✅"

    return "✅"


def is_valid_date_active(valid):
    if is_open_ended_valid_text(valid):
        return True

    if not valid or valid == "N/A":
        return False

    dt = parse_date_flexible(valid)
    if dt:
        return dt.date() >= date.today()

    return False


# ---------------- DOCX ----------------
def read_docx(file_bytes):
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(delete=False, suffix=".docx") as tmp:
            tmp.write(file_bytes)
            tmp_path = tmp.name

        doc = Document(tmp_path)
        lines = []

        for p in doc.paragraphs:
            t = p.text.strip()
            if t:
                lines.append(t)

        for table in doc.tables:
            for row in table.rows:
                row_cells = []
                for cell in row.cells:
                    cell_text = " ".join(
                        p.text.strip() for p in cell.paragraphs if p.text.strip()
                    ).strip()
                    if cell_text:
                        row_cells.append(cell_text)
                if row_cells:
                    lines.append(" | ".join(row_cells))

        return "\n".join(lines)

    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except Exception:
                pass


def extract_notice(doc_text):
    notice = "N/A"
    start = "N/A"
    valid = "N/A"

    m = re.search(r'No\.\s*(\d+\s*/\s*\d+)', doc_text, re.I)
    if m:
        notice = m.group(1).strip()

    start_found = find_labeled_date(doc_text, "Start")
    if start_found:
        start = start_found

    valid_found = find_labeled_date(doc_text, "Valid")
    if valid_found:
        valid = valid_found

    if valid == "N/A":
        m_valid_open = re.search(
            r'Valid(?:ity)?[:\s-]*((?:till|until)\s+further\s+notice)',
            doc_text,
            re.I
        )
        if m_valid_open:
            valid = normalize_valid_value(m_valid_open.group(1))

    valid = normalize_valid_value(valid)
    start = clean_date_value(start)

    body = []
    skip_next_no = False
    skip_next_start_date = False
    skip_next_valid_date = False

    for line in doc_text.splitlines():
        l = line.strip()
        if not l:
            continue

        compact = re.sub(r'\s+', '', l).lower()

        if "notice" in compact and "mariner" in compact:
            skip_next_no = True
            continue

        if skip_next_no and re.match(r'^no\.\s*\d+\s*/\s*\d+', l, re.I):
            skip_next_no = False
            continue

        if skip_next_start_date and parse_date_flexible(l):
            skip_next_start_date = False
            continue
        skip_next_start_date = False

        if skip_next_valid_date and (parse_date_flexible(l) or is_open_ended_valid_text(l)):
            skip_next_valid_date = False
            continue
        skip_next_valid_date = False

        if re.match(r'^start(?:ing)?\b', l, re.I):
            after = re.split(
                r'^start(?:ing)?\s*[:\-]?\s*',
                l,
                maxsplit=1,
                flags=re.I
            )
            tail = after[1].strip() if len(after) > 1 else ""
            if not tail or not parse_date_flexible(tail):
                skip_next_start_date = True
            continue

        if re.match(r'^valid(?:ity)?\b', l, re.I):
            after = re.split(
                r'^valid(?:ity)?\s*[:\-]?\s*',
                l,
                maxsplit=1,
                flags=re.I
            )
            tail = after[1].strip() if len(after) > 1 else ""
            if not tail or (
                not parse_date_flexible(tail)
                and not is_open_ended_valid_text(tail)
            ):
                skip_next_valid_date = True
            continue

        body.append(l)

    return {
        "notice": notice,
        "start": start,
        "valid": valid,
        "body": "\n".join(body).strip() or "N/A"
    }


def build_message(payload):
    icon = get_status_icon(payload["valid"])
    body = add_coordinate_links(payload["body"])

    return (
        f"{icon} <b>Notice to mariner No:</b> {html_escape(payload['notice'])}\n"
        f"<b>Start:</b> {html_escape(payload['start'])}\n"
        f"<b>Valid:</b> {html_escape(payload['valid'])}\n\n"
        f"{body}"
    )


# ---------------- METAREA JSON ----------------
def fetch_metarea_json():
    r = requests.get(METAREA_URL, timeout=20)
    r.raise_for_status()
    return r.json()


def get_east_forecast_bulletin(data):
    bulletins = data.get("bulletin", [])
    for b in bulletins:
        if b.get("label") == "EAST / HIGH SEAS FORECAST":
            return b
    return None


def ordered_content_lines(content_dict):
    pairs = []
    for k, v in content_dict.items():
        try:
            pairs.append((int(k), str(v).strip()))
        except Exception:
            continue

    pairs.sort(key=lambda x: x[0])
    return [v for _, v in pairs if v]


def extract_zone_blocks_from_lines(lines):
    zones = ["TAURUS", "DELTA", "CRUSADE", "KASTELLORIZO SEA"]

    start_idx = {}
    for i, line in enumerate(lines):
        line_up = line.strip().upper()
        if line_up in zones and line_up not in start_idx:
            start_idx[line_up] = i

    if not all(z in start_idx for z in zones):
        return None

    taurus_lines = lines[start_idx["TAURUS"] + 1:start_idx["DELTA"]]
    delta_lines = lines[start_idx["DELTA"] + 1:start_idx["CRUSADE"]]
    crusade_lines = lines[start_idx["CRUSADE"] + 1:start_idx["KASTELLORIZO SEA"]]

    return {
        "TAURUS": taurus_lines,
        "DELTA": delta_lines,
        "CRUSADE": crusade_lines,
    }


def format_zone_lines(zone_name, lines):
    text = " ".join([x.strip() for x in lines if x.strip()])
    text = re.sub(r"\.\s*", ".\n", text)
    text = re.sub(r"\n{2,}", "\n", text).strip()
    return f"📍 {zone_name}\n{text}"


def normalize_metarea_issued_line(issued_line):
    issued_line = (issued_line or "").strip()
    if not issued_line:
        return "Issued: ATHENS\nN/A"

    upper = issued_line.upper()

    if upper.startswith("ISSUED:"):
        upper = upper[len("ISSUED:"):].strip()

    parts = [x.strip() for x in upper.split(",", 1)]
    if len(parts) == 2 and parts[0] and parts[1]:
        city, dt_part = parts[0], parts[1]
        return f"Issued: {city}\n{dt_part}"

    return f"Issued: ATHENS\n{upper}"


def get_metarea():
    try:
        data = fetch_metarea_json()
        bulletin = get_east_forecast_bulletin(data)

        if not bulletin:
            return "METAREA EAST forecast not found."

        lines = ordered_content_lines(bulletin.get("content", {}))
        if not lines:
            return "METAREA EAST forecast content is empty."

        issued = "N/A"
        for line in lines:
            if re.search(r"\bUTC\b", line, re.I):
                issued = line.strip()
                break

        zone_blocks = extract_zone_blocks_from_lines(lines)
        if not zone_blocks:
            return (
                f"{normalize_metarea_issued_line(issued)}\n\n"
                f"METAREA zone markers not found."
            )

        msg = (
            f"{normalize_metarea_issued_line(issued)}\n\n"
            f"{format_zone_lines('TAURUS', zone_blocks['TAURUS'])}\n\n"
            f"{format_zone_lines('DELTA', zone_blocks['DELTA'])}\n\n"
            f"{format_zone_lines('CRUSADE', zone_blocks['CRUSADE'])}"
        )

        return msg[:4000]

    except Exception as e:
        print("METAREA JSON error:", e)
        return f"METAREA JSON error: {e}"


# ---------------- CAMERI BUOYS ----------------
def fetch_cameri_buoy_latest(location_id):
    now_ms = int(time.time() * 1000)
    from_ms = now_ms - (3 * 24 * 60 * 60 * 1000)

    payload = {
        "queries": [{
            "refId": "A",
            "datasource": {
                "type": "grafana-postgresql-datasource",
                "uid": CAMERI_DATASOURCE_UID
            },
            "rawSql": (
                "SELECT\n"
                "  middle_time AS \"time\",\n"
                "  avg_hs AS \"Wave Height (m)\",\n"
                "  avg_tp AS \"Peak Period (s)\",\n"
                "  avg_temp AS \"Temperature (°C)\"\n"
                "FROM\n"
                "  backend_buoysmsr_2h_avg\n"
                f"WHERE\n  location_id = '{int(location_id)}'\n"
                "  AND $__timeFilter(middle_time)\n"
                "ORDER BY\n"
                "  middle_time DESC\n"
                "LIMIT 1;\n"
            ),
            "format": "table",
            "datasourceId": 10,
            "intervalMs": 120000,
            "maxDataPoints": 510,
        }],
        "from": str(from_ms),
        "to": str(now_ms),
    }

    headers = {
        "User-Agent": "Mozilla/5.0",
        "Accept": "application/json, text/plain, */*",
        "Content-Type": "application/json",
        "Origin": "https://adva.cameri-eng.com",
        "Referer": "https://adva.cameri-eng.com/",
    }

    r = requests.post(
        CAMERI_QUERY_URL,
        headers=headers,
        json=payload,
        timeout=25
    )
    r.raise_for_status()
    data = r.json()

    frames = (
        ((data or {}).get("results") or {}).get("A") or {}
    ).get("frames") or []

    if not frames:
        return None

    frame = frames[0]
    fields = [
        f.get("name")
        for f in frame.get("schema", {}).get("fields", [])
    ]
    values = frame.get("data", {}).get("values", [])

    if not fields or not values:
        return None

    columns = {}
    for idx, field_name in enumerate(fields):
        column_values = values[idx] if idx < len(values) else []
        columns[field_name] = column_values

    if not columns.get("time"):
        return None

    time_value = columns["time"][0] if columns["time"] else None
    hs_value = columns.get("Wave Height (m)", [None])[0]
    tp_value = columns.get("Peak Period (s)", [None])[0]
    temp_value = columns.get("Temperature (°C)", [None])[0]

    dt_utc = None
    if isinstance(time_value, (int, float)):
        dt_utc = datetime.fromtimestamp(
            time_value / 1000.0,
            tz=timezone.utc
        ).replace(tzinfo=None)
    elif isinstance(time_value, str):
        try:
            dt_utc = datetime.fromisoformat(
                time_value.replace("Z", "+00:00")
            )
            if dt_utc.tzinfo is not None:
                dt_utc = dt_utc.astimezone(
                    timezone.utc
                ).replace(tzinfo=None)
        except Exception:
            dt_utc = None

    return {
        "time": dt_utc,
        "hs": hs_value,
        "tp": tp_value,
        "temp": temp_value,
    }


def build_cameri_buoy_message(button_text):
    config = CAMERI_BUOY_LOCATIONS.get(button_text)
    if not config:
        return "Buoy config not found."

    latest = fetch_cameri_buoy_latest(config["location_id"])
    if not latest:
        return f"📍 {config['name']}\nNo data."

    updated = (
        format_full_datetime_with_isr(latest["time"])
        if latest.get("time")
        else "N/A"
    )

    return (
        f"📍 {config['name']}\n"
        f"{updated}\n\n"
        f"Wave height: {format_float(latest.get('hs'), 2)} m\n"
        f"Peak period: {format_float(latest.get('tp'), 1)} s\n"
        f"Water temperature: {format_float(latest.get('temp'), 1)} °C"
    )


# ---------------- IMS WEATHER ----------------
def ims_headers():
    if not IMS_API_TOKEN:
        raise Exception("IMS_API_TOKEN is empty")
    return {
        "Authorization": f"ApiToken {IMS_API_TOKEN}",
        "User-Agent": "Mozilla/5.0",
        "Accept": "application/json",
    }


def ims_request_json(path):
    url = f"{IMS_API_BASE}{path}"
    r = requests.get(
        url,
        headers=ims_headers(),
        timeout=30
    )
    r.raise_for_status()
    return r.json()


def ims_extract_station_id(station):
    return first_not_none(
        station.get("stationId"),
        station.get("station_id"),
        station.get("id"),
        station.get("StationId"),
        station.get("StationID"),
    )


def ims_extract_station_name(station):
    return str(first_not_none(
        station.get("name"),
        station.get("stationName"),
        station.get("station_name"),
        station.get("title"),
        station.get("label"),
    ) or "").strip()


def parse_datetime_any(value):
    if not value:
        return None

    if isinstance(value, (int, float)):
        try:
            if value > 10**12:
                return datetime.utcfromtimestamp(value / 1000.0)
            return datetime.utcfromtimestamp(value)
        except Exception:
            return None

    text = str(value).strip()
    if not text:
        return None

    text = text.replace("Z", "+00:00")

    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is not None:
            return dt.replace(tzinfo=None)
        return dt
    except Exception:
        pass

    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%d/%m/%Y %H:%M:%S",
        "%d/%m/%Y %H:%M",
        "%Y/%m/%d %H:%M:%S",
        "%Y/%m/%d %H:%M",
    ):
        try:
            return datetime.strptime(text, fmt)
        except Exception:
            continue

    return None


def normalize_station_lookup_name(name):
    return re.sub(
        r"\s+",
        " ",
        str(name or "").upper()
    ).strip()


def fetch_ims_stations():
    now = time.time()
    if (
        IMS_STATIONS_CACHE["stations"]
        and now - IMS_STATIONS_CACHE["fetched_at"]
        < IMS_STATION_CACHE_TTL
    ):
        return IMS_STATIONS_CACHE["stations"]

    stations = ims_request_json("/stations")
    if not isinstance(stations, list):
        raise Exception("IMS stations response is not a list")

    IMS_STATIONS_CACHE["stations"] = stations
    IMS_STATIONS_CACHE["fetched_at"] = now
    return stations


def find_ims_station_by_name(target_name):
    wanted = normalize_station_lookup_name(target_name)
    stations = fetch_ims_stations()

    exact = []
    partial = []

    for station in stations:
        st_name = ims_extract_station_name(station)
        st_norm = normalize_station_lookup_name(st_name)
        if not st_norm:
            continue

        if st_norm == wanted:
            exact.append(station)
        elif wanted in st_norm or st_norm in wanted:
            partial.append(station)

    if exact:
        return exact[0]
    if partial:
        return partial[0]

    raise Exception(
        f"IMS station not found: {target_name}"
    )


def fetch_ims_station_info(station_name):
    cache_key = normalize_station_lookup_name(station_name)
    now = time.time()

    station = find_ims_station_by_name(station_name)
    station_id = ims_extract_station_id(station)

    if station_id is None:
        raise Exception(
            f"IMS station id not found for: {station_name}"
        )

    cached = IMS_STATION_INFO_CACHE.get(cache_key)

    if (
        cached
        and now - cached["fetched_at"]
        < IMS_STATION_CACHE_TTL
    ):
        station_meta = cached["station_meta"]
    else:
        station_meta = ims_request_json(
            f"/stations/{station_id}"
        )
        IMS_STATION_INFO_CACHE[cache_key] = {
            "fetched_at": now,
            "station_meta": station_meta,
        }

    latest_data = ims_request_json(
        f"/stations/{station_id}/data/latest"
    )

    return {
        "station": station,
        "station_id": station_id,
        "station_meta": station_meta,
        "latest_data": latest_data,
    }


def recursive_find_latest_datetime(node):
    found = []

    def walk(obj):
        if isinstance(obj, dict):
            for key, value in obj.items():
                low = str(key).lower()
                if "time" in low or "date" in low:
                    dt = parse_datetime_any(value)
                    if dt:
                        found.append(dt)
                if isinstance(value, (dict, list)):
                    walk(value)
        elif isinstance(obj, list):
            for item in obj:
                walk(item)

    walk(node)
    return max(found) if found else None


def extract_latest_data_measurement_time(latest_data):
    if not isinstance(latest_data, dict):
        return None

    for key in (
        "datetime",
        "dateTime",
        "time",
        "Time",
        "measurementTime",
        "MeasurementTime"
    ):
        dt = parse_datetime_any(latest_data.get(key))
        if dt:
            return dt

    for key in (
        "data",
        "Data",
        "channels",
        "Channels",
        "monitors",
        "Monitors"
    ):
        node = latest_data.get(key)
        if isinstance(node, dict):
            for subkey in (
                "datetime",
                "dateTime",
                "time",
                "Time",
                "measurementTime",
                "MeasurementTime"
            ):
                dt = parse_datetime_any(node.get(subkey))
                if dt:
                    return dt

    return None


def collect_monitor_name_map(station_meta):
    result = {}

    def add_names(channel_id, *names):
        if channel_id in (None, "", "N/A"):
            return

        cid = str(channel_id).strip()
        if not cid:
            return

        bucket = result.setdefault(cid, set())

        for name in names:
            name = str(name or "").strip()
            if name:
                bucket.add(name)

    monitors = []

    if isinstance(station_meta, dict):
        monitors = first_not_none(
            station_meta.get("monitors"),
            station_meta.get("Monitors"),
            station_meta.get("channels"),
            station_meta.get("Channels"),
        ) or []

    if not isinstance(monitors, list):
        monitors = []

    for mon in monitors:
        if not isinstance(mon, dict):
            continue

        channel_id = first_not_none(
            mon.get("channelId"),
            mon.get("channel_id"),
            mon.get("id"),
            mon.get("monitorId"),
        )

        add_names(
            channel_id,
            mon.get("name"),
            mon.get("alias"),
            mon.get("description"),
            mon.get("shortName"),
            mon.get("title"),
            mon.get("symbol"),
        )

    return result


def collect_latest_channel_items(node):
    items = []

    def walk(obj):
        if isinstance(obj, list):
            for item in obj:
                walk(item)
            return

        if not isinstance(obj, dict):
            return

        has_channel_hint = any(
            key in obj
            for key in (
                "channelId",
                "channel_id",
                "monitorId",
                "id",
                "name",
                "alias",
                "description",
                "symbol",
                "title"
            )
        )

        has_value_hint = any(
            key in obj
            for key in (
                "value",
                "Value",
                "lastValue",
                "currentValue",
                "avg",
                "data"
            )
        )

        if has_channel_hint and has_value_hint:
            items.append(obj)

        for value in obj.values():
            if isinstance(value, (dict, list)):
                walk(value)

    walk(node)
    return items


def extract_value_from_item(item):
    value = first_not_none(
        item.get("value"),
        item.get("Value"),
        item.get("lastValue"),
        item.get("currentValue"),
        item.get("avg"),
    )

    if isinstance(value, dict):
        value = first_not_none(
            value.get("value"),
            value.get("Value"),
            value.get("avg"),
            value.get("data"),
        )

    if isinstance(value, list):
        for v in reversed(value):
            if v not in (None, ""):
                return v
        return None

    return value


def extract_item_datetime(item):
    return first_not_none(
        parse_datetime_any(item.get("datetime")),
        parse_datetime_any(item.get("dateTime")),
        parse_datetime_any(item.get("time")),
        parse_datetime_any(item.get("Time")),
        parse_datetime_any(item.get("lastUpdate")),
        parse_datetime_any(item.get("updatedAt")),
        parse_datetime_any(item.get("createdAt")),
    )


def build_channel_value_map(station_meta, latest_data):
    name_map = collect_monitor_name_map(station_meta)
    items = collect_latest_channel_items(latest_data)
    channel_map = {}

    for item in items:
        channel_id = str(first_not_none(
            item.get("channelId"),
            item.get("channel_id"),
            item.get("monitorId"),
            item.get("id"),
        ) or "").strip()

        names = set()

        if channel_id and channel_id in name_map:
            names.update(name_map[channel_id])

        for key in (
            "name",
            "alias",
            "description",
            "symbol",
            "title",
            "shortName"
        ):
            val = item.get(key)
            if val:
                names.add(str(val).strip())

        value = extract_value_from_item(item)
        item_dt = extract_item_datetime(item)

        entry = {
            "channel_id": channel_id,
            "names": list(names),
            "value": value,
            "datetime": item_dt,
        }

        keys = set()

        for name in names:
            keys.add(normalize_key(name))

        if channel_id:
            keys.add(normalize_key(channel_id))

        for key in keys:
            if not key:
                continue

            prev = channel_map.get(key)

            if prev is None:
                channel_map[key] = entry
                continue

            prev_dt = prev.get("datetime")
            new_dt = entry.get("datetime")

            if (
                prev.get("value") in (None, "")
                and entry.get("value") not in (None, "")
            ):
                channel_map[key] = entry

            elif prev_dt is None and new_dt is not None:
                channel_map[key] = entry

            elif (
                prev_dt is not None
                and new_dt is not None
                and new_dt >= prev_dt
            ):
                channel_map[key] = entry

    return channel_map


def find_channel_entry(channel_map, canonical_name):
    aliases = IMS_CHANNEL_ALIASES.get(canonical_name, [])

    for alias in aliases:
        entry = channel_map.get(
            normalize_key(alias)
        )
        if entry is not None:
            return entry

    return None


def ims_api_time_to_utc(dt_naive):
    if not dt_naive:
        return None

    ims_dt = dt_naive.replace(
        tzinfo=timezone(timedelta(hours=2))
    )

    return ims_dt.astimezone(
        timezone.utc
    ).replace(tzinfo=None)


def ims_api_time_to_local(dt_naive):
    if not dt_naive:
        return None

    ims_dt = dt_naive.replace(
        tzinfo=timezone(timedelta(hours=2))
    )

    return ims_dt.astimezone(
        ISRAEL_TZ
    ).replace(tzinfo=None)


def format_ims_datetime_with_local_and_utc(dt_naive):
    if not dt_naive:
        return "N/A"

    dt_local = ims_api_time_to_local(dt_naive)
    dt_utc = ims_api_time_to_utc(dt_naive)

    return (
        f"Updated: {dt_local.strftime('%d %B %Y').upper()}\n"
        f"{dt_utc.strftime('%H:%M')} UTC / "
        f"{dt_local.strftime('%H:%M')} LT"
    )


def build_ims_weather_message(station_name):
    obs = get_ims_station_weather(station_name)

    dt = obs.get("time_obs")

    updated = (
        format_ims_datetime_with_local_and_utc(dt)
        if dt
        else "N/A"
    )

    pressure_value = obs.get("BP")

    pressure_station_name = IMS_PRESSURE_STATIONS.get(
        normalize_station_lookup_name(station_name)
    )

    if pressure_station_name:
        try:
            pressure_obs = get_ims_station_weather(
                pressure_station_name
            )

            if (
                pressure_obs
                and pressure_obs.get("BP") not in (None, "")
            ):
                pressure_value = pressure_obs.get("BP")

        except Exception as e:
            print("IMS pressure fallback error:", e)

    wind_kn = ms_to_knots(obs.get("WS"))
    gust_kn = ms_to_knots(obs.get("WSmax"))

    wind_str = (
        f"{wind_kn:.1f} kn, "
        f"{format_direction_with_degrees(obs.get('WD'))}"
        if wind_kn is not None
        else "N/A"
    )

    gust_str = (
        f"{gust_kn:.1f} kn, "
        f"{format_direction_with_degrees(obs.get('WDmax'))}"
        if gust_kn is not None
        else "N/A"
    )

    pressure_text = "N/A"

    if pressure_value not in (None, ""):
        pressure_num = safe_float(pressure_value)

        if pressure_num is None:
            pressure_text = str(pressure_value)
        else:
            pressure_text = f"{pressure_num:.1f} hPa"

    rain_text = "N/A"

    if obs.get("Rain") not in (None, ""):
        rain_num = safe_float(obs.get("Rain"))

        rain_text = (
            f"{rain_num:.1f} mm"
            if rain_num is not None
            else str(obs.get("Rain"))
        )

    temp_text = "N/A"

    if obs.get("TD") not in (None, ""):
        temp_num = safe_float(obs.get("TD"))

        temp_text = (
            f"{temp_num:.1f} °C"
            if temp_num is not None
            else f"{obs.get('TD')} °C"
        )

    humidity_text = "N/A"

    if obs.get("RH") not in (None, ""):
        rh_num = safe_float(obs.get("RH"))

        humidity_text = (
            f"{rh_num:.0f} %"
            if rh_num is not None
            else f"{obs.get('RH')} %"
        )

    return (
        f"📍 {station_name.replace('🌤 ', '').replace('🏝 ', '')}\n"
        f"{updated}\n\n"
        f"Air temperature: {temp_text}\n"
        f"Humidity: {humidity_text}\n"
        f"Pressure: {pressure_text}\n"
        f"Rain: {rain_text}\n"
        f"Wind: {wind_str}\n"
        f"Max gust: {gust_str}"
    )


def get_ims_station_weather(station_name):
    info = fetch_ims_station_info(station_name)

    station_meta = info["station_meta"]
    latest_data = info["latest_data"]

    channel_map = build_channel_value_map(
        station_meta,
        latest_data
    )

    obs = {
        "TD": None,
        "RH": None,
        "BP": None,
        "Rain": None,
        "WS": None,
        "WD": None,
        "WSmax": None,
        "WDmax": None,
        "time_obs": None,
    }

    all_times = []

    for key in (
        "TD",
        "RH",
        "BP",
        "Rain",
        "WS",
        "WD",
        "WSmax",
        "WDmax"
    ):
        entry = find_channel_entry(
            channel_map,
            key
        )

        if entry:
            obs[key] = entry.get("value")

            if entry.get("datetime") is not None:
                all_times.append(
                    entry.get("datetime")
                )

    top_level_time = extract_latest_data_measurement_time(
        latest_data
    )

    if top_level_time is not None:
        obs["time_obs"] = top_level_time

    elif all_times:
        obs["time_obs"] = max(all_times)

    else:
        obs["time_obs"] = recursive_find_latest_datetime(
            latest_data
        )

    obs["station_name"] = station_name
    obs["station_id"] = info["station_id"]

    return obs


# ---------------- GMAIL ----------------
def connect_gmail():
    mail = imaplib.IMAP4_SSL("imap.gmail.com")
    mail.login(EMAIL_USER, EMAIL_PASS)
    mail.select("inbox")
    return mail


def message_matches(msg):
    from_header = decode_mime_words(
        msg.get("From", "")
    )

    subject = decode_mime_words(
        msg.get("Subject", "")
    )

    msg_id = normalize_message_id(msg)

    if not msg_id:
        return None

    if SENDER_KEYWORD.lower() not in from_header.lower():
        return None

    if not subject_matches_notice(subject):
        return None

    return {
        "msg": msg,
        "id": msg_id,
        "from": from_header,
        "subject": subject
    }


# ---------------- MAIL HELPERS ----------------
def extract_email_text(msg):
    parts = []

    for part in msg.walk():
        content_type = (
            part.get_content_type() or ""
        ).lower()

        if content_type not in (
            "text/plain",
            "text/html"
        ):
            continue

        try:
            payload = part.get_payload(
                decode=True
            )

            if not payload:
                continue

            charset = (
                part.get_content_charset()
                or "utf-8"
            )

            text = payload.decode(
                charset,
                errors="ignore"
            )

            if content_type == "text/html":
                text = re.sub(
                    r"(?is)<script.*?>.*?</script>",
                    " ",
                    text
                )
                text = re.sub(
                    r"(?is)<style.*?>.*?</style>",
                    " ",
                    text
                )
                text = re.sub(
                    r"(?i)<br\s*/?>",
                    "\n",
                    text
                )
                text = re.sub(
                    r"(?i)</p>",
                    "\n",
                    text
                )
                text = re.sub(
                    r"(?s)<[^>]+>",
                    " ",
                    text
                )
                text = html.unescape(text)

            text = text.replace(
                "\xa0",
                " "
            )

            if text.strip():
                parts.append(text.strip())

        except Exception:
            continue

    return "\n".join(parts)


def fetch_email_by_uid(mail, uid):
    result, msg_data = mail.uid(
        "fetch",
        str(uid),
        "(RFC822)"
    )

    if result != "OK" or not msg_data:
        return None

    for item in msg_data:
        if not isinstance(item, tuple):
            continue

        raw_bytes = item[1]

        if not raw_bytes:
            continue

        try:
            return email.message_from_bytes(
                raw_bytes
            )
        except Exception:
            continue

    return None


# ---------------- RASPAN (AI) ----------------
# Каждое письмо от mot.gov.il разбирается ИИ один раз.
# Результат и все вложения хранятся в архиве (DATA_DIR),
# кнопка Raspan читает только архив, в почту ходит фоновая проверка.

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "").strip()
ANTHROPIC_MODEL = os.getenv("ANTHROPIC_MODEL", "claude-sonnet-5-5").strip()
ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"

RASPAN_CHECK_MINUTES = int(os.getenv("RASPAN_CHECK_MINUTES", "15") or 15)
RASPAN_FILES_DIR = os.path.join(DATA_DIR, "raspan_files")
RASPAN_MAX_AI_ATTEMPTS = 3
RASPAN_MAX_PDF_PAGES = 4
RASPAN_MAX_IMAGES_FOR_AI = 10
RASPAN_MAX_ATTACHMENT_BYTES = 15 * 1024 * 1024

ADMIN_IDS = {
    x.strip()
    for x in os.getenv("ADMIN_IDS", "").split(",")
    if x.strip()
}

RASPAN_LOCK = threading.RLock()
RASPAN_SYNC_LOCK = threading.Lock()
RASPAN_STATE = {"running": False, "done": 0, "total": 0}

try:
    import pypdfium2 as pdfium
except Exception:
    pdfium = None

try:
    from PIL import Image
except Exception:
    Image = None


def raspan_db():
    db = cache.get("raspan_ai")

    if not isinstance(db, dict):
        db = {}
        cache["raspan_ai"] = db

    db.setdefault("initialized", False)
    db.setdefault("last_uid", 0)
    db.setdefault("emails", {})
    db.setdefault("notices", {})
    db.setdefault("pending_cancels", {})
    db.setdefault("retry_uids", [])
    db.setdefault("subscribers", [])
    db.setdefault("last_sync", None)
    db.setdefault("last_error", None)

    return db


def raspan_save():
    with RASPAN_LOCK:
        save_cache(cache)


def israel_today():
    return datetime.now(ISRAEL_TZ).date()


def parse_iso_date(value):
    if not value:
        return None
    try:
        return datetime.strptime(str(value)[:10], "%Y-%m-%d").date()
    except Exception:
        return None


def fmt_date(value):
    d = parse_iso_date(value)
    return d.strftime("%d.%m.%Y") if d else None


def notice_key(number, year=None):
    """45 / 26 / 045 / 2026 -> '045/2026'"""
    try:
        n = int(str(number).strip())
    except Exception:
        return None

    if year in (None, "", 0):
        y = israel_today().year
    else:
        try:
            y = int(str(year).strip())
        except Exception:
            return None

    if y < 100:
        y += 2000
    elif y < 1000:
        # "026" -> 2026
        y = 2000 + (y % 100)

    if n <= 0 or y < 2000 or y > 2100:
        return None

    return f"{n:03d}/{y}"


def parse_user_notice_key(text):
    m = re.search(r"(\d{1,3})\s*(?:[/\-\s]\s*(\d{2,4}))?", text or "")
    if not m:
        return None
    return notice_key(m.group(1), m.group(2))


def safe_name(value, limit=80):
    value = re.sub(r"[^\w.\-]+", "_", str(value or ""), flags=re.U)
    value = value.strip("._") or "file"
    return value[:limit]


# ---------- attachments ----------
def email_attachments(msg):
    files = []

    for part in msg.walk():
        if part.is_multipart():
            continue

        filename = part.get_filename()
        filename = decode_mime_words(filename) if filename else ""
        content_type = (part.get_content_type() or "").lower()
        disposition = str(part.get("Content-Disposition", "")).lower()

        if content_type in ("text/plain", "text/html") and not filename:
            continue

        if not filename and "attachment" not in disposition:
            # картинки-логотипы внутри html-письма без имени файла
            continue

        data = part.get_payload(decode=True)
        if not data:
            continue

        if len(data) > RASPAN_MAX_ATTACHMENT_BYTES:
            continue

        lower = filename.lower()

        if lower.endswith(".docx") or "wordprocessingml" in content_type:
            kind = "docx"
        elif lower.endswith(".pdf") or content_type == "application/pdf":
            kind = "pdf"
        elif content_type.startswith("image/") or lower.endswith((".jpg", ".jpeg", ".png", ".gif", ".webp")):
            kind = "image"
        else:
            kind = "other"

        files.append({
            "name": filename or f"attachment_{len(files) + 1}",
            "kind": kind,
            "mime": content_type,
            "data": data,
        })

    return files


def read_docx_full(file_bytes):
    """Текст docx в том порядке, как в документе: абзацы и таблицы вперемешку."""
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = Document(BytesIO(file_bytes))
    lines = []

    def add_table(table):
        for row in table.rows:
            cells = []
            for cell in row.cells:
                t = " ".join(
                    p.text.strip() for p in cell.paragraphs if p.text.strip()
                ).strip()
                if t and (not cells or cells[-1] != t):
                    cells.append(t)
            if cells:
                lines.append(" | ".join(cells))

    for section in doc.sections:
        for p in section.header.paragraphs:
            t = p.text.strip()
            if t:
                lines.append(t)
        for table in section.header.tables:
            add_table(table)

    for child in doc.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            t = Paragraph(child, doc).text.strip()
            if t:
                lines.append(t)
        elif tag == "tbl":
            add_table(Table(child, doc))

    return "\n".join(lines)


def docx_images(file_bytes, min_bytes=40000):
    """Крупные картинки внутри docx (схемы, карты). Мелкие логотипы пропускаем."""
    out = []
    try:
        import zipfile
        with zipfile.ZipFile(BytesIO(file_bytes)) as z:
            for name in z.namelist():
                if not name.startswith("word/media/"):
                    continue
                if not name.lower().endswith((".png", ".jpg", ".jpeg")):
                    continue
                data = z.read(name)
                if len(data) < min_bytes:
                    continue
                if Image is not None:
                    try:
                        w, h = Image.open(BytesIO(data)).size
                        if max(w, h) > 3 * min(w, h):
                            continue  # полосы бланка и логотипы
                    except Exception:
                        continue
                out.append((os.path.basename(name), data))
    except Exception:
        pass
    return out


def pdf_text_and_pages(file_bytes, scale):
    """Текст PDF и картинки первых страниц (PIL.Image)."""
    text_parts = []
    pages = []

    if pdfium is None:
        return "", pages

    pdf = pdfium.PdfDocument(file_bytes)
    try:
        count = min(len(pdf), RASPAN_MAX_PDF_PAGES)
        for i in range(count):
            page = pdf[i]
            try:
                tp = page.get_textpage()
                t = tp.get_text_range() or ""
                if t.strip():
                    text_parts.append(t.strip())
            except Exception:
                pass
            try:
                pages.append(page.render(scale=scale).to_pil().convert("RGB"))
            except Exception:
                pages.append(None)
    finally:
        pdf.close()

    return "\n".join(text_parts), pages


def image_for_ai(img, max_side=1400):
    img = img.convert("RGB")
    w, h = img.size
    k = min(1.0, max_side / float(max(w, h)))
    if k < 1.0:
        img = img.resize((int(w * k), int(h * k)))
    bio = BytesIO()
    img.save(bio, format="JPEG", quality=80)
    return base64.b64encode(bio.getvalue()).decode("ascii")


# ---------- AI ----------
RASPAN_AI_TOOL = {
    "name": "record_email",
    "description": "Record what this e-mail from the Israeli Shipping and Ports Administration contains.",
    "input_schema": {
        "type": "object",
        "properties": {
            "kind": {
                "type": "string",
                "enum": ["notice", "cancellation_only", "not_a_notice"],
                "description": "notice = contains one or more Notices to Mariners (NTM). cancellation_only = only cancels earlier NTMs. not_a_notice = rosters, shipping notices, circulars, anything that is not an NTM.",
            },
            "notices": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "number": {"type": "integer"},
                        "year": {"type": "integer"},
                        "title": {"type": "string", "description": "Short English subject, max 8 words"},
                        "start_date": {"type": ["string", "null"], "description": "YYYY-MM-DD or null"},
                        "end_date": {"type": ["string", "null"], "description": "YYYY-MM-DD or null"},
                        "open_ended": {"type": "boolean", "description": "true if valid until further notice/information, permanent, or no end by its nature (e.g. new buoy, depth change, permanent removal)"},
                        "is_correction": {"type": "boolean", "description": "true if this is a corrected / re-issued version of a notice with the same number"},
                        "source_file": {"type": ["string", "null"], "description": "Exact attachment file name that holds this notice text, or null if it is in the e-mail body"},
                        "text": {"type": "string", "description": "Full notice text copied VERBATIM from the source (English and Hebrew), coordinates exactly as written. Leave out letterhead and the address/phone footer."},
                        "doubts": {"type": ["string", "null"], "description": "Short note if something is contradictory or unclear (e.g. header date differs from text, number in subject differs from document). null if all is clear."},
                        "cancellation_only": {"type": "boolean", "description": "true if this notice only cancels earlier notices and/or announces that a hazard was removed or no longer exists, with no ongoing hazard, restriction or work of its own."},
                    },
                    "required": ["number", "year", "title", "start_date", "end_date", "open_ended", "is_correction", "source_file", "text", "doubts", "cancellation_only"],
                },
            },
            "cancels": {
                "type": "array",
                "description": "Earlier notices that this e-mail cancels (e.g. 'NTM 065 2026 CANCELLED', 'הודעה ... מבוטלת'). Never list the notices this e-mail itself issues.",
                "items": {
                    "type": "object",
                    "properties": {
                        "number": {"type": "integer"},
                        "year": {"type": "integer"},
                    },
                    "required": ["number", "year"],
                },
            },
            "maps": {
                "type": "array",
                "description": "Charts/maps showing the notice area, found in the provided images.",
                "items": {
                    "type": "object",
                    "properties": {
                        "image_id": {"type": "string"},
                        "x0": {"type": "number"},
                        "y0": {"type": "number"},
                        "x1": {"type": "number"},
                        "y1": {"type": "number"},
                        "notice_number": {"type": ["integer", "null"]},
                    },
                    "required": ["image_id", "x0", "y0", "x1", "y1", "notice_number"],
                },
            },
        },
        "required": ["kind", "notices", "cancels", "maps"],
    },
}

RASPAN_AI_PROMPT = """You read e-mails sent by the Israeli Ministry of Transport, Shipping and Ports Administration, to a yacht skipper.
They are written by a person, so formats vary and typos happen ("TILL FRUTHER NOTICE", empty START/VALID fields, the number in the subject can differ from the number inside the document because an old template was copied).

Rules:
- Notice number and year: NTM numbers look like "074/2026", "73 / 2026", "32 2026", "32-026", "0 7 4 / 2026". Give number and 4-digit year. If subject and document disagree, use the one that fits the content best and explain in doubts.
- One e-mail can contain several notices (e.g. "Notice to mariner 49 & 50"). Return each separately with its own source_file.
- Dates: the e-mail date given below is the date of sending, NOT a validity date. Use START/VALID/End fields and the text. If the text gives exact days (e.g. "on the 29 and 30 of November and 01 of December"), start/end follow them. If the header and the text disagree, take the later end date and write it in doubts.
- open_ended: true for "until/till further notice/information" (any spelling), "End – Further Notice", permanent changes, new or removed buoys, depth changes, pipelines, or when the notice obviously has no end. If the end is simply not given and it is a temporary event, open_ended=false, end_date=null and write it in doubts.
- cancellation_only: a notice like "NTM 027 cancelled, the submerged buoy was removed" is cancellation_only=true. A notice that issues a new hazard or work and also cancels an old one is false.
- Cancellations: list every earlier NTM that this e-mail cancels, in English or Hebrew ("cancelled", "canceled", "cancel", "no longer valid", "withdrawn", "superseded", "מבוטלת", "בטלה"). A notice never cancels itself. Words like "exercise may be cancelled" are not cancellations.
- maps: look at the images. If one shows a chart or map of the area, give its image_id and the box around the map (fractions 0..1 of image width/height, x0,y0 top-left, x1,y1 bottom-right), generous rather than tight, including the coordinate table next to it if it is part of the figure. Do not include signatures or letterhead. No map -> empty list.
- text: copy verbatim, do not translate or summarise. For scanned documents, transcribe what you can read.
Always call the record_email tool."""


def call_anthropic(content):
    if not ANTHROPIC_API_KEY:
        raise RuntimeError("ANTHROPIC_API_KEY is not set")

    payload = {
        "model": ANTHROPIC_MODEL,
        "max_tokens": 16000,
        "system": RASPAN_AI_PROMPT,
        "tools": [RASPAN_AI_TOOL],
        "tool_choice": {"type": "auto"},
        "messages": [{"role": "user", "content": content}],
    }
    headers = {
        "x-api-key": ANTHROPIC_API_KEY,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }

    last_err = None
    for attempt in range(4):
        try:
            r = requests.post(ANTHROPIC_URL, headers=headers, json=payload, timeout=180)
        except Exception as e:
            last_err = e
            time.sleep(5 * (attempt + 1))
            continue

        if r.status_code in (429, 500, 502, 503, 529):
            last_err = RuntimeError(f"Anthropic HTTP {r.status_code}")
            time.sleep(10 * (attempt + 1))
            continue

        if r.status_code != 200:
            raise RuntimeError(f"Anthropic HTTP {r.status_code}: {r.text[:300]}")

        data = r.json()
        for block in data.get("content", []):
            if block.get("type") == "tool_use":
                return block.get("input") or {}

        last_err = RuntimeError("AI returned no structured answer")
        continue

    raise last_err or RuntimeError("AI request failed")


def analyze_email(msg, uid):
    """Готовит письмо для ИИ, вызывает его, возвращает (результат, вложения, картинки страниц)."""
    subject = decode_mime_words(msg.get("Subject", ""))
    sent = decode_mime_words(msg.get("Date", ""))
    body = extract_email_text(msg)
    body = re.sub(r"[​-‏­͏⁠﻿]+", "", body)
    body = re.sub(r"[ \t]+", " ", body)
    body = re.sub(r"\n\s*\n+", "\n", body).strip()[:6000]

    files = email_attachments(msg)

    content = [{
        "type": "text",
        "text": f"E-mail subject: {subject}\nE-mail date: {sent}\n\nE-mail body:\n{body or '(empty)'}",
    }]

    images = {}  # image_id -> {"file": name, "page": n, "img": PIL hi-res}
    ai_images = 0

    for f in files:
        f["text"] = ""

        if f["kind"] == "docx":
            try:
                f["text"] = read_docx_full(f["data"])
            except Exception as e:
                f["text"] = f"(could not read: {e})"
            content.append({
                "type": "text",
                "text": f"Attachment '{f['name']}' (Word) text:\n{f['text'][:15000]}",
            })
            if Image is not None:
                for img_name, img_bytes in docx_images(f["data"]):
                    if ai_images >= RASPAN_MAX_IMAGES_FOR_AI:
                        break
                    try:
                        img = Image.open(BytesIO(img_bytes)).convert("RGB")
                    except Exception:
                        continue
                    ai_images += 1
                    image_id = f"img{ai_images}"
                    images[image_id] = {"file": f["name"], "page": img_name, "img": img}
                    content.append({"type": "text", "text": f"{image_id}: picture '{img_name}' inside '{f['name']}'"})
                    content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": image_for_ai(img)}})

        elif f["kind"] == "pdf":
            text, pages = "", []
            try:
                text, pages = pdf_text_and_pages(f["data"], scale=2.5)
            except Exception as e:
                text = f"(could not read: {e})"
            f["text"] = text
            content.append({
                "type": "text",
                "text": f"Attachment '{f['name']}' (PDF) extracted text:\n{(text or '(no text layer, scanned)')[:15000]}",
            })
            for n, img in enumerate(pages, start=1):
                if img is None or ai_images >= RASPAN_MAX_IMAGES_FOR_AI:
                    continue
                ai_images += 1
                image_id = f"img{ai_images}"
                images[image_id] = {"file": f["name"], "page": n, "img": img}
                content.append({"type": "text", "text": f"{image_id}: page {n} of '{f['name']}'"})
                content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": image_for_ai(img)}})

        elif f["kind"] == "image" and Image is not None:
            if ai_images >= RASPAN_MAX_IMAGES_FOR_AI:
                continue
            try:
                img = Image.open(BytesIO(f["data"])).convert("RGB")
            except Exception:
                continue
            ai_images += 1
            image_id = f"img{ai_images}"
            images[image_id] = {"file": f["name"], "page": 1, "img": img}
            content.append({"type": "text", "text": f"{image_id}: image attachment '{f['name']}'"})
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": image_for_ai(img)}})

        else:
            content.append({"type": "text", "text": f"Attachment '{f['name']}' ({f['mime']}) not readable."})

    result = call_anthropic(content)
    return subject, body, files, images, result


def crop_map(images, item):
    info = images.get(str(item.get("image_id", "")))
    if not info or Image is None:
        return None

    img = info["img"]
    w, h = img.size

    try:
        x0, y0, x1, y1 = [float(item[k]) for k in ("x0", "y0", "x1", "y1")]
    except Exception:
        return img

    # иногда модель отдаёт проценты или пиксели
    if max(x0, y0, x1, y1) > 1.5:
        if max(x0, x1) <= 100 and max(y0, y1) <= 100:
            x0, y0, x1, y1 = x0 / 100, y0 / 100, x1 / 100, y1 / 100
        else:
            x0, x1 = x0 / w, x1 / w
            y0, y1 = y0 / h, y1 / h

    x0, x1 = sorted((max(0.0, min(1.0, x0)), max(0.0, min(1.0, x1))))
    y0, y1 = sorted((max(0.0, min(1.0, y0)), max(0.0, min(1.0, y1))))

    if (x1 - x0) < 0.08 or (y1 - y0) < 0.08:
        return img  # не уверены в рамке - вся страница

    pad = 0.03
    x0, y0 = max(0.0, x0 - pad), max(0.0, y0 - pad)
    x1, y1 = min(1.0, x1 + pad), min(1.0, y1 + pad)

    if (x1 - x0) * (y1 - y0) > 0.85:
        return img

    return img.crop((int(x0 * w), int(y0 * h), int(x1 * w), int(y1 * h)))


def store_bytes(folder, name, data):
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, safe_name(name))
    with open(path, "wb") as fh:
        fh.write(data)
    return path


def body_from_docx(text):
    lines = []
    for line in (text or "").splitlines():
        s = line.strip()
        if not s:
            continue
        if "PAL-YAM" in s.upper() or "P.O.BOX" in s.upper():
            continue
        if re.fullmatch(r"(?:N\s*O\s*T\s*I\s*C\s*E\s+T\s*O\s+M\s*A\s*R\s*I\s*N\s*E\s*R\s*S?)", s, re.I):
            continue
        lines.append(re.sub(r"\s{3,}", "   ", s))
    return "\n".join(lines)


# ---------- archive ----------
def notice_status(rec, today=None):
    """active / open / upcoming / expired / cancelled"""
    today = today or israel_today()

    manual = rec.get("manual")
    if manual == "cancelled":
        return "cancelled"
    if rec.get("cancellation_notice") and manual != "active":
        return "cancellation"
    if rec.get("cancelled_by") and manual != "active":
        return "cancelled"
    if manual == "active":
        return "active"

    start = parse_iso_date(rec.get("start_date"))
    end = parse_iso_date(rec.get("end_date"))

    if end and end < today:
        return "expired"
    if start and start > today:
        return "upcoming"
    if not end:
        return "open"
    return "active"


STATUS_ICON = {
    "active": "🟢",
    "open": "♾",
    "upcoming": "🕒",
    "expired": "⌛",
    "cancelled": "❌",
    "cancellation": "🔁",
}


def validity_text(rec):
    end = fmt_date(rec.get("end_date"))
    if end:
        return end
    if rec.get("open_ended"):
        return "Until further notice"
    return "Not stated"


def apply_cancel(db, target_key, by_key, when):
    """Помечает все записи с этим номером как отменённые. Возвращает список отменённых ключей."""
    hit = []
    for key, rec in db["notices"].items():
        if rec.get("number_key") == target_key and not rec.get("cancelled_by"):
            rec["cancelled_by"] = by_key
            rec["cancelled_on"] = when
            hit.append(key)
    if not hit:
        db["pending_cancels"][target_key] = {"by": by_key, "on": when}
    return hit


def ingest_result(db, uid, msg_id, subject, body, files, images, result, email_date):
    """Кладёт разобранное письмо в архив. Возвращает события для уведомлений."""
    events = []
    folder = os.path.join(RASPAN_FILES_DIR, safe_name(msg_id or f"uid{uid}", 60))

    stored_files = []
    by_name = {}
    for f in files:
        try:
            path = store_bytes(folder, f["name"], f["data"])
        except Exception:
            continue
        entry = {"name": f["name"], "path": path, "kind": f["kind"]}
        stored_files.append(entry)
        by_name[f["name"]] = f

    kind = result.get("kind") or "not_a_notice"
    notices = result.get("notices") or []
    own_keys = []

    # карты
    maps_by_notice = {}
    for i, item in enumerate(result.get("maps") or [], start=1):
        try:
            img = crop_map(images, item)
        except Exception:
            img = None
        if img is None:
            continue
        bio = BytesIO()
        img.convert("RGB").save(bio, format="JPEG", quality=85)
        path = store_bytes(folder, f"map_{i}.jpg", bio.getvalue())
        maps_by_notice.setdefault(item.get("notice_number"), []).append({"path": path})

    for n in notices:
        key = notice_key(n.get("number"), n.get("year"))
        if not key:
            continue
        own_keys.append(key)

        text = (n.get("text") or "").strip()
        src = n.get("source_file")
        if src and src in by_name and by_name[src]["kind"] == "docx" and by_name[src].get("text"):
            text = body_from_docx(by_name[src]["text"])
        else:
            src = None

        record_key = key
        existing = db["notices"].get(key)
        if existing and existing.get("uid") != uid and not n.get("is_correction"):
            # другой документ с тем же номером (человеческая ошибка) - храним рядом
            if (existing.get("title") or "").lower() != (n.get("title") or "").lower():
                record_key = f"{key}#{uid}"

        if len(notices) == 1:
            maps = [m for lst in maps_by_notice.values() for m in lst]
        else:
            maps = maps_by_notice.get(n.get("number"), []) + maps_by_notice.get(None, [])

        rec = {
            "number_key": key,
            "uid": uid,
            "msg_id": msg_id,
            "email_date": email_date,
            "subject": subject,
            "title": (n.get("title") or "").strip(),
            "start_date": n.get("start_date"),
            "end_date": n.get("end_date"),
            "open_ended": bool(n.get("open_ended")),
            "doubts": n.get("doubts"),
            "text": text,
            "source_file": src,
            "text_version": 2,
            "files": stored_files,
            "maps": maps,
            "cancelled_by": None,
            "cancelled_on": None,
            "manual": None,
            "cancellation_notice": kind == "cancellation_only" or bool(n.get("cancellation_only")),
        }

        if existing and record_key == key:
            # исправленная версия: ручные пометки и отмена сохраняются
            rec["manual"] = existing.get("manual")
            rec["cancelled_by"] = existing.get("cancelled_by")
            rec["cancelled_on"] = existing.get("cancelled_on")
            if not rec["cancellation_notice"]:
                events.append(("updated", record_key))
        elif not rec["cancellation_notice"]:
            events.append(("new", record_key))

        pend = db["pending_cancels"].pop(key, None)
        if pend and not rec["cancelled_by"]:
            rec["cancelled_by"] = pend["by"]
            rec["cancelled_on"] = pend["on"]

        db["notices"][record_key] = rec

    by_key = own_keys[0] if own_keys else (f"e-mail {email_date}" if email_date else "e-mail")
    for c in result.get("cancels") or []:
        target = notice_key(c.get("number"), c.get("year"))
        if not target or target in own_keys:
            continue
        for hit in apply_cancel(db, target, by_key, email_date):
            events.append(("cancelled", hit))

    db["emails"][msg_id or f"uid{uid}"] = {
        "uid": uid,
        "subject": subject,
        "kind": kind,
        "notices": own_keys,
        "date": email_date,
    }

    return events


def raspan_fetch_uids(mail, after_uid):
    result, data = mail.uid("search", None, "FROM", SENDER_KEYWORD)
    if result != "OK" or not data or not data[0]:
        return []
    uids = []
    for raw in data[0].split():
        try:
            u = int(raw)
        except Exception:
            continue
        if u > int(after_uid or 0):
            uids.append(u)
    return sorted(uids)


def email_date_iso(msg):
    try:
        from email.utils import parsedate_to_datetime
        dt = parsedate_to_datetime(msg.get("Date"))
        return dt.astimezone(ISRAEL_TZ).date().isoformat()
    except Exception:
        return None


def sync_raspan(notify_bot=None):
    """Забирает новые письма, разбирает ИИ, обновляет архив. Можно звать из фона."""
    if not RASPAN_SYNC_LOCK.acquire(blocking=False):
        return []

    all_events = []
    mail = None
    aborted = False
    try:
        RASPAN_STATE["running"] = True
        with RASPAN_LOCK:
            db = raspan_db()
            first_run = not db["initialized"]
            last_uid = db["last_uid"]
            retry = list(db["retry_uids"])

        mail = connect_gmail()
        uids = raspan_fetch_uids(mail, last_uid)
        queue = sorted(set(uids) | set(int(u) for u in retry))

        RASPAN_STATE["done"] = 0
        RASPAN_STATE["total"] = len(queue)

        for uid in queue:
            msg = fetch_email_by_uid(mail, uid)
            RASPAN_STATE["done"] += 1
            if msg is None:
                continue

            msg_id = normalize_message_id(msg) or f"uid{uid}"
            from_header = decode_mime_words(msg.get("From", ""))

            with RASPAN_LOCK:
                db = raspan_db()
                seen = msg_id in db["emails"]

            if seen or SENDER_KEYWORD.lower() not in from_header.lower():
                with RASPAN_LOCK:
                    db = raspan_db()
                    db["last_uid"] = max(db["last_uid"], uid)
                    if uid in db["retry_uids"]:
                        db["retry_uids"].remove(uid)
                continue

            try:
                subject, body, files, images, result = analyze_email(msg, uid)
            except Exception as e:
                no_key = "ANTHROPIC_API_KEY" in str(e)
                with RASPAN_LOCK:
                    db = raspan_db()
                    db["last_error"] = f"{datetime.now(ISRAEL_TZ):%d.%m %H:%M} UID {uid}: {e}"
                    attempts = db.setdefault("attempts", {})
                    if not no_key:
                        attempts[str(uid)] = attempts.get(str(uid), 0) + 1
                    if attempts.get(str(uid), 0) < RASPAN_MAX_AI_ATTEMPTS:
                        if uid not in db["retry_uids"]:
                            db["retry_uids"].append(uid)
                    else:
                        if uid in db["retry_uids"]:
                            db["retry_uids"].remove(uid)
                        db.setdefault("failed_uids", []).append(uid)
                    db["last_uid"] = max(db["last_uid"], uid)
                raspan_save()
                if no_key:
                    aborted = True
                    break
                continue

            with RASPAN_LOCK:
                db = raspan_db()
                events = ingest_result(
                    db, uid, msg_id, subject, body, files, images, result,
                    email_date_iso(msg),
                )
                db["last_uid"] = max(db["last_uid"], uid)
                if uid in db["retry_uids"]:
                    db["retry_uids"].remove(uid)
            raspan_save()

            if not first_run:
                all_events.extend(events)

        with RASPAN_LOCK:
            db = raspan_db()
            if not aborted:
                db["initialized"] = True
            db["last_sync"] = datetime.now(ISRAEL_TZ).strftime("%d.%m.%Y %H:%M")
        raspan_save()

    finally:
        RASPAN_STATE["running"] = False
        try:
            if mail is not None:
                mail.logout()
        except Exception:
            pass
        RASPAN_SYNC_LOCK.release()

    if notify_bot is not None and all_events:
        notify_events(notify_bot, all_events)

    return all_events


# ---------- sending ----------
def build_notice_message(key, rec):
    status = notice_status(rec)
    icon = STATUS_ICON.get(status, "")
    number = rec.get("number_key") or key

    lines = [
        f"{icon} <b>Notice to mariner No:</b> {html_escape(number)}",
    ]
    if rec.get("title"):
        lines.append(f"<b>{html_escape(rec['title'])}</b>")
    lines.append(f"<b>Start:</b> {html_escape(fmt_date(rec.get('start_date')) or 'Not stated')}")
    lines.append(f"<b>Valid:</b> {html_escape(validity_text(rec))}")

    if status == "cancelled":
        by = rec.get("cancelled_by") or "manually"
        lines.append(f"<b>Cancelled by:</b> {html_escape(by)}")
    if status == "upcoming":
        lines.append("<i>Not started yet</i>")
    if rec.get("doubts"):
        lines.append(f"⚠️ <i>{html_escape(rec['doubts'])}</i>")

    return "\n".join(lines) + "\n\n" + add_coordinate_links(rec.get("text") or "")


def send_html(bot, chat_id, text):
    for chunk in split_html_message(text):
        try:
            bot.send_message(chat_id=chat_id, text=chunk, parse_mode="HTML", disable_web_page_preview=True)
        except Exception:
            plain = re.sub(r"<[^>]+>", "", chunk)
            bot.send_message(chat_id=chat_id, text=html.unescape(plain), disable_web_page_preview=True)


def send_stored_file(bot, chat_id, item, as_photo=False):
    """Шлёт файл; после первой отправки запоминает file_id Телеграма."""
    file_id = item.get("photo_id" if as_photo else "file_id")
    try:
        if file_id:
            if as_photo:
                bot.send_photo(chat_id=chat_id, photo=file_id)
            else:
                bot.send_document(chat_id=chat_id, document=file_id)
            return True
    except Exception:
        pass

    path = item.get("path")
    if not path or not os.path.exists(path):
        return False

    with open(path, "rb") as fh:
        if as_photo:
            m = bot.send_photo(chat_id=chat_id, photo=fh)
            if m and m.photo:
                item["photo_id"] = m.photo[-1].file_id
        else:
            bio = BytesIO(fh.read())
            bio.name = item.get("name") or os.path.basename(path)
            m = bot.send_document(chat_id=chat_id, document=bio)
            if m and m.document:
                item["file_id"] = m.document.file_id
    return True


def send_notice(bot, chat_id, key, rec):
    send_html(bot, chat_id, build_notice_message(key, rec))

    sent_map = False
    for item in rec.get("maps") or []:
        try:
            sent_map = send_stored_file(bot, chat_id, item, as_photo=True) or sent_map
        except Exception:
            pass

    if not sent_map:
        # карты в PDF нет - рисуем по координатам из текста
        send_coords_map(bot, chat_id, rec.get("text") or "")

    for item in rec.get("files") or []:
        try:
            send_stored_file(bot, chat_id, item)
        except Exception:
            pass


def sort_key(item):
    key, rec = item
    nk = rec.get("number_key") or key
    try:
        num, year = nk.split("/")
        return (int(year[:4]), int(num), key)
    except Exception:
        return (0, 0, key)


def active_notices():
    with RASPAN_LOCK:
        db = raspan_db()
        items = [
            (k, r) for k, r in db["notices"].items()
            if notice_status(r) in ("active", "open", "upcoming")
        ]
    return sorted(items, key=sort_key)


def find_notices(number_key):
    with RASPAN_LOCK:
        db = raspan_db()
        return sorted(
            [(k, r) for k, r in db["notices"].items() if r.get("number_key") == number_key],
            key=sort_key,
        )


def remember_subscriber(chat_id):
    with RASPAN_LOCK:
        db = raspan_db()
        if chat_id not in db["subscribers"] and chat_id not in db.setdefault("unsubscribed", []):
            db["subscribers"].append(chat_id)
            raspan_save()


def notify_events(bot, events):
    with RASPAN_LOCK:
        db = raspan_db()
        subs = list(db["subscribers"])
        notices = db["notices"]
        prepared = []
        for kind, key in events:
            rec = notices.get(key)
            if rec:
                prepared.append((kind, key, rec))

    for chat_id in subs:
        for kind, key, rec in prepared:
            try:
                number = rec.get("number_key") or key
                if kind == "cancelled":
                    bot.send_message(
                        chat_id=chat_id,
                        text=f"❌ NTM {number} cancelled by {rec.get('cancelled_by')}\n{rec.get('title') or ''}".strip(),
                    )
                elif kind == "updated":
                    bot.send_message(chat_id=chat_id, text=f"✏️ NTM {number} corrected")
                    send_notice(bot, chat_id, key, rec)
                else:
                    bot.send_message(chat_id=chat_id, text=f"🆕 New NTM {number}")
                    send_notice(bot, chat_id, key, rec)
            except Exception:
                continue

    raspan_save()  # file_id после отправки


def raspan_button(update, context):
    chat_id = update.message.chat.id
    remember_subscriber(chat_id)

    with RASPAN_LOCK:
        db = raspan_db()
        initialized = db["initialized"]

    if not initialized:
        if not ANTHROPIC_API_KEY:
            update.message.reply_text("Raspan: ANTHROPIC_API_KEY is not set in Railway.")
            return
        if RASPAN_STATE["running"]:
            update.message.reply_text(
                f"Building the archive for the first time: {RASPAN_STATE['done']} of {RASPAN_STATE['total']} e-mails. Try again in a few minutes."
            )
        else:
            update.message.reply_text("Building the archive for the first time. Try again in a few minutes.")
            context.job_queue.run_once(lambda ctx: sync_raspan(), 1)
        return

    items = active_notices()
    if not items:
        update.message.reply_text("No active notices")
        return

    for key, rec in items:
        try:
            send_notice(context.bot, chat_id, key, rec)
        except Exception as e:
            update.message.reply_text(f"Error sending {key}: {e}")

    raspan_save()


def is_admin(update):
    if not ADMIN_IDS:
        return True
    return str(update.effective_user.id) in ADMIN_IDS


def cmd_archive(update, context):
    with RASPAN_LOCK:
        db = raspan_db()
        items = sorted(db["notices"].items(), key=sort_key, reverse=True)
        last_sync = db.get("last_sync")
        last_error = db.get("last_error")
        retry = list(db.get("retry_uids") or [])

    lines = []
    for key, rec in items:
        status = notice_status(rec)
        icon = STATUS_ICON.get(status, "")
        number = rec.get("number_key") or key
        title = rec.get("title") or ""
        if status == "cancelled":
            tail = f"cancelled by {rec.get('cancelled_by') or 'hand'}"
        elif status == "cancellation":
            tail = "cancellation notice"
        elif status == "expired":
            tail = f"expired {fmt_date(rec.get('end_date'))}"
        else:
            tail = validity_text(rec)
        warn = " ⚠️" if rec.get("doubts") else ""
        lines.append(f"{icon} {number} · {title} · {tail}{warn}")

    footer = [f"\nLast mail check: {last_sync or 'never'}"]
    if retry:
        footer.append(f"Waiting for retry: {len(retry)} e-mail(s)")
    if last_error:
        footer.append(f"Last error: {last_error}")

    text = "\n".join(lines) if lines else "Archive is empty"
    text += "\n" + "\n".join(footer)

    for chunk in split_plain_message(text, limit=4000):
        update.message.reply_text(chunk, disable_web_page_preview=True)


def cmd_notice(update, context):
    key = parse_user_notice_key(" ".join(context.args or []))
    if not key:
        update.message.reply_text("Usage: /notice 45/26")
        return
    found = find_notices(key)
    if not found:
        update.message.reply_text(f"{key} not found in archive")
        return
    for k, rec in found:
        send_notice(context.bot, update.message.chat.id, k, rec)
    raspan_save()


def set_manual(update, context, value):
    if not is_admin(update):
        update.message.reply_text("Not allowed")
        return
    key = parse_user_notice_key(" ".join(context.args or []))
    if not key:
        update.message.reply_text("Usage: /cancel 45/26  or  /restore 45/26")
        return
    with RASPAN_LOCK:
        db = raspan_db()
        hits = [r for r in db["notices"].values() if r.get("number_key") == key]
        for rec in hits:
            rec["manual"] = value
    if not hits:
        update.message.reply_text(f"{key} not found in archive")
        return
    raspan_save()
    word = "cancelled" if value == "cancelled" else "restored (shown as active)"
    update.message.reply_text(f"{key} {word}")


def cmd_cancel(update, context):
    set_manual(update, context, "cancelled")


def cmd_restore(update, context):
    set_manual(update, context, "active")


def cmd_auto(update, context):
    """Снять ручную пометку, вернуть автоматический статус."""
    set_manual(update, context, None)


def cmd_check(update, context):
    if RASPAN_STATE["running"]:
        update.message.reply_text(
            f"Mail check is already running: {RASPAN_STATE['done']} of {RASPAN_STATE['total']}"
        )
        return
    update.message.reply_text("Checking mail…")
    bot = context.bot
    chat_id = update.message.chat.id

    def job(ctx):
        try:
            events = sync_raspan(notify_bot=bot)
            new = sum(1 for e in events if e[0] in ("new", "updated"))
            canc = sum(1 for e in events if e[0] == "cancelled")
            bot.send_message(chat_id=chat_id, text=f"Mail checked. New/corrected: {new}, cancelled: {canc}")
        except Exception as e:
            bot.send_message(chat_id=chat_id, text=f"Mail check error: {e}")

    context.job_queue.run_once(job, 1)


def cmd_alerts_on(update, context):
    chat_id = update.message.chat.id
    with RASPAN_LOCK:
        db = raspan_db()
        uns = db.setdefault("unsubscribed", [])
        if chat_id in uns:
            uns.remove(chat_id)
        if chat_id not in db["subscribers"]:
            db["subscribers"].append(chat_id)
    raspan_save()
    update.message.reply_text("Alerts on: new and cancelled notices will be sent here")


def cmd_alerts_off(update, context):
    chat_id = update.message.chat.id
    with RASPAN_LOCK:
        db = raspan_db()
        if chat_id in db["subscribers"]:
            db["subscribers"].remove(chat_id)
        uns = db.setdefault("unsubscribed", [])
        if chat_id not in uns:
            uns.append(chat_id)
    raspan_save()
    update.message.reply_text("Alerts off")


def cmd_myid(update, context):
    update.message.reply_text(f"Your Telegram id: {update.effective_user.id}")


def docx_for_record(rec):
    """Путь к docx, из которого взят текст извещения."""
    docs = [f for f in rec.get("files") or [] if f.get("kind") == "docx" and os.path.exists(f.get("path") or "")]
    if rec.get("source_file"):
        for f in docs:
            if f.get("name") == rec["source_file"]:
                return f["path"]
    if len(docs) == 1:
        return docs[0]["path"]
    try:
        num, year = (rec.get("number_key") or "").split("/")
        pat = re.compile(r"0*" + str(int(num)) + r"\s*[/\-]\s*(?:20)?" + year[2:])
    except Exception:
        return None
    for f in docs:
        try:
            with open(f["path"], "rb") as fh:
                if pat.search(read_docx_full(fh.read())):
                    return f["path"]
        except Exception:
            continue
    return None


def migrate_docx_text_order():
    """Один раз пересобирает текст извещений из сохранённых docx в правильном порядке (без ИИ)."""
    changed = 0
    with RASPAN_LOCK:
        db = raspan_db()
        for rec in db["notices"].values():
            if rec.get("text_version") == 2:
                continue
            path = docx_for_record(rec)
            if path:
                try:
                    with open(path, "rb") as fh:
                        rec["text"] = body_from_docx(read_docx_full(fh.read()))
                    rec["source_file"] = os.path.basename(path)
                    changed += 1
                except Exception:
                    pass
            rec["text_version"] = 2
    if changed:
        try:
            for name in os.listdir(MAP_CACHE_DIR):
                os.remove(os.path.join(MAP_CACHE_DIR, name))
        except Exception:
            pass
    raspan_save()
    return changed


def migrate_cancellation_notices():
    """Уже разобранные извещения, которые только отменяют другие ('027 cancelled, buoy removed'),
    помечаем как отмены, чтобы они не показывались в Raspan."""
    word = re.compile(r"cancel|removed|withdrawn|no longer|מבוטל", re.I)
    changed = 0
    with RASPAN_LOCK:
        db = raspan_db()
        cancellers = {r.get("cancelled_by") for r in db["notices"].values() if r.get("cancelled_by")}
        for key, rec in db["notices"].items():
            if rec.get("cancellation_notice") or rec.get("manual"):
                continue
            number = rec.get("number_key") or key
            if number in cancellers and word.search(rec.get("title") or ""):
                rec["cancellation_notice"] = True
                changed += 1
    if changed:
        raspan_save()
    return changed


def reparse_uid(uid):
    """Заново отдаёт одно письмо ИИ и обновляет архив (ручные пометки сохраняются)."""
    mail = connect_gmail()
    try:
        msg = fetch_email_by_uid(mail, uid)
    finally:
        try:
            mail.logout()
        except Exception:
            pass
    if msg is None:
        raise RuntimeError(f"e-mail UID {uid} not found")
    msg_id = normalize_message_id(msg) or f"uid{uid}"
    subject, body, files, images, result = analyze_email(msg, uid)
    with RASPAN_LOCK:
        db = raspan_db()
        for rec in db["notices"].values():
            if rec.get("uid") == uid:
                rec["maps"] = []
        events = ingest_result(db, uid, msg_id, subject, body, files, images, result, email_date_iso(msg))
    raspan_save()
    return events


def cmd_reparse(update, context):
    if not is_admin(update):
        update.message.reply_text("Not allowed")
        return
    arg = " ".join(context.args or []).strip().lower()
    with RASPAN_LOCK:
        db = raspan_db()
        if arg == "all":
            uids = sorted({int(r.get("uid")) for r in db["notices"].values() if r.get("uid")})
        else:
            key = parse_user_notice_key(arg)
            uids = sorted({int(r.get("uid")) for r in db["notices"].values() if key and r.get("number_key") == key and r.get("uid")})
    if not uids:
        update.message.reply_text("Usage: /reparse 59/26  or  /reparse all")
        return
    chat_id = update.message.chat.id
    bot = context.bot
    update.message.reply_text(f"Re-reading {len(uids)} e-mail(s) with AI…")

    def job(ctx):
        ok, bad = 0, 0
        for uid in uids:
            try:
                reparse_uid(uid)
                ok += 1
            except Exception as e:
                bad += 1
                with RASPAN_LOCK:
                    raspan_db()["last_error"] = f"{datetime.now(ISRAEL_TZ):%d.%m %H:%M} reparse UID {uid}: {e}"
        bot.send_message(chat_id=chat_id, text=f"Done. Updated: {ok}, errors: {bad}")

    context.job_queue.run_once(job, 1)


def raspan_background_job(context):
    try:
        sync_raspan(notify_bot=context.bot)
    except Exception as e:
        with RASPAN_LOCK:
            raspan_db()["last_error"] = f"{datetime.now(ISRAEL_TZ):%d.%m %H:%M} {e}"
        raspan_save()


# ---------------- SEALAGOM / NAVAREA III ----------------
def fetch_sealagom_page_text():
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Accept-Language": "en-US,en;q=0.9",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
    }

    r = requests.get(
        SEALAGOM_URL,
        headers=headers,
        timeout=25
    )

    r.raise_for_status()

    raw = r.text

    raw = re.sub(
        r"(?is)<script.*?>.*?</script>",
        " ",
        raw
    )

    raw = re.sub(
        r"(?is)<style.*?>.*?</style>",
        " ",
        raw
    )

    raw = re.sub(
        r"(?i)<br\s*/?>",
        "\n",
        raw
    )

    raw = re.sub(
        r"(?i)</p>",
        "\n",
        raw
    )

    raw = re.sub(
        r"(?i)</div>",
        "\n",
        raw
    )

    raw = re.sub(
        r"(?s)<[^>]+>",
        " ",
        raw
    )

    text = html.unescape(
        raw
    )

    text = text.replace(
        "\xa0",
        " "
    )

    text = re.sub(
        r"[ \t\r\f\v]+",
        " ",
        text
    )

    text = re.sub(
        r"\n+",
        "\n",
        text
    )

    text = re.sub(
        r"\s{2,}",
        " ",
        text
    ).strip()

    return text


def extract_navarea_messages(page_text):
    page_text = page_text or ""

    m = re.search(
        r'NAVAREA\s+III\s*-\s*\d{4}/\d{2}',
        page_text,
        re.I
    )

    if not m:
        return []

    text = page_text[m.start():]

    parts = re.split(
        r'(?=NAVAREA\s+III\s*-\s*\d{4}/\d{2})',
        text,
        flags=re.I
    )

    messages = []

    for part in parts:
        part = part.strip()

        if not part:
            continue

        id_match = re.match(
            r'NAVAREA\s+III\s*-\s*(\d{4}/\d{2})',
            part,
            re.I
        )

        if not id_match:
            continue

        nav_id = id_match.group(1).strip()

        part = re.split(
            r'(?:Sign In|Register|Search Messages|View Messages|Download \(|Subscribe\b)',
            part,
            maxsplit=1,
            flags=re.I
        )[0].strip()

        messages.append({
            "id": nav_id,
            "title": f"NAVAREA III - {nav_id}",
            "text": part,
        })

    return messages


def navarea_message_matches_box(
    message_text
):
    coords = extract_coordinates_for_filter(
        message_text
    )

    if not coords:
        return False, []

    hits = []

    for lat, lon in coords:
        if in_navarea_box(
            lat,
            lon
        ):
            hits.append(
                (lat, lon)
            )

    return len(hits) > 0, hits


def fetch_recent_matching_navarea():
    page_text = fetch_sealagom_page_text()
    messages = extract_navarea_messages(
        page_text
    )

    matched = []

    for msg in messages:
        ok, hits = navarea_message_matches_box(
            msg["text"]
        )

        if ok:
            msg["hits"] = hits
            matched.append(
                msg
            )

    return matched


def fetch_latest_matching_navarea():
    messages = fetch_recent_matching_navarea()
    return messages[0] if messages else None


def build_navarea_message(entry):
    linked_text = add_coordinate_links(
        entry["text"]
    )

    return (
        f"⚠️ <b>{html_escape(entry['title'])}</b>\n\n"
        f"{linked_text}"
    )


def process_navarea_entry(
    bot,
    chat_id,
    entry
):
    message = build_navarea_message(
        entry
    )

    for chunk in split_html_message(
        message
    ):
        bot.send_message(
            chat_id=chat_id,
            text=chunk,
            parse_mode="HTML",
            disable_web_page_preview=True
        )

    send_coords_map(bot, chat_id, entry.get("text") or "")

    return True


# ---------------- MAPS FROM COORDINATES ----------------
# Рисует картинку-карту по координатам из текста (Navarea и Raspan без карты в PDF).
# Подложка - тайлы OpenStreetMap, кешируются на диске.

MAP_SIZE = 900
MAP_TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
MAP_TILE_UA = "NavtexIsraelBot/1.0 (Telegram bot for skippers)"
MAP_TILES_DIR = os.path.join(DATA_DIR, "tiles")
MAP_CACHE_DIR = os.path.join(DATA_DIR, "maps5")
MAP_LAT_RANGE = (20.0, 46.0)
MAP_REF_PORTS = [
    ("Haifa", 32.82, 35.00), ("Hadera", 32.47, 34.88), ("Tel Aviv", 32.09, 34.77),
    ("Ashdod", 31.82, 34.64), ("Ashkelon", 31.68, 34.55), ("Eilat", 29.55, 34.95),
    ("Limassol", 34.67, 33.04), ("Larnaca", 34.91, 33.64), ("Paphos", 34.75, 32.41),
    ("Famagusta", 35.12, 33.94), ("Beirut", 33.90, 35.51), ("Port Said", 31.26, 32.30),
    ("Rhodes", 36.45, 28.23), ("Antalya", 36.88, 30.70), ("Mersin", 36.79, 34.63),
]
MAP_LON_RANGE = (10.0, 45.0)

_COORD_PATTERNS = None


def _coord_patterns():
    global _COORD_PATTERNS
    if _COORD_PATTERNS is not None:
        return _COORD_PATTERNS

    nb = r'(?<![\d.])'               # не середина другого числа
    deg_sep = r'(?:\s*[°º]\s*|\s+)'  # между градусами и минутами
    min_sep = r'(?:\s*[\'′]\s*|\s+)'  # между минутами и секундами
    pair_sep = r'[\s,;/:|\-–—]*'

    p_latn_longe = re.compile(
        nb + r'(?P<lat_deg>\d{1,2})\s+(?P<lat_min>\d{2})\s+(?P<lat_sec>\d{2}(?:\.\d+)?)\s*N?\s+'
        r'(?P<lon_deg>\d{3})\s+(?P<lon_min>\d{2})\s+(?P<lon_sec>\d{2}(?:\.\d+)?)\s*E?(?![\d.])',
        re.I
    )
    p_dms = re.compile(
        nb + r'(?P<lat_deg>\d{1,2})' + deg_sep + r'(?P<lat_min>\d{1,2})' + min_sep +
        r'(?P<lat_sec>\d{1,2}(?:\.\d+)?)\s*(?:["″])?\s*(?P<lat_dir>[NS])' + pair_sep +
        r'(?P<lon_deg>\d{1,3})' + deg_sep + r'(?P<lon_min>\d{1,2})' + min_sep +
        r'(?P<lon_sec>\d{1,2}(?:\.\d+)?)\s*(?:["″])?\s*(?P<lon_dir>[EW])',
        re.I
    )
    p_dm = re.compile(
        nb + r'(?P<lat_deg>\d{1,2})(?:\s*[°º]\s*|\s*[-–—:/,]\s*|\s+)(?P<lat_min>\d{1,2}(?:\.\d+)?)\s*[\'′]?\s*'
        r'(?P<lat_dir>[NS])' + pair_sep +
        r'(?P<lon_deg>\d{1,3})(?:\s*[°º]\s*|\s*[-–—:/,]\s*|\s+)(?P<lon_min>\d{1,2}(?:\.\d+)?)\s*[\'′]?\s*'
        r'(?P<lon_dir>[EW])',
        re.I
    )
    p_compact = re.compile(
        nb + r'(?P<lat_deg>\d{2})(?P<lat_min>\d{2}(?:\.\d+)?)\s*(?P<lat_dir>[NS])' + pair_sep +
        r'(?P<lon_deg>\d{3})(?P<lon_min>\d{2}(?:\.\d+)?)\s*(?P<lon_dir>[EW])',
        re.I
    )
    p_decimal = re.compile(
        nb + r'(?P<lat>\d{1,2}\.\d+)\s*[°º]?\s*(?P<lat_dir>[NS])' + pair_sep +
        r'(?P<lon>\d{1,3}\.\d+)\s*[°º]?\s*(?P<lon_dir>[EW])',
        re.I
    )

    def f_latn_longe(m):
        return (
            dms_to_decimal(m["lat_deg"], m["lat_min"], m["lat_sec"], "N"),
            dms_to_decimal(m["lon_deg"], m["lon_min"], m["lon_sec"], "E"),
        )

    def f_dms(m):
        return (
            dms_to_decimal(m["lat_deg"], m["lat_min"], m["lat_sec"], m["lat_dir"]),
            dms_to_decimal(m["lon_deg"], m["lon_min"], m["lon_sec"], m["lon_dir"]),
        )

    def f_dm(m):
        return (
            dm_to_decimal(m["lat_deg"], m["lat_min"], m["lat_dir"]),
            dm_to_decimal(m["lon_deg"], m["lon_min"], m["lon_dir"]),
        )

    def f_decimal(m):
        return (
            decimal_signed(m["lat"], m["lat_dir"]),
            decimal_signed(m["lon"], m["lon_dir"]),
        )

    _COORD_PATTERNS = [
        (p_dms, f_dms),
        (p_latn_longe, f_latn_longe),
        (p_dm, f_dm),
        (p_compact, f_dm),
        (p_decimal, f_decimal),
    ]
    return _COORD_PATTERNS


def coord_spans(text):
    """[(start, end, lat, lon)] без пересечений, по порядку в тексте."""
    found = []
    for prio, (pattern, conv) in enumerate(_coord_patterns()):
        for m in pattern.finditer(text or ""):
            try:
                lat, lon = conv(m)
            except Exception:
                continue
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                continue
            found.append((m.start(), m.end(), prio, lat, lon))

    found.sort(key=lambda x: (x[0], x[2], -(x[1] - x[0])))
    out = []
    last_end = -1
    for start, end, prio, lat, lon in found:
        if start < last_end:
            continue
        out.append((start, end, lat, lon))
        last_end = end
    return out


def coords_in_order(text):
    """Координаты в том порядке, в каком они идут в тексте."""
    return [(lat, lon) for _, _, lat, lon in coord_spans(text)]


def coordinate_groups_ctx(text):
    """Группы координат и текст перед каждой группой (по нему понимаем: линия или район).
    Строка без координат между точками начинает новую группу."""
    groups = []
    current = []
    context = []
    current_ctx = ""
    for line in (text or "").splitlines():
        pts = [
            p for p in coords_in_order(line)
            if MAP_LAT_RANGE[0] <= p[0] <= MAP_LAT_RANGE[1]
            and MAP_LON_RANGE[0] <= p[1] <= MAP_LON_RANGE[1]
        ]
        if pts:
            if not current:
                current_ctx = " ".join(context[-2:])
            for p in pts:
                if not current or current[-1] != p:
                    current.append(p)
        elif line.strip():
            if current:
                groups.append((current, current_ctx))
                current = []
                context = []
            context.append(line.strip())
    if current:
        groups.append((current, current_ctx))
    return groups


def coordinate_groups(text):
    return [g for g, _ in coordinate_groups_ctx(text)]


def guess_shape(text, n_points):
    t = (text or "").lower()
    if n_points <= 1:
        return "point"
    if n_points == 2:
        return "line"
    if re.search(r"\b(along|dotted line|cable|route|track|towing|tow)\b", t):
        return "line"
    if re.search(r"\b(area|bounded|within|confines|polygon|zone|region|box)\b", t):
        return "polygon"
    if re.search(r"\b(line|pipe ?line)\b", t):
        return "line"
    return "polygon"


def _lonlat_to_px(lat, lon, z):
    n = 256 * (2 ** z)
    x = (lon + 180.0) / 360.0 * n
    lat_r = math.radians(max(-85.0, min(85.0, lat)))
    y = (1 - math.log(math.tan(lat_r) + 1 / math.cos(lat_r)) / math.pi) / 2 * n
    return x, y


def _get_tile(z, x, y):
    n = 2 ** z
    x %= n
    if y < 0 or y >= n:
        return None
    path = os.path.join(MAP_TILES_DIR, str(z), str(x), f"{y}.png")
    if os.path.exists(path):
        try:
            return Image.open(path).convert("RGB")
        except Exception:
            pass
    try:
        r = requests.get(
            MAP_TILE_URL.format(z=z, x=x, y=y),
            headers={"User-Agent": MAP_TILE_UA},
            timeout=15,
        )
        if r.status_code != 200:
            return None
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(r.content)
        return Image.open(BytesIO(r.content)).convert("RGB")
    except Exception:
        return None


def _font(size):
    try:
        from PIL import ImageFont
        try:
            return ImageFont.truetype("DejaVuSans-Bold.ttf", size)
        except Exception:
            return ImageFont.load_default(size=size)
    except Exception:
        return None


def _nearest_port(lat, lon):
    best = None
    for name, plat, plon in MAP_REF_PORTS:
        d = math.hypot(plat - lat, (plon - lon) * math.cos(math.radians(lat)))
        if best is None or d < best[0]:
            best = (d, name, plat, plon)
    return best


def _draw_view(groups, contexts, bbox, size, detailed=True):
    """Рисует один кадр карты. bbox = (lat_min, lat_max, lon_min, lon_max)."""
    from PIL import ImageDraw

    lat_min, lat_max, lon_min, lon_max = bbox
    margin = 0.15
    zoom = 3
    for z in range(13, 2, -1):
        x0, y1 = _lonlat_to_px(lat_min, lon_min, z)
        x1, y0 = _lonlat_to_px(lat_max, lon_max, z)
        if (x1 - x0) <= size * (1 - 2 * margin) and (y1 - y0) <= size * (1 - 2 * margin):
            zoom = z
            break

    ax, ay1 = _lonlat_to_px(lat_min, lon_min, zoom)
    bx, by0 = _lonlat_to_px(lat_max, lon_max, zoom)
    cx, cy = (ax + bx) / 2, (ay1 + by0) / 2
    left, top = cx - size / 2, cy - size / 2

    canvas = Image.new("RGB", (size, size), (170, 211, 223))
    tiles_ok = 0
    for tx in range(int(left // 256), int((left + size) // 256) + 1):
        for ty in range(int(top // 256), int((top + size) // 256) + 1):
            tile = _get_tile(zoom, tx, ty)
            if tile is not None:
                canvas.paste(tile, (int(tx * 256 - left), int(ty * 256 - top)))
                tiles_ok += 1

    def px(p):
        x, y = _lonlat_to_px(p[0], p[1], zoom)
        return (x - left, y - top)

    red = (220, 30, 30)
    lw = 4 if detailed else 3

    overlay = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    for g, ctx in zip(groups, contexts):
        shape = guess_shape(ctx, len(g))
        xy = [px(p) for p in g]
        if shape == "polygon" and len(xy) >= 3:
            od.polygon(xy, fill=red + (70,))
            od.line(xy + [xy[0]], fill=red + (255,), width=lw)
        elif len(xy) >= 2:
            od.line(xy, fill=red + (255,), width=lw)

    canvas = Image.alpha_composite(canvas.convert("RGBA"), overlay).convert("RGB")
    d = ImageDraw.Draw(canvas)

    # маленькие фигуры обводим одним кольцом
    rings = []
    for g in groups:
        xy = [px(p) for p in g]
        xs, ys = [q[0] for q in xy], [q[1] for q in xy]
        if max(xs) - min(xs) < 24 and max(ys) - min(ys) < 24:
            c = (sum(xs) / len(xs), sum(ys) / len(ys))
            if not any(math.hypot(c[0] - r[0], c[1] - r[1]) < 40 for r in rings):
                rings.append(c)
    rr = 26 if detailed else 14
    for cx_, cy_ in rings:
        d.ellipse((cx_ - rr, cy_ - rr, cx_ + rr, cy_ + rr), outline=red, width=3)

    if detailed:
        font = _font(18)
        for g in groups:
            xy = [px(p) for p in g]
            n = len(xy)
            # кружки точек: пропускаем те, что слиплись с уже нарисованными
            drawn = []
            for x, y in xy:
                if all(math.hypot(x - a, y - b) >= 12 for a, b in drawn):
                    r = 7 if n == 1 else 5
                    d.ellipse((x - r, y - r, x + r, y + r), fill=(255, 255, 255), outline=red, width=3)
                    drawn.append((x, y))
            if n < 2:
                continue
            # номера: сначала первая и последняя, потом остальные, без наложений
            order = [0, n - 1] + list(range(1, n - 1))
            placed = []
            for k in order:
                x, y = xy[k]
                if all(math.hypot(x - a, y - b) >= 26 for a, b in placed):
                    d.text((x + 8, y - 22), str(k + 1), fill=(0, 0, 0), font=font, stroke_width=3, stroke_fill=(255, 255, 255))
                    placed.append((x, y))

    return canvas, tiles_ok > 0, (lambda lat, lon: px((lat, lon)))


def render_coords_map(groups, shape_hint_text="", contexts=None):
    """Карта района. Если берега в кадре нет, в углу добавляется маленькая обзорная карта.
    Возвращает (JPEG bytes, есть ли подложка) или None."""
    if Image is None:
        return None
    from PIL import ImageDraw

    pts = [p for g in groups for p in g]
    if not pts:
        return None
    contexts = contexts or [shape_hint_text] * len(groups)

    lat_min = min(p[0] for p in pts)
    lat_max = max(p[0] for p in pts)
    lon_min = min(p[1] for p in pts)
    lon_max = max(p[1] for p in pts)

    min_span = 0.12  # ~7 миль
    if lat_max - lat_min < min_span:
        c = (lat_max + lat_min) / 2
        lat_min, lat_max = c - min_span / 2, c + min_span / 2
    if lon_max - lon_min < min_span:
        c = (lon_max + lon_min) / 2
        lon_min, lon_max = c - min_span / 2, c + min_span / 2

    size = MAP_SIZE
    canvas, tiles_ok, _ = _draw_view(groups, contexts, (lat_min, lat_max, lon_min, lon_max), size)

    # Есть ли рядом порт? Если нет - обзорная карта в углу, чтобы было понятно, где это.
    clat, clon = (lat_min + lat_max) / 2, (lon_min + lon_max) / 2
    near = _nearest_port(clat, clon)
    span = max(lat_max - lat_min, lon_max - lon_min)
    if near and near[0] > span * 0.7 and near[0] < 4.0:
        _, _, plat, plon = near
        pad = 0.15
        ib = (
            min(lat_min, plat) - pad, max(lat_max, plat) + pad,
            min(lon_min, plon) - pad, max(lon_max, plon) + pad,
        )
        isize = 300
        inset, _, ipx = _draw_view(groups, contexts, ib, isize, detailed=False)
        di = ImageDraw.Draw(inset)
        # рамка показывает, где основной кадр
        x0, y0 = ipx(lat_max, lon_min)
        x1, y1 = ipx(lat_min, lon_max)
        if x1 - x0 < 14:
            m = (x0 + x1) / 2
            x0, x1 = m - 7, m + 7
        if y1 - y0 < 14:
            m = (y0 + y1) / 2
            y0, y1 = m - 7, m + 7
        di.rectangle((x0, y0, x1, y1), outline=(20, 20, 20), width=2)
        di.rectangle((0, 0, isize - 1, isize - 1), outline=(40, 40, 40), width=3)
        canvas.paste(inset, (size - isize - 10, 10))

    d = ImageDraw.Draw(canvas)
    small = _font(14)
    note = "© OpenStreetMap contributors" if tiles_ok else "Map tiles unavailable"
    d.rectangle((0, size - 22, size, size), fill=(255, 255, 255))
    d.text((6, size - 20), note + " · not for navigation", fill=(60, 60, 60), font=small)

    bio = BytesIO()
    canvas.save(bio, format="JPEG", quality=85)
    return bio.getvalue(), tiles_ok


def cluster_groups(items, gap_deg=0.3):
    """Объединяет близкие группы; далёкие районы пойдут на разные карты."""
    boxes = []
    for g, ctx in items:
        lats = [p[0] for p in g]
        lons = [p[1] for p in g]
        boxes.append((min(lats), max(lats), min(lons), max(lons)))
    parent = list(range(len(items)))

    def find(a):
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for a in range(len(items)):
        for b in range(a + 1, len(items)):
            A, B = boxes[a], boxes[b]
            dlat = max(0.0, max(A[0], B[0]) - min(A[1], B[1]))
            dlon = max(0.0, max(A[2], B[2]) - min(A[3], B[3]))
            if math.hypot(dlat, dlon) <= gap_deg:
                parent[find(a)] = find(b)

    clusters = {}
    for k in range(len(items)):
        clusters.setdefault(find(k), []).append(items[k])
    return list(clusters.values())[:4]


def coords_maps_for_text(text, cache_name=None):
    """Пути к картинкам-картам для текста (по одной на каждый отдельный район)."""
    with_ctx = coordinate_groups_ctx(text)
    if not with_ctx:
        return []

    items = []
    for g, ctx in with_ctx:
        # если перед группой нет подсказки и группа одна, смотрим на весь текст
        if guess_shape(ctx, 3) == "polygon" and not re.search(r"\b(area|bounded|polygon|zone)\b", ctx.lower()):
            ctx = ctx if len(with_ctx) > 1 else text
        items.append((g, ctx))

    import hashlib
    base = safe_name(
        cache_name or hashlib.sha1(
            json.dumps([g for g, _ in items]).encode() + (text or "").encode("utf-8", "ignore")
        ).hexdigest()[:16],
        60,
    )

    os.makedirs(MAP_CACHE_DIR, exist_ok=True)
    paths = []
    for n, cluster in enumerate(cluster_groups(items), start=1):
        name = f"{base}_{n}.jpg"
        path = os.path.join(MAP_CACHE_DIR, name)
        if os.path.exists(path):
            paths.append(path)
            continue
        res = render_coords_map([g for g, _ in cluster], text, [c for _, c in cluster])
        if not res:
            continue
        data, tiles_ok = res
        if not tiles_ok:
            path = os.path.join(MAP_CACHE_DIR, "_tmp_" + name)  # без подложки не кешируем
        with open(path, "wb") as fh:
            fh.write(data)
        paths.append(path)
    return paths


def coords_map_for_text(text, cache_name=None):
    paths = coords_maps_for_text(text, cache_name)
    return paths[0] if paths else None


def send_coords_map(bot, chat_id, text, cache_name=None):
    try:
        paths = coords_maps_for_text(text, cache_name)
    except Exception:
        paths = []
    sent = False
    for path in paths:
        try:
            with open(path, "rb") as fh:
                bot.send_photo(chat_id=chat_id, photo=fh)
            sent = True
        except Exception:
            continue
    return sent


# ---------------- WEATHER / GOV / NAVAREA BUTTONS ----------------
def handle_weather_button(
    update,
    context
):
    text = (
        update.message.text or ""
    ).strip()

    if text == GOV_BUTTON:
        try:
            raspan_button(update, context)
        except Exception as e:
            update.message.reply_text(
                f"Raspan error: {e}"
            )
        return

    if text == NAVAREA_BUTTON:
        with MAIL_LOCK:
            try:
                entries = (
                    fetch_recent_matching_navarea()
                )

                if not entries:
                    update.message.reply_text(
                        "No messages"
                    )
                    return

                sent_any = False

                for entry in reversed(entries):
                    ok = process_navarea_entry(
                        context.bot,
                        update.message.chat.id,
                        entry
                    )

                    if ok:
                        if entry["id"] not in cache["sealagom"]:
                            cache["sealagom"].append(
                                entry["id"]
                            )
                            save_cache(cache)

                        sent_any = True

                if not sent_any:
                    update.message.reply_text(
                        "No messages"
                    )

            except Exception as e:
                update.message.reply_text(
                    f"NAVAREA III error: {e}"
                )

        return

    if text == FORECAST_BUTTON:
        msg = get_metarea()

        for chunk in split_plain_message(
            msg,
            limit=4000
        ):
            update.message.reply_text(
                chunk
            )

        return

    # Кнопки погоды работают, только если они включены (SHOW_LIVE_WEATHER)
    if not SHOW_LIVE_WEATHER:
        return

    if text in CAMERI_BUOY_LOCATIONS:
        try:
            msg = build_cameri_buoy_message(
                text
            )
        except Exception as e:
            msg = (
                f"CAMERI buoy error: {e}"
            )

        for chunk in split_plain_message(
            msg,
            limit=4000
        ):
            update.message.reply_text(
                chunk
            )

        return

    if text in IMS_STATIONS:
        try:
            msg = build_ims_weather_message(
                IMS_STATIONS[text]
            )
        except Exception as e:
            msg = (
                f"IMS weather error: {e}"
            )

        for chunk in split_plain_message(
            msg,
            limit=4000
        ):
            update.message.reply_text(
                chunk
            )

        return

    if text not in WEATHER_BUTTONS:
        return


# ---------------- COMMANDS ----------------
def start(update, context):
    remember_subscriber(update.message.chat.id)
    update.message.reply_text(
        "Bot started",
        reply_markup=get_main_keyboard()
    )


def startbot(update, context):
    remember_subscriber(update.message.chat.id)
    update.message.reply_text(
        "Bot started",
        reply_markup=get_main_keyboard()
    )


def last_raspan(update, context):
    """Последнее пришедшее извещение (по времени письма), в любом статусе."""
    remember_subscriber(update.message.chat.id)

    with RASPAN_LOCK:
        db = raspan_db()
        items = list(db["notices"].items())
        last_sync = db.get("last_sync")
        initialized = db["initialized"]

    if not items:
        if not initialized and RASPAN_STATE["running"]:
            update.message.reply_text(
                f"Building the archive: {RASPAN_STATE['done']} of {RASPAN_STATE['total']} e-mails. Try again in a few minutes."
            )
        else:
            update.message.reply_text("No messages")
        return

    key, rec = max(items, key=lambda kv: (int(kv[1].get("uid") or 0), sort_key(kv)))
    update.message.reply_text(
        f"Last e-mail received: {fmt_date(rec.get('email_date')) or '?'} · last mail check: {last_sync or 'never'}"
    )
    send_notice(context.bot, update.message.chat.id, key, rec)
    raspan_save()


def checkgovil(update, context):
    last_raspan(update, context)


def testbot(update, context):
    update.message.reply_text(
        "Bot running",
        reply_markup=get_main_keyboard()
    )


# ---------------- MAIN ----------------
def main():
    updater = Updater(
        TOKEN,
        use_context=True
    )

    dp = updater.dispatcher

    commands = [
        ("start", start),
        ("startbot", startbot),
        ("checkgovil", checkgovil),
        ("testbot", testbot),
        ("archive", cmd_archive),
        ("notice", cmd_notice),
        ("cancel", cmd_cancel),
        ("restore", cmd_restore),
        ("auto", cmd_auto),
        ("check", cmd_check),
        ("alerts_on", cmd_alerts_on),
        ("alerts_off", cmd_alerts_off),
        ("myid", cmd_myid),
        ("reparse", cmd_reparse),
    ]

    for name, func in commands:
        dp.add_handler(
            CommandHandler(
                name,
                func,
                run_async=True
            )
        )

    dp.add_handler(
        MessageHandler(
            Filters.text & ~Filters.command,
            handle_weather_button,
            run_async=True
        )
    )

    try:
        migrate_docx_text_order()
        migrate_cancellation_notices()
    except Exception as e:
        print("migration error:", e)

    # фоновая проверка почты Raspan
    updater.job_queue.run_repeating(
        raspan_background_job,
        interval=RASPAN_CHECK_MINUTES * 60,
        first=20
    )

    updater.start_polling()

    print("BOT STARTED")

    updater.idle()


if __name__ == "__main__":
    main()
