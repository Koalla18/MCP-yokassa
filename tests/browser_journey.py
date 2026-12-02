"""Real-browser acceptance on an ephemeral synthetic server. No external providers."""
import argparse
from contextlib import contextmanager
from pathlib import Path
import re
import socket
from threading import Thread
import tempfile
import time

from playwright.sync_api import expect, sync_playwright
import uvicorn
from backend.app.main import create_app

@contextmanager
def server(path):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0))
        app = create_app(path,monitoring=False)
        srv = uvicorn.Server(uvicorn.Config(app,log_level="warning"))
        thread = Thread(target=srv.run,kwargs={"sockets":[sock]},daemon=True)
        thread.start()
        try:
            for _ in range(200):
                if srv.started:
                    break
                time.sleep(.02)
            if not srv.started:
                raise RuntimeError("Local acceptance server did not start")
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            srv.should_exit=True
            thread.join(5)

def check(url, output, channel):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=channel)
        page = browser.new_page(viewport={"width":1440,"height":1000},locale="ru-RU")
        errors = []
        page.on("pageerror",lambda exc: errors.append(str(exc)))
        page.goto(url)
        expect(page.get_by_role("heading",name="Финансовый обзор")).to_be_visible()
        expect(page.get_by_text("BR-1048",exact=False).first).to_be_visible()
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
        page.get_by_role("button",name=re.compile("Подтвердить")).click()
        page.get_by_role("button",name="Исполнить согласование").click()
        page.get_by_role("button",name="Смоделировать оплату покупателем").click()
        page.get_by_role("button",name="Проверить у источника").click()
        expect(page.get_by_role("button",name="Смоделировать оплату покупателем")).to_have_count(0)
        page.get_by_role("navigation").get_by_role("button",name="Обзор").click()
        metric = page.get_by_role("button",name=re.compile("Оплачено после действий"))
        expect(metric).to_contain_text(re.compile(r"6\s*900"))
        page.get_by_label("Бизнес-профиль").select_option("workshop")
        expect(metric).to_contain_text(re.compile(r"\b0\s*₽"))
        page.set_viewport_size({"width":390,"height":844})
        page.get_by_role("button",name="Меню").click()
        page.get_by_role("navigation").get_by_role("button",name="Обязательства").click()
        expect(page.get_by_role("heading",name="Обязательства",exact=True)).to_be_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), "Horizontal page overflow"
        assert not errors, errors
        browser.close()

if __name__ == "__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--screenshot",type=Path)
    parser.add_argument("--channel",default="chrome",help="Use chrome, msedge or chromium installed by Playwright")
    args=parser.parse_args()
    with tempfile.TemporaryDirectory() as tmp,server(Path(tmp)/"desk.sqlite") as url:
        check(url,args.screenshot,args.channel)
    print("Browser journey passed: scan, investigation, approval, synthetic buyer, independent verification, profiles and mobile layout.")
