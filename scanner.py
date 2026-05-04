#!/usr/bin/env python3
"""
Estate Sale Scanner
Scrapes EstateSales.net and EstateSales.org for active sales in your metro area.
Sends a morning email digest sorted by opportunity (last-day liquidation first,
then Day 2, then Day 1 — plus tomorrow's openers at the bottom).
"""

import smtplib
import ssl
import time
import re
import logging
import math
import os
import urllib.parse
import difflib
import requests
from bs4 import BeautifulSoup
import pgeocode
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import datetime, date, timedelta
from dataclasses import dataclass, field
from typing import Optional

try:
    from playwright.sync_api import sync_playwright
    PLAYWRIGHT_AVAILABLE = True
except ImportError:
    PLAYWRIGHT_AVAILABLE = False
    _PLAYWRIGHT_ERR = (
        "Playwright not installed. Run:\n"
        "  python -m pip install playwright\n"
        "  python -m playwright install chromium"
    )

# ── Config — edit these ────────────────────────────────────────────────────────
FROM_EMAIL         = "your_gmail@gmail.com"      # Gmail address to send FROM
TO_EMAIL           = "recipient@example.com"     # Address to receive the digest
GMAIL_APP_PASSWORD = "xxxx xxxx xxxx xxxx"       # Gmail App Password (see README)

HOME_ZIP           = "00000"    # Your home zip code — distance measured from here
MAX_MILES          = 35         # Drop sales farther than this

# Label used in the email subject and header (e.g. "Seattle", "DFW", "Chicago")
CITY_LABEL         = "My City"

# Target region scrape URLs — update for your metro area.
# EstateSales.net format:  https://www.estatesales.net/STATE/City
# EstateSales.org format:  https://estatesales.org/estate-sales/state/city-metro
ESTATESALES_NET_URL = "https://www.estatesales.net/TX/Dallas"
ESTATESALES_ORG_URL = "https://estatesales.org/estate-sales/tx/dallas-fort-worth"

# Log file — defaults to your home directory; change if you prefer elsewhere
LOG_FILE = os.path.join(os.path.expanduser("~"), "scanner.log")

# ── Keywords that signal high-value inventory ──────────────────────────────────
HIGH_VALUE_KEYWORDS = [
    # Tools
    "tools", "power tools", "dewalt", "milwaukee", "makita",
    "craftsman", "snap-on", "hand tools", "workshop", "garage",
    # Jewelry / precious metals
    "jewelry", "sterling", "silver", "gold", "diamonds", "watches", "coins",
    # Furniture
    "mid-century", "mcm", "eames", "herman miller", "knoll",
    "teak", "danish", "industrial", "antique furniture",
    # Vinyl / audio
    "vinyl", "records", "lp", "turntable", "marantz", "pioneer",
    "sansui", "kenwood", "mcintosh", "receiver", "amplifier", "hi-fi",
    # Cameras
    "camera", "leica", "nikon", "canon", "hasselblad", "film camera",
    # Clothing
    "levi", "denim", "western", "boots", "cowboy", "wrangler", "carhartt",
    # General
    "antique", "vintage", "collectible", "art", "paintings",
]

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/122.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

# ── Logging ────────────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%H:%M:%S",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler(LOG_FILE, encoding="utf-8"),
    ],
)
log = logging.getLogger(__name__)


