# ============================================================================
#  e2e/test_pages —— 每个页面真的在浏览器里画出来，且控制台零报错
#
#  test_flow 走的是业务流程；这里兜底「页面模块能加载、区块能渲染」：
#  漏了一个 import 这种错误，接口测试看不见，只有浏览器能抓到。
# ============================================================================
from __future__ import annotations

import time

import pytest
from playwright.sync_api import Page, expect

from app.main import create_app
from tests.conftest import make_cfg
from tests.fakes import free_port, serve
from tests.fakes import upstream as F


@pytest.fixture
def app_url(fake, tmp_path):
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    server = serve(create_app(make_cfg(fake, str(tmp_path / "pages.db"), base_url=url)), port)
    yield url
    server.should_exit = True


def configured(page: Page, url: str, fake: str) -> None:
    """登录 → 用接口配好凭证与站点 → 等首轮同步跑完。"""
    page.goto(url)
    page.get_by_role("link", name="用 Pocket ID 登录").click()
    expect(page).to_have_url(f"{url}/setup")
    rq = page.request
    assert rq.put(
        f"{url}/api/v1/setup/umami", data={"base_url": f"{fake}/umami", "api_key": F.GOOD_UMAMI_KEY}
    ).ok
    assert rq.put(f"{url}/api/v1/setup/google_sa", data={"json_text": F.service_account_json(fake)}).ok
    assert rq.put(f"{url}/api/v1/setup/google_key", data={"api_key": F.GOOD_GOOGLE_KEY}).ok
    site = {"domain": F.DOMAIN, "umami_website_id": "w-acme", "gsc_property": F.PROP, "brand_terms": ["acme"]}
    assert rq.post(f"{url}/api/v1/sites", data=site).status == 201
    for _ in range(120):
        jobs = rq.get(f"{url}/api/v1/sites").json()[0]["jobs"].values()
        if all(not j["running"] and j["last_ok"] for j in jobs):
            return
        time.sleep(0.5)
    raise AssertionError("首轮同步没有跑完")


def test_every_page_renders_without_console_errors(page: Page, app_url: str, fake: str):
    errors: list[str] = []
    page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
    page.on("console", lambda m: errors.append(f"console: {m.text}") if m.type == "error" else None)
    configured(page, app_url, fake)

    page.goto(f"{app_url}/")
    expect(page.locator(".hm-card").first).to_be_visible()
    page.get_by_role("button", name="7 天").click()
    expect(page.locator("#hm-hero")).not_to_contain_text("加载失败")

    page.goto(f"{app_url}/site/{F.DOMAIN}")
    expect(page.locator(".gr-kpi").first).to_be_visible()
    page.get_by_role("button", name="国家").click()
    expect(page.get_by_role("button", name="国家")).to_have_attribute("aria-pressed", "true")

    page.goto(f"{app_url}/site/{F.DOMAIN}/search")
    page.get_by_role("button", name="8 周").click()
    expect(page.get_by_role("button", name="8 周")).to_have_attribute("aria-pressed", "true")
    assert "range=8w" in page.url

    page.goto(f"{app_url}/sync")
    runs = page.locator(".sy-run")
    expect(runs.first).to_be_visible()
    runs.nth(1).click()
    expect(runs.nth(1)).to_have_attribute("aria-current", "true")

    page.goto(f"{app_url}/settings/sites")
    expect(page.get_by_role("link", name=F.DOMAIN)).to_be_visible()

    assert not errors, errors
