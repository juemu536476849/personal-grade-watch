import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from grade_watch.adapters import jw_client
from tests._support import remove_root, temp_root

HEADERS = ['开课学期', '课程编号', '课程名称', '学分', '成绩']
ROWS = [
    ['2024-2025学年第一学期', 'A1', '代数', '3', '90'],
    ['2024-2025学年第一学期', 'A2', '几何', '2.5', '85'],
]
COURSES = [
    {'term': '2024-2025学年第一学期', 'code': 'A1', 'name': '代数', 'cj0708id': 'id-1'},
    {'term': '2024-2025学年第一学期', 'code': 'A2', 'name': '几何', 'cj0708id': 'id-2'},
]
CFG = {'username': '20240001', 'password': 'secret', 'route': 'auto', 'proxy': 'socks5h://127.0.0.1:1080'}


class FakeResult:
    def __init__(self, data=b'%PDF-1.4'):
        self.data = data


class FakeItems:
    def __init__(self, items=None, error=False):
        self.items = items or {}
        self.error = error
        self.has_items = bool(items)


class FakeClient:
    calls = []
    item_calls = []
    fail_percent = False
    lock = threading.Lock()

    def __init__(self, timeout=30, retries=3, proxy=None):
        self.proxy = proxy

    def login(self, username, password, route='auto'):
        type(self).calls.append(('login', username, password, route, self.proxy))

    def clone(self):
        type(self).calls.append(('clone',))
        return FakeClient(proxy=self.proxy)

    def load_score_page(self):
        type(self).calls.append(('load',))
        return '<html>成绩</html>', list(HEADERS), [list(r) for r in ROWS]

    def parse_score_courses(self, html):
        type(self).calls.append(('parse', html))
        return [dict(c) for c in COURSES]

    def fetch_score_items(self, item_id):
        with self.lock:
            type(self).item_calls.append(item_id)
        return FakeItems({'平时成绩': '40', '期末成绩': '50'})

    def fetch_percent_pdf(self):
        if type(self).fail_percent:
            raise RuntimeError('pdf failed')
        return FakeResult(b'percent-pdf')

    def fetch_grade_pdf(self):
        return FakeResult(b'grade-pdf')

    def close(self):
        type(self).calls.append(('close',))