# ── Data model ─────────────────────────────────────────────────────────────────
@dataclass
class Sale:
    name: str
    company: str
    address: str
    city: str
    dates: str
    start_date: Optional[date]
    end_date: Optional[date]
    description: str
    url: str
    source: str
    keywords_found: list = field(default_factory=list)
    distance_miles: Optional[float] = field(default=None)

    @property
    def sale_day(self) -> Optional[int]:
        if not self.start_date or not self.end_date:
            return None
        today = date.today()
        if today < self.start_date or today > self.end_date:
            return None
        return (today - self.start_date).days + 1

    @property
    def total_days(self) -> Optional[int]:
        if not self.start_date or not self.end_date:
            return None
        return (self.end_date - self.start_date).days + 1

    @property
    def discount(self) -> str:
        if self.sale_day is None or self.total_days is None:
            return "Unknown"
        if self.sale_day == 1 and self.total_days == 1:
            return "One-day sale — full price"
        if self.sale_day == 1:
            return "Full price (Day 1)"
        elif self.sale_day == 2:
            return "~25-50% off (Day 2)"
        elif self.sale_day >= 3:
            return "50-75% off — LIQUIDATION"
        return "Unknown"

    @property
    def priority(self) -> int:
        """Lower = higher priority in the email digest."""
        day = self.sale_day or 99
        if day >= 3:
            return 0  # Last day liquidation
        elif day == 2 and self.keywords_found:
            return 1
        elif day == 2:
            return 2
        elif day == 1 and self.keywords_found:
            return 3
        else:
            return 4


# ── Helpers ────────────────────────────────────────────────────────────────────
def parse_date_range(text: str):
    """
    Extract start/end dates from strings like:
    'Apr 3 - Apr 5', 'April 3-5, 2026', '4/3/2026 - 4/5/2026'
    Returns (start_date, end_date) or (None, None).
    """
    if not text:
        return None, None

    today = date.today()
    year = today.year

    text = text.replace("–", "-").replace("—", "-")

    formats_single = [
        "%B %d %Y", "%b %d %Y", "%B %d, %Y", "%b %d, %Y", "%m/%d/%Y",
    ]

    m = re.search(
        r"([A-Za-z]+ \d{1,2})\s*-\s*([A-Za-z]+ \d{1,2}),?\s*(\d{4})?", text,
    )
    if m:
        yr = m.group(3) or str(year)
        for fmt in ["%B %d %Y", "%b %d %Y"]:
            try:
                start = datetime.strptime(f"{m.group(1)} {yr}", fmt).date()
                end   = datetime.strptime(f"{m.group(2)} {yr}", fmt).date()
                return start, end
            except ValueError:
                pass

    m = re.search(r"([A-Za-z]+)\s+(\d{1,2})-(\d{1,2}),?\s*(\d{4})?", text)
    if m:
        yr = m.group(4) or str(year)
        for fmt in ["%B %d %Y", "%b %d %Y"]:
            try:
                start = datetime.strptime(f"{m.group(1)} {m.group(2)} {yr}", fmt).date()
                end   = datetime.strptime(f"{m.group(1)} {m.group(3)} {yr}", fmt).date()
                return start, end
            except ValueError:
                pass

    m = re.search(r"(\d{1,2}/\d{1,2}/\d{4})\s*-\s*(\d{1,2}/\d{1,2}/\d{4})", text)
    if m:
        try:
            start = datetime.strptime(m.group(1), "%m/%d/%Y").date()
            end   = datetime.strptime(m.group(2), "%m/%d/%Y").date()
            return start, end
        except ValueError:
            pass

    m = re.match(r"^([A-Za-z]{3,})\s+([\d,\s]+)$", text.strip())
    if m:
        month_str = m.group(1)
        days = [int(d) for d in re.findall(r"\d+", m.group(2)) if 1 <= int(d) <= 31]
        if days:
            for fmt in ["%B %d %Y", "%b %d %Y"]:
                try:
                    start = datetime.strptime(f"{month_str} {days[0]} {year}", fmt).date()
                    end   = datetime.strptime(f"{month_str} {days[-1]} {year}", fmt).date()
                    return start, end
                except ValueError:
                    pass

    m = re.search(
        r"(end|start)[^\n]*?([A-Za-z]{3,})\s+(\d{1,2})(?:,\s*(\d{4}))?",
        text, re.IGNORECASE,
    )
    if m:
        action    = m.group(1).lower()
        month_str = m.group(2)
        day_num   = m.group(3)
        yr        = m.group(4) or str(year)
        for fmt in ["%B %d %Y", "%b %d %Y"]:
            try:
                d = datetime.strptime(f"{month_str} {day_num} {yr}", fmt).date()
                if "end" in action:
                    return date.today(), d
                else:
                    return d, d
            except ValueError:
                pass

    if re.search(r"close in\s+\d+h", text, re.IGNORECASE):
        today_d = date.today()
        return today_d, today_d

    for fmt in formats_single:
        try:
            d = datetime.strptime(text.strip(), fmt).date()
            return d, d
        except ValueError:
            pass

    return None, None


