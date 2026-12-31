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


def exercise(page, url, root):
    errors = []
    page.on('pageerror', lambda exc: errors.append(str(exc)))
    page.set_default_timeout(6500)
    page.on('dialog', lambda d: d.accept())
    page.goto(url)
    find = page.locator
    def snap(name, widths):
        for w in widths:
            page.set_viewport_size({'width': w, 'height': 844 if w < 800 else 900})
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), (name, w)
            if os.getenv('GRADE_WATCH_SHOTS') == '1':
                page.screenshot(path=str(WORK / f'{name}-{w}.png'), full_page=True, animations='disabled')
    expect(find('#welcome')).to_be_visible()
    snap('welcome',[320,390,768,820,1024,1440])
    find('[data-source=http]').click()
    find('#submit').click()
    expect(find('[name=school]')).to_have_attribute('aria-invalid','true')
    find('[name=school]').fill('https://campus.example.invalid/jsxsd/?ticket=discard')
    find('[name=username]').fill('example')
    find('[name=password]').fill('not-a-secret')
    expect(find('#endpoints')).not_to_contain_text('ticket')
    snap('quick',[390,1024])
    find('#submit').click()
    expect(find('#verified')).to_contain_text('1 门')
    assert not (root/'data/config.json').exists()
    find('#revise').click()
    find('[name=route]').select_option('cas')
    expect(find('#cas')).to_be_visible()
    find('[name=route]').select_option('session')
    expect(find('[name=session_cookie]')).to_be_visible()
    find('[name=route]').select_option('direct')
    snap('website',[320,390,1024])
    find('#back').click()
    find('[data-source=demo]').click()
    expect(find('#verified')).to_contain_text('模拟')
    find('#submit').click()
    expect(find('#grades tr').first).to_be_visible()
    expect(find('#state')).to_have_text('监控中')
    snap('demo',[320,390,768,1440])
    find('#check').click()
    expect(find('#news')).to_contain_text('1/2')
    find('#check').click()
    expect(find('#news')).to_contain_text('最近变化')
    find('#updates').click()
    expect(find('#history article').first).to_be_visible()
    find('#settings').click()
    find('#pause').click()
    expect(find('#fields')).to_be_enabled()
    find('[data-group=schedule]').click()
    find('[name=frequency]').fill('3')
    find('[name=auto_start]').check()
    find('#submit').click()
    expect(find('#origin')).to_contain_text('3 分钟')
    find('#real').click()
    find('[name=source]').select_option('csv')
    find('#path').fill('missing.csv')
    find('#submit').click()
    expect(find('#path')).to_have_attribute('aria-invalid','true')
    assert not (root / 'data/config.json').read_text('utf-8').count('missing.csv')
    find('#pick').click()
    expect(find('#path')).to_have_value(str(root/'grades.csv'))
    find('#submit').click()
    expect(find('#verified')).to_contain_text('2 门')
    find('#once').click()
    expect(find('#grades')).to_contain_text('代数')
    find('#query').fill('代数')
    expect(find('#grades tr')).to_have_count(1)
    with page.expect_download() as download:
        find('#export').click()
    assert '几何' in download.value.path().read_text('utf-8-sig')
    find('#settings').click()
    find('#privacy summary').click()
    find('#erase').click()
    expect(find('#welcome')).to_be_visible()
    assert not (root / 'data' / 'config.json').exists()
    assert not (root / 'data' / 'state.json').exists()
    find('[data-source=demo]').click()
    expect(find('#verified')).to_contain_text('模拟')
    find('#submit').click()
    expect(find('#grades tr').first).to_be_visible()
    find('#settings').click()
    find('#pause').click()
    expect(find('#fields')).to_be_enabled()
    find('[name=source]').select_option('csv')
    find('#pick').click()
    expect(find('#path')).to_have_value(str(root/'grades.csv'))
    find('#submit').click()
    expect(find('#verified')).to_contain_text('2 门')
    find('#once').click()
    expect(find('#grades')).to_contain_text('代数')
    find('#settings').click()
    find('[data-group=mail]').click()
    find('[name=mail_enabled]').check()
    find('#testMail').click()
    expect(find('[name=mail_to]')).to_have_attribute('aria-invalid','true')
    for key, value in [('mail_to','me@example.invalid'),('smtp_host','smtp.example.invalid'),('smtp_username','from@example.invalid'),('smtp_password','dummy')]:
        find('[name='+key+']').fill(value)
    find('#testMail').click()
    expect(find('#feedback')).to_contain_text('已接收')
    snap('mail',[320,390,1024])
    find('#submit').click()
    expect(find('#origin')).to_contain_text('邮件已开')
    page.reload()
    expect(find('#grades')).to_contain_text('代数')
    assert not errors, errors


def main():
    root = WORK / uuid4().hex
    root.mkdir(parents=True)
    (root/'grades.csv').write_text('课程名称,成绩\n代数,91\n几何,84\n',encoding='gb18030')
    with patch.dict(os.environ,{k:'' for k in os.environ if k.startswith('GRADE_WATCH_') and k != 'GRADE_WATCH_SHOTS'}):
        for k in list(os.environ):
            if k.startswith('GRADE_WATCH_') and k != 'GRADE_WATCH_SHOTS':
                del os.environ[k]
        engine = Engine(root)
    server = LocalServer(('127.0.0.1',0),make_handler(engine, ROOT/'web'))
    threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        def sample(cfg):
            assert cfg['login_url'] == 'https://campus.example.invalid/jsxsd/xk/LoginToXk'
            assert cfg['grade_url'] == 'https://campus.example.invalid/jsxsd/kscj/cjcx_list'
            return [dict(name='课程',score='80')]
        with (patch('grade_watch.setup._dialog',return_value=str(root/'grades.csv')),
              patch('smtplib.SMTP_SSL') as smtp, patch('smtplib.SMTP'),
              patch('grade_watch.adapters.fetch',side_effect=sample), sync_playwright() as p):
            browser = p.chromium.launch(channel='chrome',headless=True,downloads_path=root)
            try:
                exercise(browser.new_page(),f'http://127.0.0.1:{server.server_port}',root)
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
