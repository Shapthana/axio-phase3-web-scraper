import streamlit as st
import subprocess
import sys
import json
import pandas as pd
from pathlib import Path

BASE = Path(__file__).resolve().parent

st.set_page_config(
    page_title="Axio Web Scraper",
    page_icon="🌐",
    layout="wide"
)

if "screen" not in st.session_state:
    st.session_state.screen = "input"

st.title("Axio Web Scraper")
st.caption("Standalone Phase 3 Research Engine")

if st.session_state.screen == "input":

    st.header("Website Input")

    url = st.text_input(
        "Website URL",
        placeholder="https://cbcfinance.lk/"
    )

    c1, c2 = st.columns(2)

    depth = c1.number_input(
        "Maximum depth", 0, 5, 2
    )

    pages = c2.number_input(
        "Maximum pages", 1, 100, 20
    )

    browser = st.checkbox(
        "Enable dynamic content expansion", True
    )

    external = st.checkbox(
        "Follow external links", False
    )

    if st.button("Start Scraping", type="primary"):

        if not url.startswith(("https://", "http://")):
            st.error("Enter a valid public website URL.")
        else:
            st.session_state.settings = {
                "url": url,
                "depth": depth,
                "pages": pages,
                "browser": browser,
                "external": external
            }

            st.session_state.screen = "output"
            st.session_state.running = True
            st.session_state.result = None
            st.rerun()

else:

    st.header("Scraping Output")

    settings = st.session_state.settings
    st.write("Website:", settings["url"])

    if st.button("Back to Website Input"):
        st.session_state.screen = "input"
        st.rerun()

    if st.session_state.get("running", False):

        script = BASE / "phase3_scraper_v2.py"

        if not script.exists():
            st.error("phase3_scraper_v2.py not found.")
            st.stop()

        inputs = "\n".join([
            settings["url"],
            str(settings["depth"]),
            str(settings["pages"]),
            "y" if settings["browser"] else "n",
            "y" if settings["external"] else "n"
        ]) + "\n"

        log_box = st.empty()
        progress = st.progress(0)
        status = st.empty()
        status.info("Scraping in progress...")

        logs = []
        completed = 0

        existing = {
            p: p.stat().st_mtime_ns
            for p in (BASE / "output").rglob(
                "scraping_details.json"
            )
        }

        process = subprocess.Popen(
            [sys.executable, "-u", str(script)],
            cwd=str(BASE),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env={
                **__import__("os").environ,
                "PYTHONIOENCODING": "utf-8"
            }
        )

        process.stdin.write(inputs)
        process.stdin.close()

        for line in process.stdout:
            logs.append(line.rstrip())

            if line.startswith(("OK ", "FAILED ")):
                completed += 1

            progress.progress(
                min(completed / settings["pages"], 1.0)
            )

            log_box.code("\n".join(logs[-25:]))

        process.wait()

        st.session_state.running = False
        st.session_state.logs = logs

        files = [
            p for p in (BASE / "output").rglob(
                "scraping_details.json"
            )
            if p not in existing
            or p.stat().st_mtime_ns != existing[p]
        ]

        if files and process.returncode == 0:
            latest = max(
                files,
                key=lambda p: p.stat().st_mtime_ns
            )

            st.session_state.result = json.loads(
                latest.read_text(encoding="utf-8-sig")
            )

            progress.progress(1.0)
            status.success("Scraping completed.")
        else:
            status.error("Scraping failed. Check logs.")

    result = st.session_state.get("result")

    if result:

        stats = result.get("statistics", {})
        records = result.get("pages", [])

        c1, c2, c3, c4 = st.columns(4)

        c1.metric("Pages Scraped", stats.get("scraped", 0))
        c2.metric("Errors", stats.get("errors", 0))
        c3.metric("Time (seconds)", stats.get("seconds", 0))
        c4.metric(
            "Memory (MiB)",
            stats.get("peak_process_tree_mib", "N/A")
        )

        c1, c2, c3 = st.columns(3)

        c1.metric("HTTPX Pages", stats.get("httpx_pages", 0))
        c2.metric("Browser Pages", stats.get("playwright_pages", 0))
        c3.metric("Redirects", stats.get("redirects", 0))

        tabs = st.tabs([
            "Extracted Content",
            "Scraped Pages",
            "Tables",
            "Images",
            "Discovered Links",
            "Dynamic Actions",
            "Redirects",
            "Errors",
            "Logs"
        ])

        with tabs[0]:

            search = st.text_input("Search extracted content")

            for i, page in enumerate(records):

                title = page.get("title") or page.get("final_url")
                content = page.get("full_text", "")

                if search.lower() not in content.lower():
                    continue

                with st.expander(
                    f"{i+1}. {title}",
                    expanded=(i == 0)
                ):
                    st.write(page.get("final_url"))
                    st.caption(
                        "Method: " + page.get("method", "")
                    )
                    st.text(content)

        with tabs[1]:

            st.dataframe(pd.DataFrame([
                {
                    "URL": p.get("final_url"),
                    "Title": p.get("title"),
                    "Method": p.get("method"),
                    "HTTP Status": p.get("http_status"),
                    "Depth": p.get("depth"),
                    "Seconds": p.get("seconds"),
                    "Characters": len(p.get("full_text", ""))
                }
                for p in records
            ]), use_container_width=True)

        with tabs[2]:

            for page in records:
                for table in page.get("tables", []):
                    st.subheader(page.get("title", "Table"))
                    st.dataframe(table)

        with tabs[3]:

            for page in records:
                for img in page.get("images", []):
                    st.write(img.get("alt") or "Image")
                    st.write(img.get("url"))

        with tabs[4]:

            links = {}

            for page in records:
                for link in page.get("links", []):
                    links[link.get("url")] = link

            st.write("Unique discovered URLs:", len(links))

            st.dataframe(
                pd.DataFrame(list(links.values())),
                use_container_width=True
            )

        with tabs[5]:

            for page in records:
                for action in page.get("actions", []):
                    st.write(page.get("final_url"), action)

        with tabs[6]:

            st.dataframe(
                pd.DataFrame(result.get("redirect_history", []))
            )

        with tabs[7]:

            st.dataframe(
                pd.DataFrame(result.get("errors", []))
            )

        with tabs[8]:

            st.code("\n".join(
                st.session_state.get("logs", [])
            ))

    elif not st.session_state.get("running"):
        st.code("\n".join(
            st.session_state.get("logs", [])
        ))

