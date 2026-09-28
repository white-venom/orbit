"""Selenium smoke tests for the Orbit dashboard.

They run against an already running Orbit (the local preview by default):
    ORBIT_E2E_URL       default http://127.0.0.1:5173
    ORBIT_E2E_USER      default admin
    ORBIT_E2E_PASSWORD  default orbit-admin-123 (demo only)
    ORBIT_E2E_HEADLESS  default 1; set 0 to watch the browser
    ORBIT_E2E_INSECURE  set 1 to accept the VM's internal HTTPS certificate (https://192.168.5.67:8443 on a
                        PC that doesn't trust the Orbit root CA yet). Read-only tests; they never sign out,
                        because signing out ends every session of that account (also the user's browser).
Chrome is driven by Selenium Manager, which fetches the matching chromedriver itself.
"""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

BASE_URL = os.environ.get("ORBIT_E2E_URL", "http://127.0.0.1:5173").rstrip("/")
USER = os.environ.get("ORBIT_E2E_USER", "admin")
PASSWORD = os.environ.get("ORBIT_E2E_PASSWORD", "orbit-admin-123")
HEADLESS = os.environ.get("ORBIT_E2E_HEADLESS", "1") != "0"
INSECURE = os.environ.get("ORBIT_E2E_INSECURE", "0") == "1"


@pytest.fixture(scope="session")
def driver() -> Iterator[webdriver.Chrome]:
    opts = webdriver.ChromeOptions()
    if HEADLESS:
        opts.add_argument("--headless=new")
    opts.add_argument("--window-size=1440,900")
    if INSECURE:
        opts.add_argument("--ignore-certificate-errors")
    opts.set_capability("goog:loggingPrefs", {"browser": "ALL"})
    d = webdriver.Chrome(options=opts)
    d.implicitly_wait(0)
    yield d
    d.quit()


def wait(d: webdriver.Chrome, timeout: float = 10) -> WebDriverWait:
    return WebDriverWait(d, timeout)


@pytest.fixture(scope="session")
def logged_in(driver: webdriver.Chrome) -> webdriver.Chrome:
    driver.get(BASE_URL + "/")
    user = wait(driver).until(EC.presence_of_element_located((By.CSS_SELECTOR, "input[autocomplete='username']")))
    user.send_keys(USER)
    driver.find_element(By.CSS_SELECTOR, "input[autocomplete='current-password']").send_keys(PASSWORD)
    driver.find_element(By.CSS_SELECTOR, "button[type='submit']").click()
    wait(driver).until(EC.presence_of_element_located((By.XPATH, "//h1[normalize-space()='Overview']")))
    return driver


def severe_console_errors(d: webdriver.Chrome) -> list[str]:
    return [e["message"] for e in d.get_log("browser") if e.get("level") == "SEVERE"]
