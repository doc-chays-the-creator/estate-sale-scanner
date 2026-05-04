# Estate Sale Scanner

A Python script that scrapes **EstateSales.net** and **EstateSales.org** for active estate sales in your metro area, filters by distance from your home zip code, and emails you a daily digest sorted by buying opportunity — last-day liquidation sales first, then Day 2 discounts, then Day 1 full-price, then tomorrow's openers.

Runs automatically on a schedule via Windows Task Scheduler.

---

## What it does

- Scrapes both major estate sale listing sites using Playwright (handles JavaScript rendering)
- Filters out online-only / auction listings — only physical walkthrough sales
- Deduplicates listings that appear on both sites
- Computes driving distance from your home zip and drops sales beyond `MAX_MILES`
- Sorts results by urgency: liquidation day → Day 2 → Day 1 → opening tomorrow
- Tags listings that mention high-value keywords (tools, jewelry, vinyl, cameras, etc.)
- Sends an HTML email digest via Gmail

---

## Requirements

- Windows 10 or 11
- Python 3.10+
- A Gmail account with an App Password enabled

---

## Setup

### 1. Install Python dependencies

```
pip install -r requirements.txt
```

### 2. Install the Playwright browser

```
python -m playwright install chromium
```

This downloads Chromium (~150 MB). It only needs to be done once.

### 3. Create a Gmail App Password

The scanner sends email through Gmail using an **App Password** — a 16-character code that works even with two-factor authentication enabled. Your regular Gmail password will not work here.

Steps:
1. Go to your Google Account → **Security**
2. Make sure **2-Step Verification** is turned on (required)
3. Search for **App passwords** in the search bar at the top
4. Click **App passwords**, then **Create**
5. Give it a name (e.g. "Estate Sale Scanner") and click **Create**
6. Copy the 16-character password shown — you will only see it once

### 4. Configure scanner.py

Open `scanner.py` and edit the block at the top of the file:

```python
FROM_EMAIL         = "your_gmail@gmail.com"      # Gmail address to send FROM
TO_EMAIL           = "recipient@example.com"     # Address to receive the digest
GMAIL_APP_PASSWORD = "xxxx xxxx xxxx xxxx"       # Your 16-char App Password

HOME_ZIP           = "00000"    # Your home zip code
MAX_MILES          = 35         # Drop sales farther than this

CITY_LABEL         = "My City"  # Label used in the email subject and header

ESTATESALES_NET_URL = "https://www.estatesales.net/TX/Dallas"
ESTATESALES_ORG_URL = "https://estatesales.org/estate-sales/tx/dallas-fort-worth"
```

#### Finding your city URLs

**EstateSales.net** — browse to your region and copy the URL:
- Format: `https://www.estatesales.net/STATE/City`
- Examples: `https://www.estatesales.net/WA/Seattle`, `https://www.estatesales.net/IL/Chicago`

**EstateSales.org** — browse to your region and copy the URL:
- Format: `https://estatesales.org/estate-sales/state/city-metro`
- Examples: `https://estatesales.org/estate-sales/wa/seattle`, `https://estatesales.org/estate-sales/il/chicago-metro`

### 5. Run it manually to test

```
python scanner.py
```

You should see log output in the terminal and receive an email. If no sales appear, check the log — EstateSales.net and EstateSales.org occasionally change their HTML selectors, which can break scraping.

---

## Scheduling with Windows Task Scheduler

### Prepare run_scanner.bat

Open `run_scanner.bat` and set the two paths at the top:

```bat
set SCANNER_DIR=C:\PATH\TO\estate-sale-scanner
set PYTHON_EXE=C:\PATH\TO\python.exe
```

To find your Python path:
```
where python
```

### Create the scheduled task

1. Open **Task Scheduler** (search in Start menu)
2. Click **Create Basic Task** in the right panel
3. Give it a name (e.g. "Estate Sale Scanner") and click **Next**
4. Choose **Daily**, click **Next**
5. Set your preferred run time (e.g. 7:30 AM), click **Next**
6. Choose **Start a program**, click **Next**
7. In **Program/script**, enter the full path to `run_scanner.bat`
8. Leave **Add arguments** blank, click **Next**, then **Finish**

### Critical Task Scheduler settings (Playwright won't work without these)

After creating the task, right-click it → **Properties**:

- **General tab:**
  - Select **"Run only when user is logged on"** — do NOT use "run whether user is logged on or not"
  - Uncheck **"Run with highest privileges"** unless you have a specific reason
  - Set **"Configure for: Windows 10"** (or your Windows version)

- **Conditions tab:**
  - Check **"Start only if the following network connection is available"** → Any connection

Test it by right-clicking the task → **Run**. Check `%USERPROFILE%\scanner-logs\` for the run log.

---

## Adding your own keywords

Edit the `HIGH_VALUE_KEYWORDS` list near the top of `scanner.py`. Any listing whose title contains one of these strings will be tagged in the email with a gold badge. The sort order is not affected — keywords only add visual tags.

---

## Troubleshooting

**No email received:** Check `~/scanner.log` for errors. Common causes: wrong App Password, 2FA not enabled on the Gmail account, or the FROM_EMAIL not matching the account used to generate the password.

**"0 active sales" but sales exist on the website:** The site may have changed its HTML structure. Open the site in your browser, inspect the listing cards with DevTools, and update the CSS selectors in `scrape_estatesales_net()` or `scrape_estatesales_org()`.

**Playwright timeout errors:** The sites are JS-heavy. If you're on a slow connection, increase `timeout_ms` in the `_get_soup()` calls.

**Task Scheduler runs but no email:** Confirm the task is set to "Run only when user is logged on" — Playwright requires a desktop session to launch a browser.
