"""前端端到端测试（Microsoft Edge via Playwright + Mock 后端）。

覆盖：匿名全流程、竞品增删上限、分析选项、任务进度与自动跳转、报告渲染、
导出入口、语言切换、375px 移动端、键盘可达性与焦点可见、管理操作、本机历史、删除与错误态。
"""

from __future__ import annotations

import re


def _delete_buttons(page):
    return page.locator('button[aria-label^="删除竞品"]')


def test_anonymous_flow_report_language_mobile_keyboard_history_delete(page, frontend_base: str) -> None:
    # ---------------- 1) 匿名输入与识别确认（AC-001/003/027） ----------------
    page.goto(frontend_base + "/")
    assert page.get_by_role("heading", name="竞品分析 Agent").is_visible()
    page.fill("#product-query", "Notion")
    page.get_by_role("button", name="识别产品").click()
    page.get_by_role("heading", name=re.compile("第 2 步")).wait_for()
    assert page.get_by_text("https://www.notion.com").first.is_visible()
    page.get_by_role("button", name="确认并发现竞品").click()

    # ---------------- 2) 竞品确认：删除到 0 禁用、手动添加（AC-004/005/006） ----------------
    page.get_by_role("heading", name=re.compile("第 3 步")).wait_for()
    page.wait_for_function(
        "document.querySelectorAll('button[aria-label^=\"删除竞品\"]').length === 3"
    )
    while _delete_buttons(page).count() > 0:
        _delete_buttons(page).first.click()
    assert page.get_by_text("至少保留 1 个竞品").is_visible()
    start_button = page.get_by_role("button", name="开始生成")
    assert start_button.is_disabled()

    # 手动添加：校验通过后才加入清单
    page.fill("#manual-name", "Coda")
    page.fill("#manual-url", "https://coda.io")
    page.get_by_role("button", name="添加竞品").click()
    page.wait_for_selector('button[aria-label="删除竞品 Coda"]')
    assert start_button.is_enabled()

    # ---------------- 3) 分析选项：维度 / 自定义维度 / 补充来源 / 语言 / 强制刷新 ----------------
    assert page.get_by_text("分析选项（可选）").is_visible()
    page.get_by_label("定位与目标用户").uncheck()
    page.get_by_label("强制刷新（忽略 72 小时缓存重新采集）").check()
    page.select_option("#report-language", "zh")
    page.get_by_label("自定义维度名称").fill("是否提供公开 API")
    page.get_by_label("自定义维度期望字段").fill("API 文档")
    page.get_by_label("自定义维度描述").fill("产品是否提供公开 API")
    page.get_by_role("button", name="添加维度").click()
    page.get_by_text("是否提供公开 API").first.wait_for()
    page.get_by_label("补充来源 URL").fill("https://www.notion.com/blog")
    page.get_by_role("button", name="添加来源").click()
    page.get_by_text("https://www.notion.com/blog").first.wait_for()

    # ---------------- 4) 提交任务 → 进度页 → 自动跳转报告页（AC-012/013） ----------------
    start_button.click()
    page.wait_for_url(re.compile(r"/jobs/job-\d+$"))
    page.get_by_role("heading", name="报告生成任务").wait_for()
    page.wait_for_url(re.compile(r"/r/access-\d+$"), timeout=15000)
    report_url = page.url
    access_token = report_url.rsplit("/r/", 1)[1]

    # ---------------- 5) 报告渲染（AC-018/019/020/021） ----------------
    page.get_by_role("heading", name="Notion 竞品分析报告").wait_for()
    assert page.get_by_role("heading", name="定价对比").is_visible()
    assert page.get_by_text("Starter").first.is_visible()
    assert page.get_by_text("10.00").first.is_visible()
    assert page.get_by_role("heading", name="核心功能与差异点").is_visible()
    assert page.get_by_text("实时协作").first.is_visible()
    assert page.get_by_role("heading", name="自定义分析维度").is_visible()
    assert page.get_by_text("是否提供 API").first.is_visible()
    # 事实/推断与置信度徽标
    assert page.get_by_text("事实").first.is_visible()
    assert page.get_by_text("推断").first.is_visible()
    assert page.get_by_text("低置信度").first.is_visible()
    # 引用徽标可点击定位到来源
    citation = page.locator('a[href="#source-S01"]').first
    assert citation.is_visible()

    # ---------------- 6) 导出入口（AC-034） ----------------
    page.locator("details summary").click()
    for fmt in ("md", "pdf", "json"):
        link = page.locator(f'a[href*="export?format={fmt}"]').first
        assert link.get_attribute("href").endswith(f"/export?format={fmt}")
        assert link.is_visible()

    # ---------------- 7) 语言切换（AC-038） ----------------
    page.get_by_role("button", name="English", exact=True).click()
    page.get_by_role("heading", name="Notion Competitor Analysis Report").wait_for()
    assert page.get_by_role("heading", name="Pricing comparison").is_visible()
    assert page.get_by_role("button", name="中文", exact=True).is_visible()
    # 切换回中文（验证双向）
    page.get_by_role("button", name="中文", exact=True).click()
    page.get_by_role("heading", name="Notion 竞品分析报告").wait_for()

    # ---------------- 8) 375px 移动端无横向溢出、表格可滚动（AC-024） ----------------
    page.set_viewport_size({"width": 375, "height": 812})
    page.wait_for_timeout(200)
    no_overflow = page.evaluate(
        "document.documentElement.scrollWidth <= window.innerWidth + 1"
    )
    assert no_overflow, "375px 视口出现页面级横向溢出"
    table_scroll = page.evaluate(
        "(() => { const el = document.querySelector('section#pricing div.overflow-x-auto');"
        " return el ? getComputedStyle(el).overflowX : null; })()"
    )
    assert table_scroll in ("auto", "scroll")
    page.set_viewport_size({"width": 1280, "height": 900})

    # ---------------- 9) 键盘可达与焦点可见（AC-025） ----------------
    page.goto(report_url)
    page.get_by_role("heading", name="Notion 竞品分析报告").wait_for()
    reached = False
    for _ in range(20):
        page.keyboard.press("Tab")
        if page.evaluate("document.activeElement && document.activeElement !== document.body"):
            reached = True
            break
    assert reached, "Tab 无法聚焦任何可交互元素"
    assert page.evaluate("document.activeElement.matches(':focus-visible')") is True
    # 键盘激活语言切换按钮可达
    lang_button = page.get_by_role("button", name="English", exact=True)
    lang_button.focus()
    assert lang_button.evaluate("el => el.matches(':focus-visible') || el === document.activeElement")

    # ---------------- 10) 管理操作：本机历史与重跑（AC-031） ----------------
    page.goto(frontend_base + "/history")
    page.get_by_role("heading", name="本机历史").wait_for()
    page.get_by_text("Notion 竞品分析报告").first.wait_for()
    rerun_button = page.get_by_role("button", name="重新生成")
    rerun_button.wait_for()  # 管理凭证由任务页写入 localStorage
    rerun_button.click()
    page.wait_for_url(re.compile(r"/jobs/job-\d+$"))

    # ---------------- 11) 删除与失效链接（AC-032 / AC-028） ----------------
    page.goto(report_url)
    page.get_by_role("heading", name="Notion 竞品分析报告").wait_for()
    page.get_by_role("button", name="删除报告").click()
    dialog = page.get_by_role("dialog")
    assert dialog.is_visible()
    dialog.get_by_role("button", name="确认删除").click()
    page.wait_for_url(re.compile(r"/history$"))
    page.get_by_text("当前浏览器还没有生成过报告。").wait_for()
    page.goto(frontend_base + f"/r/{access_token}")
    page.get_by_text("报告不存在").first.wait_for()


