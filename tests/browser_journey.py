"""Real-browser acceptance on an ephemeral synthetic server backed by PostgreSQL. No external providers."""
import argparse
from contextlib import contextmanager
import os
from pathlib import Path
import re
import socket
from threading import Thread
import time

from playwright.sync_api import expect, sync_playwright
import uvicorn
from backend.app.main import create_app
from tests.isolated_postgres import temporary_database


@contextmanager
def server(database_url: str):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        app = create_app(database_url=database_url, monitoring=False, auto_migrate=True)
        srv = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = Thread(target=srv.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if srv.started:
                    break
                time.sleep(0.02)
            if not srv.started:
                raise RuntimeError("Local acceptance server did not start")
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            srv.should_exit = True
            thread.join(5)

def import_business_profile(page):
    page.get_by_role("navigation").get_by_role("button",name="Интеграции").click()
    page.get_by_role("button",name="Создать профиль",exact=True).click()
    page.get_by_label("Название профиля").fill("Контрольная мастерская")
    page.get_by_label("Идентификатор профиля").fill("csv-workshop")
    page.get_by_label("Тип бизнеса").select_option("workshop")
    page.get_by_role("button",name="Создать и открыть").click()
    expect(page.get_by_role("combobox",name="Бизнес-профиль",exact=True)).to_have_value("csv-workshop")
    source = ("номер;Название;stage;Согласованная сумма;currency;due_at;revision;comment\n"
              "EX-555;Заказ с CSV;full;6900,12;RUB;2026-12-01T12:00:00Z;1;excluded-source-column")
    page.locator('input[type="file"]').set_input_files(
        {"name":"orders.csv","mimeType":"text/csv","buffer":source.encode()})
    page.get_by_role("combobox",name="Идентификатор заказа").select_option(label="номер")
    page.get_by_label("Единицы суммы").select_option("major")
    page.get_by_role("button",name="Проверить импорт").click()
    expect(page.get_by_role("dialog")).to_contain_text(re.compile(r"6\s*900,12"))
    with page.expect_request(lambda request: request.url.endswith("/import") and request.method=="POST") as request:
        page.get_by_role("button",name="Импортировать 1 строк").click()
    assert "excluded-source-column" not in request.value.post_data
    expect(page.get_by_text("Обязательства импортированы",exact=True)).to_be_visible()
    page.get_by_role("navigation").get_by_role("button",name="Обязательства").click()
    expect(page.get_by_role("button",name="Заказ с CSV")).to_be_visible()
    page.get_by_role("combobox",name="Бизнес-профиль",exact=True).select_option("studio")
    page.get_by_role("navigation").get_by_role("button",name="Обязательства").click()
    page.get_by_role("textbox",name="Поиск обязательств").fill("EX-555")
    expect(page.get_by_text("Обязательств по запросу нет.")).to_be_visible()

def check(url, output, channel):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=channel)
        page = browser.new_page(viewport={"width":1440,"height":1000},locale="ru-RU")
        errors = []
        page.on("pageerror",lambda exc: errors.append(str(exc)))
        config = page.request.get(f"{url.rstrip('/')}/api/config")
        if not config.ok or config.json().get("mode") != "FIXTURE":
            raise RuntimeError("Browser acceptance requires a synthetic FIXTURE workspace.")
        workspace = page.request.get(f"{url.rstrip('/')}/api/workspace/studio")
        if not workspace.ok or not any(
            entry["name"] == "Модель расследований" and entry["status"] == "RULES"
            for entry in workspace.json()["integrations"]
        ):
            raise RuntimeError("Browser acceptance requires offline investigation rules.")
        page.goto(url)
        expect(page.get_by_role("heading",name="Финансовый обзор")).to_be_visible()
        recoverable = page.get_by_role("button", name=re.compile("К восстановлению")).locator("strong")
        recovered = page.get_by_role("button", name=re.compile("Оплачено после действий")).locator("strong")
        expect(recoverable).to_have_text("11 800 ₽")
        expect(recovered).to_have_text("0 ₽")
        expect(page.get_by_text("BR-1048",exact=False).first).to_be_visible()
        page.get_by_role("navigation").get_by_role("button",name="Политики").click()
        page.get_by_label("Лимит одного действия").fill("5000")
        page.get_by_role("button",name="Проверить изменения").click()
        dialog = page.get_by_role("dialog")
        policy_rows = dialog.locator("dl > div")
        expect(policy_rows.filter(has_text="Можно согласовать сейчас").get_by_role("definition")).to_have_text("2 · 11 800 ₽")
        expect(policy_rows.filter(has_text="После изменения").get_by_role("definition")).to_have_text("1 · 4 900 ₽")
        dialog.get_by_role("button",name="Отмена").click()
        page.get_by_role("navigation").get_by_role("button",name="Обзор").click()
        if output:
            page.screenshot(path=str(output))
        page.get_by_role("button",name=re.compile("BR-1048.*Возможная переплата")).click()
        expect(page.get_by_role("heading",name="Граф договорённости")).to_be_visible()
        page.get_by_role("navigation").get_by_role("button",name="Обзор").click()
        page.get_by_role("button",name=re.compile("BR-1049.*Аванс и остаток сверены")).click()
        expect(page.get_by_role("heading",name="Этапы обязательства")).to_be_visible()
        page.get_by_role("navigation").get_by_role("button",name="Обзор").click()
        page.get_by_role("button",name="Запустить сверку").click()
        expect(page.get_by_text("Сверка завершена",exact=True)).to_be_visible()
        page.get_by_role("button",name=re.compile("^Инциденты")).click()
        page.get_by_role("textbox",name="Поиск дел").fill("BR-1042")
        page.get_by_role("button",name="Открыть дело BR-1042").click()
        page.get_by_role("button",name="Расследовать",exact=True).click()
        expect(page.get_by_text("Расследование завершено",exact=True)).to_be_visible()
        page.get_by_role("button",name="Согласовать действие").click()
        page.get_by_role("button", name="Подтвердить 6 900 ₽", exact=True).click()
        page.get_by_role("button",name="Исполнить согласование").click()
        page.get_by_role("button",name="Смоделировать оплату покупателем").click()
        expect(page.get_by_text("Тестовый покупатель оплатил. Перечитайте статус у источника.", exact=True)).to_be_visible()
        before_verification = page.request.get(f"{url.rstrip('/')}/api/workspace/studio")
        assert before_verification.ok and before_verification.json()["metrics"]["recovered_minor"] == 0
        page.get_by_role("button",name="Проверить у источника").click()
        expect(page.get_by_role("button",name="Смоделировать оплату покупателем")).to_have_count(0)
        page.get_by_role("navigation").get_by_role("button",name="Обзор").click()
        expect(recovered).to_have_text("6 900 ₽")
        expect(recoverable).to_have_text("4 900 ₽")
        page.route("**/api/workspace/workshop", lambda route: route.fulfill(status=503, body="{}"), times=1)
        page.get_by_role("combobox",name="Бизнес-профиль",exact=True).select_option("workshop")
        expect(page.get_by_role("alert")).to_contain_text("503")
        page.get_by_role("button", name="Повторить").click()
        expect(page.get_by_role("combobox", name="Бизнес-профиль")).to_have_value("workshop")
        expect(recovered).to_have_text("0 ₽")
        import_business_profile(page)
        page.set_viewport_size({"width":390,"height":844})
        page.get_by_role("button",name="Меню").click()
        page.get_by_role("navigation").get_by_role("button",name="Обязательства").click()
        expect(page.get_by_role("heading",name="Обязательства",exact=True)).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), "Horizontal page overflow"
        assert not errors, errors
        browser.close()

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshot", type=Path)
    parser.add_argument("--channel", default="chrome", help="Use chrome, msedge or chromium installed by Playwright")
    parser.add_argument("--database-url", default=os.getenv("TEST_DATABASE_URL"), help="Test connection with CREATEDB for a disposable database")
    parser.add_argument("--url", help="Existing running application URL (for example http://localhost:8080)")
    args = parser.parse_args()
    if args.url:
        check(args.url, args.screenshot, args.channel)
    else:
        if not args.database_url:
            parser.error("Set TEST_DATABASE_URL or pass --database-url for an isolated run.")
        with temporary_database(args.database_url) as db_url, server(db_url) as url:
            check(url, args.screenshot, args.channel)
    print(
        "Browser journey passed: stage comparison, scan, investigation, approval, "
        "synthetic buyer, independent verification, CSV onboarding, profile isolation and mobile layout."
    )
