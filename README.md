# AliExpress Order Tracker

A Python script that reads your Gmail inbox and extracts AliExpress order tracking information from the last 30 days, printing a consolidated table of undelivered items.

## What it does

- Connects to Gmail via the Google API (read-only)
- Searches for emails from AliExpress in the last 30 days
- Parses each email to extract: order ID, item name, tracking number, and current status
- Consolidates duplicate emails for the same order/package into a single record
- Filters out delivered items and promotional emails
- Prints a clean table of all in-progress orders

Sample output:
```
================================================================================
UNDELIVERED ALIEXPRESS ITEMS (Last 30 Days)
================================================================================
| Order date       | Order Id         | Item                              | Status           | Last update      | Package number  |
|------------------|------------------|-----------------------------------|------------------|------------------|-----------------|
| 01/06/2026 10:00 | 12345678901234   | USB-C Charging Cable 2m Fast ...  | In Transit       | 05/06/2026 08:30 | LX123456789CN   |
```

## Requirements

- Python 3.8+
- A Google Cloud project with the Gmail API enabled
- OAuth 2.0 credentials (Desktop app type)

### Python dependencies

```
pip install google-auth google-auth-oauthlib google-auth-httplib2 google-api-python-client beautifulsoup4 tabulate
```

## Setup

### 1. Create Google Cloud credentials

1. Go to the [Google Cloud Console](https://console.cloud.google.com/)
2. Create a new project (or use an existing one)
3. Enable the **Gmail API** for the project
4. Go to **APIs & Services → Credentials → Create Credentials → OAuth client ID**
5. Choose **Desktop app** as the application type
6. Download the JSON file and save it as `credentials.json` in the project folder

Use `credentials.json.example` as a reference for the expected format.

### 2. First run — authorize access

On the first run, a browser window will open asking you to log in with your Google account and grant read-only Gmail access. After authorizing, a `token.json` file is created automatically and reused on future runs.

## Usage

**Windows:**
```
run.bat
```

**Command line:**
```
python aliexpress_parser.py
```

Detailed logs are written to `aliexpress_parser.log` in the same directory.

## Files

| File | Description |
|------|-------------|
| `aliexpress_parser.py` | Main script |
| `run.bat` | Windows convenience launcher |
| `credentials.json` | Your Google OAuth credentials (**not committed**) |
| `credentials.json.example` | Template showing the expected credentials format |
| `token.json` | Auto-generated OAuth token after first login (**not committed**) |
| `aliexpress_parser.log` | Debug log from the last run (**not committed**) |

## Security notes

- `credentials.json` and `token.json` are excluded from version control via `.gitignore` — never commit them
- The script requests only `gmail.readonly` scope — it cannot send, delete, or modify emails
- To revoke access at any time, visit [Google Account Permissions](https://myaccount.google.com/permissions) and remove the app