def find_keywords(text: str) -> list:
    text_lower = text.lower()
    return [kw for kw in HIGH_VALUE_KEYWORDS if kw in text_lower]


# ── Online-only filter ─────────────────────────────────────────────────────────
_ONLINE_PHRASES = [
    "online auction", "online only", "online-only",
    "internet auction", "bidding starts to close",
    "starts to close in", "close in ", "live auction",
]


def is_online_only(sale: Sale) -> bool:
    """Return True if the sale is online-only (not a physical walkthrough)."""
    text = (sale.name + " " + sale.dates + " " + sale.description).lower()
    if any(phrase in text for phrase in _ONLINE_PHRASES):
        return True
    if sale.name.lower().strip().startswith("online"):
        return True
    return False


# ── Distance filter ────────────────────────────────────────────────────────────
_geo      = pgeocode.Nominatim("us")
_home     = _geo.query_postal_code(HOME_ZIP)
_home_lat = float(_home.latitude)
_home_lon = float(_home.longitude)


def _haversine_miles(lat1, lon1, lat2, lon2) -> float:
    R = 3958.8
    lat1, lon1, lat2, lon2 = map(math.radians, [lat1, lon1, lat2, lon2])
    dlat = lat2 - lat1
    dlon = lon2 - lon1
    a = math.sin(dlat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(dlon / 2) ** 2
    return R * 2 * math.asin(math.sqrt(a))


def compute_distance(sale) -> float:
    """Compute distance in miles from HOME_ZIP, store on sale.distance_miles.
    Returns 0.0 if zip can't be resolved (sale is kept)."""
    m = re.search(r"\b(\d{5})\b", sale.address)
    if not m:
        sale.distance_miles = 0.0
        return 0.0
    result = _geo.query_postal_code(m.group(1))
    try:
        lat = float(result.latitude)
        lon = float(result.longitude)
    except (ValueError, TypeError):
        sale.distance_miles = 0.0
        return 0.0
    miles = _haversine_miles(_home_lat, _home_lon, lat, lon)
    sale.distance_miles = miles
    return miles


# ── Scrapers ───────────────────────────────────────────────────────────────────
def _get_soup(page, url: str, wait_selector: str = None, timeout_ms: int = 30000):
    """Navigate to url with Playwright, wait for JS to render, return BeautifulSoup."""
    page.goto(url, wait_until="networkidle", timeout=timeout_ms)
    if wait_selector:
        try:
            page.wait_for_selector(wait_selector, timeout=10000)
        except Exception:
            pass
    return BeautifulSoup(page.content(), "html.parser")


def scrape_estatesales_net(page) -> list:
    """Scrape EstateSales.net regional listing page for active sales."""
    sales = []
    seen_urls = set()

    try:
        soup  = _get_soup(page, ESTATESALES_NET_URL, wait_selector=".sale-row")
        cards = soup.select(".sale-row")
        log.debug(f"estatesales.net: {len(cards)} cards")

        for card in cards:
            try:
                href = card.get("href", "").strip()
                if href and not href.startswith("http"):
                    href = "https://www.estatesales.net" + href
                if not href or href in seen_urls:
                    continue
                seen_urls.add(href)

                title_el = card.select_one("h3")
                name = title_el.get_text(strip=True) if title_el else "Estate Sale"

                company_el = card.select_one(".sale-row__listed-by")
                if company_el:
                    label = company_el.select_one(".sale-row__listed-by__label")
                    if label:
                        label.decompose()
                    company = company_el.get_text(" ", strip=True).lstrip("by").strip()
                else:
                    company = "Unknown"

                addr_el  = card.select_one(".sale-row__address")
                address  = addr_el.get_text(" ", strip=True) if addr_el else ""

                dates_container = card.select_one(".sale-row__all-dates")
                dates_str = dates_container.get_text(" ", strip=True) if dates_container else ""

                start_date, end_date = parse_date_range(dates_str)
                keywords = find_keywords(name)

                sale = Sale(
                    name=name, company=company, address=address, city=CITY_LABEL,
                    dates=dates_str, start_date=start_date, end_date=end_date,
                    description="", url=href, source="EstateSales.net",
                    keywords_found=keywords,
                )

                tomorrow = date.today() + timedelta(days=1)
                if sale.sale_day is not None or sale.start_date == tomorrow:
                    sales.append(sale)

            except Exception as e:
                log.debug(f"Card parse error (estatesales.net): {e}")

    except Exception as e:
        log.warning(f"estatesales.net failed: {e}")

    log.info(f"EstateSales.net: found {len(sales)} active/upcoming sales")
    return sales


def scrape_estatesales_org(page) -> list:
    """Scrape EstateSales.org regional listing page for active sales."""
    sales = []
    seen_urls = set()

    try:
        soup         = _get_soup(page, ESTATESALES_ORG_URL, wait_selector=".listing-grid .card")
        listing_grid = soup.select_one(".listing-grid")
        cards        = listing_grid.find_all(class_="card") if listing_grid else []
        log.debug(f"estatesales.org: {len(cards)} cards")

        for card in cards:
            try:
                title_el = card.select_one(".card__title a")
                name = title_el.get_text(strip=True) if title_el else "Estate Sale"

                link_el = card.select_one(".card__title a, .card__image")
                href    = (link_el.get("href", "") if link_el else "").strip()
                if href and not href.startswith("http"):
                    href = "https://estatesales.org" + href
                if not href or href in seen_urls:
                    continue
                seen_urls.add(href)

                company_el = card.select_one(".card__publisher span")
                company    = company_el.get_text(strip=True) if company_el else "Unknown"

                addr_el = card.select_one(".card__location a")
                address = addr_el.get_text(strip=True) if addr_el else ""

                date_el   = card.select_one(".card__dates")
                dates_str = date_el.get_text(" ", strip=True) if date_el else ""

                start_date, end_date = parse_date_range(dates_str)
                keywords = find_keywords(name)

                sale = Sale(
                    name=name, company=company, address=address, city=CITY_LABEL,
                    dates=dates_str, start_date=start_date, end_date=end_date,
                    description="", url=href, source="EstateSales.org",
                    keywords_found=keywords,
                )

                tomorrow = date.today() + timedelta(days=1)
                if sale.sale_day is not None or sale.start_date == tomorrow:
                    sales.append(sale)

            except Exception as e:
                log.debug(f"Card parse error (estatesales.org): {e}")

    except Exception as e:
        log.warning(f"estatesales.org failed: {e}")

    log.info(f"EstateSales.org: found {len(sales)} active/upcoming sales")
    return sales


# ── Email builder ──────────────────────────────────────────────────────────────
def sale_block_html(sale: Sale, is_tomorrow: bool = False) -> str:
    if sale.keywords_found:
        tags = " ".join(
            f'<span style="background:#C9A957;color:#1F3D0C;padding:2px 8px;'
            f'border-radius:3px;font-size:11px;font-weight:600;letter-spacing:.2px;">'
            f'{kw}</span>'
            for kw in sale.keywords_found[:10]
        )
        keyword_html = f'<p style="margin:8px 0 4px;">{tags}</p>'
    else:
        keyword_html = ""

    desc_html = (
        f'<p style="margin:6px 0;color:#4a4a4a;font-size:13px;font-style:italic;">'
        f'{sale.description}</p>'
        if sale.description else ""
    )

    if is_tomorrow:
        badge_bg   = "#1F3D0C"
        badge_text = f"OPENS TOMORROW &nbsp;|&nbsp; {sale.dates}"
    elif (sale.sale_day or 0) >= 3:
        badge_bg   = "#B22222"
        badge_text = f"DAY {sale.sale_day} OF {sale.total_days} &nbsp;|&nbsp; {sale.discount}"
    elif sale.sale_day == 2:
        badge_bg   = "#C8590A"
        badge_text = f"DAY {sale.sale_day} OF {sale.total_days} &nbsp;|&nbsp; {sale.discount}"
    else:
        badge_bg   = "#1A1A1A"
        badge_text = f"DAY {sale.sale_day} OF {sale.total_days} &nbsp;|&nbsp; {sale.discount}"

    dist_str = f"{sale.distance_miles:.1f} mi away" if sale.distance_miles is not None else ""
    maps_url = "https://www.google.com/maps/search/?api=1&query=" + urllib.parse.quote(sale.address)

    return f"""
<div style="border:1px solid #D4C89A;border-left:4px solid {badge_bg};border-radius:4px;
            padding:14px 16px;margin-bottom:10px;background:#FBF5E6;">
  <div style="margin-bottom:8px;display:flex;align-items:center;flex-wrap:wrap;gap:6px;">
    <span style="background:{badge_bg};color:#C9A957;padding:3px 10px;border-radius:3px;
                 font-size:11px;font-weight:700;letter-spacing:.6px;text-transform:uppercase;">
      {badge_text}
    </span>
    {f'<span style="background:#EDE3C8;color:#1F3D0C;padding:2px 8px;border-radius:3px;font-size:11px;font-weight:600;">{dist_str}</span>' if dist_str else ""}
    <span style="color:#9a8a6a;font-size:11px;">{sale.source}</span>
  </div>
  <h3 style="margin:4px 0 6px;font-size:15px;line-height:1.3;">
    <a href="{sale.url}" style="color:#1F3D0C;text-decoration:none;font-weight:700;">{sale.name}</a>
  </h3>
  <p style="margin:3px 0;font-size:13px;color:#3a3a3a;">
    <span style="color:#9a8a6a;font-size:11px;text-transform:uppercase;letter-spacing:.4px;">Company</span><br>
    {sale.company}
  </p>
  <p style="margin:6px 0 3px;font-size:13px;color:#3a3a3a;">
    <span style="color:#9a8a6a;font-size:11px;text-transform:uppercase;letter-spacing:.4px;">Address</span><br>
    <a href="{maps_url}" style="color:#1F3D0C;text-decoration:underline;">{sale.address}</a>
  </p>
  {keyword_html}
  {desc_html}
  <div style="margin-top:10px;padding-top:8px;border-top:1px solid #D4C89A;">
    <a href="{sale.url}"
       style="background:#1F3D0C;color:#C9A957;padding:5px 14px;border-radius:3px;
              font-size:12px;font-weight:700;text-decoration:none;letter-spacing:.3px;
              display:inline-block;">
      VIEW LISTING
    </a>
    &nbsp;
    <a href="{maps_url}"
       style="background:#EDE3C8;color:#1F3D0C;padding:5px 14px;border-radius:3px;
              font-size:12px;font-weight:700;text-decoration:none;letter-spacing:.3px;
              display:inline-block;">
      OPEN IN MAPS
    </a>
  </div>
</div>
"""


def build_email_html(sales: list, tomorrow_sales: list = None) -> str:
    today_str     = datetime.today().strftime("%A, %B %d, %Y").replace(" 0", " ")
    tomorrow_sales = tomorrow_sales or []

    if not sales and not tomorrow_sales:
        return f"""
<html>
<body style="font-family:Georgia,serif;max-width:660px;margin:0 auto;padding:20px;
             background:#F0E8D0;color:#1A1A1A;">
  <div style="background:#1F3D0C;padding:20px 24px;border-radius:4px;margin-bottom:20px;">
    <h1 style="margin:4px 0 0;font-size:22px;color:#FBF5E6;font-weight:400;letter-spacing:.5px;">
      {CITY_LABEL} Estate Sale Digest
    </h1>
    <p style="margin:6px 0 0;font-size:12px;color:#9aba85;">{today_str}</p>
  </div>
  <p style="color:#5a4a2a;font-size:14px;">No active sales found today. Check back tomorrow.</p>
</body></html>"""

    liquidation = [s for s in sales if (s.sale_day or 0) >= 3]
    day_two     = [s for s in sales if s.sale_day == 2]
    day_one     = [s for s in sales if s.sale_day == 1]

    def section(heading: str, accent: str, blocks_html: str, count: int) -> str:
        return f"""
<div style="margin-top:28px;">
  <div style="border-left:4px solid {accent};padding-left:12px;margin-bottom:14px;">
    <h2 style="margin:0;font-size:14px;font-weight:700;letter-spacing:1.2px;
               text-transform:uppercase;color:{accent};">
      {heading}
    </h2>
    <p style="margin:2px 0 0;font-size:11px;color:#9a8a6a;">{count} sale{"s" if count != 1 else ""}</p>
  </div>
  {blocks_html}
</div>"""

    sections = []

    if liquidation:
        sections.append(section(
            "Last Day - Liquidation", "#B22222",
            "".join(sale_block_html(s) for s in liquidation), len(liquidation),
        ))
    if day_two:
        sections.append(section(
            "Day 2 - Discounts Active", "#C8590A",
            "".join(sale_block_html(s) for s in day_two), len(day_two),
        ))
    if day_one:
        sections.append(section(
            "Day 1 - Full Price", "#1A1A1A",
            "".join(sale_block_html(s) for s in day_one), len(day_one),
        ))
    if tomorrow_sales:
        sections.append(section(
            "Opening Tomorrow - Plan Your Trip", "#1F3D0C",
            "".join(sale_block_html(s, is_tomorrow=True) for s in tomorrow_sales),
            len(tomorrow_sales),
        ))

    body        = "\n".join(sections)
    total_count = len(sales)
    tomorrow_note = (
        f" &nbsp;<span style='color:#9aba85;'>+{len(tomorrow_sales)} opening tomorrow</span>"
        if tomorrow_sales else ""
    )

    return f"""
<html>
<body style="font-family:Georgia,serif;max-width:660px;margin:0 auto;padding:20px;
             background:#F0E8D0;color:#1A1A1A;">

  <div style="background:#1F3D0C;padding:20px 24px;border-radius:4px;margin-bottom:8px;">
    <h1 style="margin:6px 0 0;font-size:24px;color:#FBF5E6;font-weight:400;letter-spacing:.5px;">
      {CITY_LABEL} Estate Sale Digest
    </h1>
    <p style="margin:8px 0 0;font-size:12px;color:#9aba85;letter-spacing:.3px;">
      {today_str}
    </p>
  </div>

  <div style="background:#EDE3C8;border:1px solid #D4C89A;border-radius:4px;
              padding:8px 16px;margin-bottom:4px;font-size:12px;color:#5a4a2a;
              letter-spacing:.3px;">
    <strong style="color:#1F3D0C;">{total_count} active sale{"s" if total_count != 1 else ""} today</strong>
    {tomorrow_note}
  </div>

  {body}

  <div style="margin-top:32px;padding-top:16px;border-top:2px solid #C9A957;
              text-align:center;">
    <p style="margin:4px 0 0;font-size:10px;color:#b0a080;">Daily {CITY_LABEL} Sale Scanner</p>
  </div>

</body>
</html>"""


# ── Email sender ───────────────────────────────────────────────────────────────
def send_email(html_body: str, sale_count: int, tomorrow_count: int = 0):
    today_str     = datetime.today().strftime("%b %d, %Y")
    tomorrow_note = f", {tomorrow_count} tomorrow" if tomorrow_count else ""

    msg = MIMEMultipart("alternative")
    msg["Subject"] = f"{CITY_LABEL} Estate Sales - {today_str} ({sale_count} active{tomorrow_note})"
    msg["From"]    = FROM_EMAIL
    msg["To"]      = TO_EMAIL
    msg.attach(MIMEText(html_body, "html"))

    context = ssl.create_default_context()
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, context=context) as server:
        server.login(FROM_EMAIL, GMAIL_APP_PASSWORD)
        server.sendmail(FROM_EMAIL, TO_EMAIL, msg.as_string())

    log.info(f"Email sent to {TO_EMAIL}")