class AdapterTests(unittest.TestCase):
    def setUp(self):
        self.root = temp_root('adapter-')
        self.addCleanup(remove_root, self.root)
        FakeClient.calls = []
        FakeClient.item_calls = []
        FakeClient.fail_percent = False
        self.patcher = patch.object(jw_client.cau_client, 'CrawlerClient', FakeClient)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def test_fetch_composition_cache_and_artifacts(self):
        out = self.root / 'output'
        previous = [{'term': ROWS[0][0], 'code': 'A1', 'name': '代数', 'score': '90', 'credits': '3',
                     'usual': '40', 'final': '50', 'status': '已获取'}]
        rows = jw_client.fetch({**CFG, '_output_dir': str(out), '_previous_rows': previous})
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['usual'], '40')
        self.assertEqual(rows[0]['final'], '50')
        self.assertEqual(rows[0]['status'], '已获取')
        self.assertEqual(rows[1]['usual'], '40')
        self.assertEqual(rows[1]['status'], '已获取')
        # Only the uncached course asks the detail endpoint.
        self.assertEqual(FakeClient.item_calls, ['id-2'])
        login = next(c for c in FakeClient.calls if c[0] == 'login')
        self.assertEqual(login[1:], ('20240001', 'secret', 'auto', 'socks5h://127.0.0.1:1080'))
        self.assertTrue(any(c[0] == 'clone' for c in FakeClient.calls))
        self.assertEqual(sorted(p.name for p in out.iterdir()),
                         sorted(['成绩数据.csv', '成绩页面.html', '成绩单_百分制.pdf', '成绩单_等级制.pdf']))
        self.assertEqual((out / '成绩页面.html').read_text('utf-8'), '<html>成绩</html>')
        self.assertEqual((out / '成绩单_百分制.pdf').read_bytes(), b'percent-pdf')
        csv_text = (out / '成绩数据.csv').read_text('utf-8-sig')
        self.assertIn('开课学期,课程编号,课程名称,学分,成绩,平时成绩,期末成绩,构成状态', csv_text)
        self.assertIn('代数,3,90,40,50,已获取', csv_text)

    def test_cached_empty_status_is_trusted_but_pending_is_refetched(self):
        out = self.root / 'output'
        previous = [
            {'term': ROWS[0][0], 'code': 'A1', 'name': '代数', 'score': '90', 'credits': '3',
             'usual': '', 'final': '', 'status': '无明细'},
            {'term': ROWS[1][0], 'code': 'A2', 'name': '几何', 'score': '85', 'credits': '2.5',
             'usual': '', 'final': '', 'status': '待补充'},
        ]
        jw_client.fetch({**CFG, '_output_dir': str(out), '_previous_rows': previous})
        self.assertEqual(FakeClient.item_calls, ['id-2'])

    def test_pdf_failure_does_not_discard_grades(self):
        FakeClient.fail_percent = True
        out = self.root / 'output'
        rows = jw_client.fetch({**CFG, '_output_dir': str(out)})
        self.assertEqual(len(rows), 2)
        self.assertFalse((out / '成绩单_百分制.pdf').exists())
        self.assertTrue((out / '成绩单_等级制.pdf').exists())
        self.assertTrue((out / '成绩页面.html').exists())

    def test_without_output_dir_no_archive_or_clone(self):
        rows = jw_client.fetch(CFG)
        self.assertEqual(len(rows), 2)
        self.assertFalse(any(c[0] == 'clone' for c in FakeClient.calls))

    def test_bad_headers_and_duplicate_rows_are_rejected(self):
        def bad_page(self):
            return '<html></html>', ['课程名称', '成绩'], [['代数', '90']]

        with patch.object(FakeClient, 'load_score_page', bad_page):
            with self.assertRaises(ValueError) as caught:
                jw_client.fetch(CFG)
            self.assertIn('表头', str(caught.exception))

        def duplicate_page(self):
            return '<html></html>', list(HEADERS), [list(ROWS[0]), list(ROWS[0])]

        with patch.object(FakeClient, 'load_score_page', duplicate_page):
            with self.assertRaises(ValueError) as caught:
                jw_client.fetch(CFG)
            self.assertIn('重复', str(caught.exception))

    def test_empty_page_and_missing_item_marks_empty(self):
        def no_courses(self, html):
            return []

        with patch.object(FakeClient, 'parse_score_courses', no_courses):
            rows = jw_client.fetch(CFG)
        self.assertTrue(all(r['status'] == '无明细' for r in rows))

    def test_item_error_marks_pending(self):
        def error_items(self, item_id):
            return FakeItems(error=True)

        with patch.object(FakeClient, 'fetch_score_items', error_items):
            rows = jw_client.fetch(CFG)
        self.assertTrue(all(r['status'] == '待补充' for r in rows))

    def test_index_headers_aliases(self):
        result = jw_client._index_headers(['学年学期', '课程代码', '课程名', '学分', '总评成绩'])
        self.assertEqual(result, {'term': 0, 'code': 1, 'name': 2, 'credits': 3, 'score': 4})
        with self.assertRaises(ValueError):
            jw_client._index_headers(['开课学期', '课程名称', '成绩'])

    def test_atomic_write_and_csv_formula_safety(self):
        path = self.root / 'x.txt'
        jw_client._atomic_write(path, b'one')
        jw_client._atomic_write(path, b'two')
        self.assertEqual(path.read_bytes(), b'two')
        self.assertEqual(list(self.root.glob('.tmp-*')), [])


if __name__ == '__main__':
    unittest.main()
