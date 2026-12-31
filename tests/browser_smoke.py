"""Optional end-to-end check: python -B -m tests.browser_smoke (Playwright + Chrome)."""
import os
import shutil
import threading
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from playwright.sync_api import sync_playwright, expect
from grade_watch.engine import Engine
from grade_watch.server import LocalServer, make_handler

ROOT = Path(__file__).resolve().parents[1]
WORK = ROOT / '.test-work'
ONE = [{'name': '高等数学', 'code': 'MATH101', 'term': '2026春', 'credits': '4', 'score': '80'}]
TWO = ONE + [{'name': '线性代数', 'code': 'MATH102', 'term': '2026春', 'credits': '3', 'score': '92'}]


def exercise(page, url, root, current):
    errors = []
    page.on('pageerror', lambda exc: errors.append(str(exc)))
    page.set_default_timeout(12000)
    page.on('dialog', lambda d: d.accept())
    page.goto(url)
    find = page.locator

    def snap(name, widths):
        for w in widths:
            page.set_viewport_size({'width': w, 'height': 844 if w < 800 else 900})
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), (name, w)
            if os.getenv('GRADE_WATCH_SHOTS') == '1':
                page.screenshot(path=str(WORK / f'browser-{name}-{w}.png'), full_page=True, animations='disabled')

    def open_setup_and_pause():
        find('#navSettings').click()
        expect(find('#fields')).to_be_visible()
        expect(find('#lock')).to_be_visible()
        expect(find('[name=username]')).to_be_disabled()
        find('#pause').click()
        expect(find('[name=username]')).to_be_enabled()

    expect(find('#welcome')).to_be_visible()
    snap('welcome', [320, 390, 768, 820, 1024, 1440])
    find('#startSetup').click()
    expect(find('[name=username]')).to_be_enabled()

    find('#submit').click()
    expect(find('[name=username]')).to_have_attribute('aria-invalid', 'true')
    find('[name=username]').fill('20260001')
    find('[name=password]').fill('not-a-real-password')
    find('#submit').click()
    expect(find('#verified')).to_contain_text('1 门')
    assert not (root / 'data/config.json').exists()
    snap('preview', [320, 390, 1024])

    find('#revise').click()
    expect(find('#fields')).to_be_visible()
    find('[name=route]').select_option('cas')
    expect(find('#credentialHint')).to_contain_text('统一身份认证')
    find('[name=route]').select_option('direct')
    find('[name=password]').fill('not-a-real-password')
    find('#submit').click()
    expect(find('#preview')).to_be_visible()
    expect(find('#verified')).to_contain_text('1 门')
    snap('editor', [320, 390, 1024])
    find('#submit').click()
    expect(find('#grades tr').first).to_be_visible()
    expect(find('#state')).to_have_text('监控中', timeout=12000)
    snap('desk', [320, 390, 768, 1440])

    expect(find('#check')).to_be_enabled()
    current['rows'] = TWO
    find('#check').click()
    expect(find('#news')).to_contain_text('1/2')
    find('#check').click()
    expect(find('#news')).to_contain_text('最近变化')
    find('#updates').click()
    expect(find('#history article').first).to_be_visible()
    expect(find('#history')).to_contain_text('线性代数')
    find('#scores').click()
    find('#query').fill('线性')
    expect(find('#grades tr')).to_have_count(1)
    find('#query').fill('')
    with page.expect_download() as download:
        find('#export').click()
    assert '线性代数' in download.value.path().read_text('utf-8-sig')

    open_setup_and_pause()
    find('[name=interval_minutes]').fill('3')
    find('[name=auto_start]').check()
    find('#saveOnly').click()
    expect(find('#origin')).to_contain_text('3 分钟')
    find('#toggle').click()
    expect(find('#state')).to_have_text('监控中')

    open_setup_and_pause()
    find('[name=mail_enabled]').check()
    expect(find('#smtp')).to_be_visible()
    find('#testMail').click()
    expect(find('#feedback')).to_contain_text('请填写')
    for key, value in [('mail_to', 'me@example.invalid'), ('smtp_host', 'smtp.example.invalid'),
                       ('smtp_username', 'from@example.invalid'), ('smtp_password', 'dummy')]:
        find('[name=' + key + ']').fill(value)
    find('#testMail').click()
    expect(find('#feedback')).to_contain_text('已发送')
    snap('mail', [320, 390, 1024])
    find('#saveOnly').click()
    expect(find('#origin')).to_contain_text('邮件通知已开启')
    find('#toggle').click()
    expect(find('#state')).to_have_text('监控中')

    open_setup_and_pause()
    find('#privacy summary').click()
    find('#erase').click()
    expect(find('#welcome')).to_be_visible()
    assert not (root / 'data' / 'config.json').exists()
    assert not (root / 'data' / 'state.json').exists()

    find('#startSetup').click()
    expect(find('[name=username]')).to_be_enabled()
    find('[name=username]').fill('20260001')
    find('[name=password]').fill('not-a-real-password')
    find('#submit').click()
    expect(find('#preview')).to_be_visible()
    expect(find('#verified')).to_contain_text('2 门')
    snap('preview', [390])
    find('#submit').click()
    expect(find('#grades tr').first).to_be_visible()
    expect(find('#grades')).to_contain_text('高等数学')
    page.reload()
    expect(find('#grades')).to_contain_text('高等数学')
    assert not errors, errors


def main():
    root = WORK / uuid4().hex
    root.mkdir(parents=True)
    engine = Engine(root)
    server = LocalServer(('127.0.0.1', 0), make_handler(engine, ROOT / 'web'))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    current = {'rows': [dict(row) for row in ONE]}

    def sample(cfg):
        assert cfg['username'] == '20260001'
        assert cfg['route'] in ('auto', 'direct')
        return [dict(row) for row in current['rows']]

    try:
        with patch('grade_watch.adapters.fetch', side_effect=sample), \
                patch('smtplib.SMTP_SSL') as smtp, patch('smtplib.SMTP'), \
                sync_playwright() as p:
            smtp.return_value.__enter__.return_value = smtp.return_value
            browser = p.chromium.launch(channel='chrome', headless=True, downloads_path=str(root))
            try:
                exercise(browser.new_page(), f'http://127.0.0.1:{server.server_port}', root, current)
                smtp.return_value.login.assert_called_once_with('from@example.invalid', 'dummy')
                smtp.return_value.send_message.assert_called_once()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        engine.close()
        assert root.resolve().parent == WORK.resolve()
        shutil.rmtree(root)
    print('Browser smoke OK')


if __name__ == '__main__':
    main()