# ── Main ───────────────────────────────────────────────────────────────────────
def main():
    import sys
    if not sys.stdin.isatty():
        # When launched by Task Scheduler there is no terminal; wait for network
        log.info("Scheduled run detected — waiting 90s for system to initialize...")
        time.sleep(90)

    log.info(f"Starting {CITY_LABEL} estate sale scan...")

    if not PLAYWRIGHT_AVAILABLE:
        log.error(_PLAYWRIGHT_ERR)
        return

    all_sales = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(user_agent=HEADERS["User-Agent"], locale="en-US")
        page    = context.new_page()
        try:
            all_sales += scrape_estatesales_net(page)
            all_sales += scrape_estatesales_org(page)
        finally:
            browser.close()

    # Filter online-only listings
    before_online = len(all_sales)
    all_sales = [s for s in all_sales if not is_online_only(s)]
    dropped   = before_online - len(all_sales)
    if dropped:
        log.info(f"Online filter: dropped {dropped} online-only/auction listings")

    # Deduplicate — prefer .net entries (have full street address)
    def _norm(name: str) -> str:
        return re.sub(r"\W+", "", name).lower()

    def _zip(sale) -> str:
        m = re.search(r"\b(\d{5})\b", sale.address)
        return m.group(1) if m else ""

    def _is_duplicate(norm_a: str, norm_b: str) -> bool:
        if not norm_a or not norm_b:
            return False
        shorter, longer = (norm_a, norm_b) if len(norm_a) <= len(norm_b) else (norm_b, norm_a)
        if len(shorter) >= 20 and longer.startswith(shorter):
            return True
        return difflib.SequenceMatcher(None, norm_a, norm_b).ratio() >= 0.82

    all_sales.sort(key=lambda s: 0 if s.source == "EstateSales.net" else 1)

    by_zip: dict[str, list] = {}
    for s in all_sales:
        by_zip.setdefault(_zip(s), []).append(s)

    unique_sales = []
    for zip_code, group in by_zip.items():
        kept = []
        for s in group:
            norm  = _norm(s.name)
            match = next((k for k in kept if _is_duplicate(_norm(k.name), norm)), None)
            if match is None:
                kept.append(s)
            else:
                if s.source == "EstateSales.net" and match.source != "EstateSales.net":
                    kept[kept.index(match)] = s
        unique_sales.extend(kept)

    log.info(f"Dedup: {len(all_sales)} → {len(unique_sales)} sales")

    for s in unique_sales:
        compute_distance(s)
    before        = len(unique_sales)
    unique_sales  = [s for s in unique_sales if (s.distance_miles or 0) <= MAX_MILES]
    log.info(f"Distance filter: {before - len(unique_sales)} sales dropped (>{MAX_MILES} miles from {HOME_ZIP})")

    tomorrow       = date.today() + timedelta(days=1)
    today_sales    = [s for s in unique_sales if s.sale_day is not None]
    tomorrow_sales = [s for s in unique_sales if s.sale_day is None and s.start_date == tomorrow]

    today_sales.sort(key=lambda s: (s.priority, s.name))
    tomorrow_sales.sort(key=lambda s: (s.distance_miles or 0, s.name))

    log.info(f"Today: {len(today_sales)} active | Tomorrow: {len(tomorrow_sales)} opening")
    for s in today_sales:
        log.info(f"  TODAY  [{s.sale_day}/{s.total_days}] {s.name} | {s.address}")
    for s in tomorrow_sales:
        log.info(f"  TMRW   [opens] {s.name} | {s.address}")

    html = build_email_html(today_sales, tomorrow_sales)
    send_email(html, len(today_sales), len(tomorrow_sales))
    log.info("Done.")


if __name__ == "__main__":
    main()
