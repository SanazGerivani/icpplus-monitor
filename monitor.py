"""
ICPPLUS appointment monitor for GitHub Actions.

Checks the ICPPLUS appointment flow and sends a Telegram alert when the
calendar step is detected. This is only a heuristic: finding a calendar
element does NOT prove that an appointment slot is actually available.

The script does not solve CAPTCHAs, read SMS codes, or submit bookings.
Those steps must always be completed manually by the user.
"""

import json
import os
import random
import time
from datetime import datetime, timezone

import requests
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait, Select
from selenium.webdriver.support import expected_conditions as EC
from selenium.common.exceptions import TimeoutException, WebDriverException


BASE_URL = "https://icp.administracionelectronica.gob.es/icpplustieb/citar"

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
PROFILES_FILE = os.path.join(DATA_DIR, "profiles.json")
STATUS_FILE = os.path.join(DATA_DIR, "status.json")

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

DEFAULT_SELECTORS = {
    "cookie_accept_xpath": "//button[contains(text(),'Aceptar')]",
    "province_select_id": "form",
    "province_submit_id": "btnAceptar",
    "no_cert_link_xpath": "//a[contains(text(),'sin certificado')]",
    "tramite_select_id": "tramiteGrupo[0]",
    "tramite_submit_id": "btnEntrar",
    "intermediate_continue_xpaths": ["//input[@id='btnEntrar']"],
    "calendar_indicator_id": "calendario",
}

DEFAULT_NO_SLOTS_PHRASES = [
    "no hay citas disponibles",
    "no existen citas disponibles",
    "en este momento no hay citas disponibles",
    "no hay horas disponibles",
]


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def human_delay(a: float = 0.4, b: float = 1.0) -> None:
    time.sleep(random.uniform(a, b))