def test_disambiguation_invalid_competitor_and_error_state(page, frontend_base: str) -> None:
    # ---------------- 歧义产品候选选择（AC-003） ----------------
    page.goto(frontend_base + "/")
    page.fill("#product-query", "Mercury")
    page.get_by_role("button", name="识别产品").click()
    page.get_by_role("heading", name=re.compile("第 2 步")).wait_for()
    assert page.get_by_text("存在多个可能的产品").is_visible()
    confirm = page.get_by_role("button", name="确认并发现竞品")
    assert confirm.is_disabled()  # 未选择前不能进入下一步
    page.locator('input[name="product-candidate"]').first.check()
    assert confirm.is_enabled()

    # ---------------- 无法识别产品（AC-002） ----------------
    page.get_by_role("button", name="返回修改").click()
    page.fill("#product-query", "unknownproduct")
    page.get_by_role("button", name="识别产品").click()
    page.locator('div[role="alert"]', has_text="未能识别").wait_for()
    assert page.get_by_role("heading", name=re.compile("第 2 步")).count() == 0

    # ---------------- 手动添加竞品 URL 无效（AC-006） ----------------
    page.fill("#product-query", "Notion")
    page.get_by_role("button", name="识别产品").click()
    page.get_by_role("button", name="确认并发现竞品").click()
    page.get_by_role("heading", name=re.compile("第 3 步")).wait_for()
    page.wait_for_function(
        "document.querySelectorAll('button[aria-label^=\"删除竞品\"]').length === 3"
    )
    page.fill("#manual-name", "Bad Product")
    page.fill("#manual-url", "https://invalid.example")
    page.get_by_role("button", name="添加竞品").click()
    page.locator('div[role="alert"]', has_text="无法访问").wait_for()
    assert page.locator('button[aria-label="删除竞品 Bad Product"]').count() == 0
    assert _delete_buttons(page).count() == 3

    # ---------------- 报告 404 错误态（AC-026/028） ----------------
    page.goto(frontend_base + "/r/does-not-exist")
    page.locator('main div[role="alert"]').wait_for()
    assert page.get_by_role("heading", name=re.compile("报告不存在")).is_visible()
