"""Quick cross-check of the main screens with Selenium + Chrome.

The full suite (flows, accessibility, screenshots) lives in ../e2e and runs with Playwright.
"""

from __future__ import annotations

import pytest
from conftest import BASE_URL, severe_console_errors, wait
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC

PAGES = [
    ("/", "Overview"),
    ("/devices", "Devices"),
    ("/pending", "Pending devices"),
    ("/rdp", "RDP sessions"),
    ("/security", "Security"),
    ("/logins", "Login history"),
    ("/lines", "Lines"),
    ("/firewalls", "Firewalls"),
    ("/networks", "Networks"),
    ("/usage", "Internet usage"),
    ("/admin/locations", "Locations"),
    ("/admin/staff", "Staff"),
    ("/admin/agent-updates", "Agent updates"),
    ("/admin/audit", "Audit log"),
    ("/settings", "Settings"),
]


@pytest.mark.parametrize(("path", "title"), PAGES)
def test_page_loads_without_errors(logged_in, path: str, title: str) -> None:
    d = logged_in
    d.get_log("browser")  # clear earlier entries
    d.get(BASE_URL + path)
    wait(d).until(EC.presence_of_element_located((By.XPATH, f"//h1[normalize-space()='{title}']")))
    # Data has loaded when no skeleton placeholders are left.
    wait(d, 15).until(lambda drv: not drv.find_elements(By.CSS_SELECTOR, ".skeleton"))
    width = d.execute_script("return document.documentElement.scrollWidth - document.documentElement.clientWidth")
    assert width <= 0, f"{path} scrolls sideways by {width}px"
    assert severe_console_errors(d) == [], f"{path} logged console errors"


def test_device_detail_opens_from_list(logged_in) -> None:
    d = logged_in
    d.get(BASE_URL + "/devices")
    row = wait(d, 15).until(EC.element_to_be_clickable((By.CSS_SELECTOR, "tbody tr[tabindex='0']")))
    row.click()
    wait(d).until(EC.url_contains("/devices/"))
    wait(d).until(EC.presence_of_element_located((By.XPATH, "//button[normalize-space()='Overview']")))
    for tab in ("Network", "Open ports", "Software"):
        d.find_element(By.XPATH, f"//button[starts-with(normalize-space(), '{tab}')]").click()
    assert severe_console_errors(d) == []


def test_theme_toggle(logged_in) -> None:
    d = logged_in
    d.get(BASE_URL + "/")
    toggle = wait(d).until(EC.element_to_be_clickable((By.CSS_SELECTOR, "button[aria-label='Toggle theme']")))
    before = d.execute_script("return document.documentElement.dataset.theme")
    toggle.click()
    after = d.execute_script("return document.documentElement.dataset.theme")
    assert before != after
    d.find_element(By.CSS_SELECTOR, "button[aria-label='Toggle theme']").click()