def build_driver() -> webdriver.Chrome:
    options = Options()
    # Do not wait for every third-party resource; the appointment form can
    # become usable before analytics/images finish loading.
    options.page_load_strategy = "eager"
    options.add_argument("--headless=new")
    options.add_argument("--window-size=1920,1080")
    options.add_argument("--lang=es-ES")
    options.add_argument("--no-sandbox")
    options.add_argument("--disable-dev-shm-usage")
    options.add_argument("--disable-gpu")
    options.add_argument("--disable-extensions")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument(
        "user-agent=Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
    # Selenium Manager (bundled with Selenium 4.21.0) resolves a compatible
    # ChromeDriver. The workflow intentionally does not install a second driver.
    driver = webdriver.Chrome(options=options)
    driver.set_page_load_timeout(35)
    driver.set_script_timeout(30)
    return driver


def wait_and_click(driver, by, value, timeout=20):
    elem = WebDriverWait(driver, timeout).until(
        EC.element_to_be_clickable((by, value))
    )
    elem.click()
    return elem


def wait_for(driver, by, value, timeout=20):
    return WebDriverWait(driver, timeout).until(
        EC.presence_of_element_located((by, value))
    )


def diagnose_site_access(log) -> None:
    """Check GitHub runner network access independently of Chrome/Selenium."""
    log(f"Testing direct HTTPS access with requests: {BASE_URL}")
    try:
        response = requests.get(
            BASE_URL,
            timeout=(15, 25),
            allow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0 (compatible; ICPPLUSMonitor/1.0)"},
        )
        log(f"HTTP probe status: {response.status_code}")
        log(f"HTTP probe final URL: {response.url}")
        log(f"HTTP probe content-type: {response.headers.get('content-type', 'unknown')}")
        log(f"HTTP probe response bytes: {len(response.content)}")
        preview = " ".join(response.text[:500].split())
        log(f"HTTP probe body preview: {preview!r}")
    except requests.RequestException as exc:
        log(f"HTTP probe failed ({type(exc).__name__}): {exc!r}")


def check_appointments(driver, profile: dict, log) -> tuple[bool, str]:
    """
    Return (calendar_step_detected, current_url).
    A detected calendar is a possible availability signal, not confirmation
    that a bookable appointment slot exists.
    """
    sel = {**DEFAULT_SELECTORS, **(profile.get("selectors") or {})}
    no_slots_phrases = (
        profile.get("no_slots_phrases") or DEFAULT_NO_SLOTS_PHRASES
    )

    log(f"Opening ICPPLUS appointment page: {BASE_URL}")
    try:
        driver.get(BASE_URL)
    except TimeoutException:
        # With eager loading the page may still be usable despite a slow
        # remaining resource; continue and explicitly wait for the form.
        log("Page-load timeout; checking whether the province form is present...")

    log(f"Landing URL: {driver.current_url}")
    log(f"Landing page title: {driver.title}")
    human_delay(1, 2)

    try:
        wait_and_click(driver, By.XPATH, sel["cookie_accept_xpath"], timeout=5)
        human_delay()
    except TimeoutException:
        pass

    log(f"Selecting province '{profile['province']}'...")
    try:
        province_element = wait_for(
            driver, By.ID, sel["province_select_id"], timeout=25
        )
        province_select = Select(province_element)
        options = [option.text.strip() for option in province_select.options]
        log(f"Province dropdown found; {len(options)} options loaded.")
        log(f"Barcelona option present: {'Barcelona' in options}")
        province_select.select_by_visible_text(profile["province"])
        human_delay()
        wait_and_click(driver, By.ID, sel["province_submit_id"], timeout=20)
        human_delay(2, 4)
        log("Province selected and submitted successfully.")
    except Exception as exc:
        log(f"Province selection failed ({type(exc).__name__}): {exc!r}")
        log(f"Current URL: {driver.current_url}")
        try:
            log(f"Page title: {driver.title}")
            log(f"Page text preview: {driver.find_element(By.TAG_NAME, 'body').text[:1200]!r}")
            driver.save_screenshot("province-error.png")
            log("Saved diagnostic screenshot: province-error.png")
        except Exception as diagnostic_exc:
            log(f"Could not collect page diagnostics: {diagnostic_exc!r}")
        raise

    log("Choosing 'sin certificado digital'...")
    wait_and_click(driver, By.XPATH, sel["no_cert_link_xpath"])
    human_delay(2, 4)

    log(f"Selecting procedure '{profile['procedure_name']}'...")
    tramite_select = Select(wait_for(driver, By.ID, sel["tramite_select_id"]))
    tramite_select.select_by_visible_text(profile["procedure_name"])
    human_delay()
    wait_and_click(driver, By.ID, sel["tramite_submit_id"])
    human_delay(2, 4)

    for xpath in sel.get("intermediate_continue_xpaths", []):
        try:
            wait_and_click(driver, By.XPATH, xpath, timeout=8)
            human_delay(1, 2)
        except TimeoutException:
            continue

    page_text = driver.page_source.lower()
    for phrase in no_slots_phrases:
        if phrase.lower() in page_text:
            log(f"No-slots message found ('{phrase}').")
            return False, driver.current_url

    try:
        wait_for(driver, By.ID, sel["calendar_indicator_id"], timeout=8)
        log(
            "Calendar element detected. This may indicate the next step is "
            "available; manually verify whether actual slots can be selected."
        )
        return True, driver.current_url
    except TimeoutException:
        log("Calendar element not found; no possible availability detected.")
        return False, driver.current_url


def send_telegram(message: str) -> bool:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("Telegram is not configured; notification skipped.")
        return False

    api_url = (
        f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    )
    try:
        response = requests.post(
            api_url,
            json={
                "chat_id": TELEGRAM_CHAT_ID,
                "text": message,
                "disable_web_page_preview": True,
            },
            timeout=30,
        )
        response.raise_for_status()
        result = response.json()
        if not result.get("ok"):
            print(f"Telegram API returned an error: {result}")
            return False
        print("Telegram notification sent successfully.")
        return True
    except requests.RequestException as exc:
        print(f"Telegram send error: {exc}")
        return False


def load_profiles() -> list:
    with open(PROFILES_FILE, "r", encoding="utf-8") as file:
        return json.load(file)


def load_status() -> dict:
    if not os.path.exists(STATUS_FILE):
        return {"profiles": {}, "last_run": None}
    with open(STATUS_FILE, "r", encoding="utf-8") as file:
        return json.load(file)


def save_status(status: dict) -> None:
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(STATUS_FILE, "w", encoding="utf-8") as file:
        json.dump(status, file, indent=2, ensure_ascii=False)


def run_profile(profile: dict) -> dict:
    logs = []

    def log(message):
        timestamp = datetime.now(timezone.utc).strftime("%H:%M:%S")
        line = f"[{timestamp}] {message}"
        logs.append(line)
        print(f"[{profile['name']}] {line}")

    driver = None
    try:
        diagnose_site_access(log)
        driver = build_driver()
        possible, url = check_appointments(driver, profile, log)
        return {
            "name": profile["name"],
            "province": profile["province"],
            "procedure_name": profile["procedure_name"],
            "status": "available" if possible else "unavailable",
            "url": url,
            "last_check": now_utc(),
            "logs": logs[-15:],
        }
    except WebDriverException as exc:
        log(f"Browser/WebDriver error ({type(exc).__name__}): {str(exc) or repr(exc)}")
        return {
            "name": profile["name"],
            "province": profile["province"],
            "procedure_name": profile["procedure_name"],
            "status": "error",
            "url": None,
            "last_check": now_utc(),
            "logs": logs[-15:],
        }
    except Exception as exc:
        log(f"Unexpected error ({type(exc).__name__}): {exc!r}")
        return {
            "name": profile["name"],
            "province": profile["province"],
            "procedure_name": profile["procedure_name"],
            "status": "error",
            "url": None,
            "last_check": now_utc(),
            "logs": logs[-15:],
        }
    finally:
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass


def main():
    profiles = load_profiles()
    status = load_status()
    status.setdefault("profiles", {})

    if not profiles:
        print("No profiles configured in data/profiles.json.")
        status["last_run"] = now_utc()
        save_status(status)
        return

    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print(
            "WARNING: Telegram secrets are missing. "
            "The monitor can run, but alerts cannot be sent."
        )

    for profile in profiles:
        if not profile.get("enabled", True):
            print(f"Skipping disabled profile: {profile.get('name', profile['id'])}")
            continue

        print(f"=== Checking profile: {profile['name']} ===")
        previous = status["profiles"].get(profile["id"], {})
        previous_status = previous.get("status")
        result = run_profile(profile)
        status["profiles"][profile["id"]] = result

        # Send one alert when the monitor first detects a possible slot,
        # or when the status changes back to possible after being unavailable.
        if result["status"] == "available" and previous_status != "available":
            message = (
                "🔔 ICPPLUS: possible appointment availability\n\n"
                f"Profile: {result['name']}\n"
                f"Province: {result['province']}\n"
                f"Procedure: {result['procedure_name']}\n\n"
                f"Open ICPPLUS and manually verify the calendar:\n{result['url']}\n\n"
                "This is an automated indication only, not confirmation "
                "of a bookable slot. Complete any CAPTCHA, SMS verification, "
                "and booking steps yourself. No booking was submitted."
            )
            send_telegram(message)

        human_delay(1.5, 3)

    status["last_run"] = now_utc()
    save_status(status)

    print("\nMonitor run finished.")


if __name__ == "__main__":
    main()
