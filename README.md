# Axio Phase 3 Web Scraper

Standalone web scraping application with Streamlit UI.

## Features

- Manual website URL input
- HTTPX and Playwright hybrid scraping
- Robots.txt validation
- Dynamic content expansion
- Link discovery
- Redirect tracking
- HTML table extraction
- PDF text extraction support
- Multilingual content extraction
- Performance monitoring
- Visual scraping output

## Installation

python -m venv .venv

.\.venv\Scripts\python.exe -m pip install -r requirements.txt

.\.venv\Scripts\python.exe -m playwright install chromium

## Run

.\.venv\Scripts\python.exe -m streamlit run scraper_ui.py --server.address 127.0.0.1

## Current status

Development version V2.
Performance optimization and content completeness validation are pending.
