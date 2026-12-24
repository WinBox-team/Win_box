"""火狐扩展合集部分成功结果的回归测试。"""

import contextlib
import io
import json
import pathlib
import types
import unittest
import urllib.error
from unittest.mock import patch

from modules.main_pages.download.download_check_coordinator import partial_result_warning
from modules.version_services.version_checker import VersionChecker


SCRIPT = pathlib.Path(__file__).resolve().parents[2] / "user_scripts/download_link/python/下载_火狐扩展合集.py"


def load_script():
    namespace = {"__name__": "firefox_extensions_fixture"}
    code = compile(SCRIPT.read_text(encoding="utf-8"), str(SCRIPT), "exec")
    exec(code, namespace)
    return namespace


class FirefoxExtensionScriptTests(unittest.TestCase):
    def test_partial_query_returns_successful_files_and_failure_details(self):
        script = load_script()
        available = {slug for slug, _name in script["EXTENSIONS"][:2]}

        def fetch_json(url):
            slug = url.rstrip("/").rsplit("/", 1)[-1]
            if slug not in available:
                raise urllib.error.URLError("simulated connection failure")
            return {
                "current_version": {
                    "version": "1.0",
                    "file": {"url": f"https://addons.mozilla.org/firefox/downloads/file/1/{slug}.xpi"},
                },
            }

        script["fetch_json"] = fetch_json
        output = io.StringIO()
        with patch("sys.argv", [str(SCRIPT)]), contextlib.redirect_stdout(output):
            with self.assertRaises(SystemExit) as raised:
                script["main"]()
        payload = json.loads(output.getvalue())
        self.assertEqual(raised.exception.code, 0)
        self.assertTrue(payload["success"])
        self.assertEqual(len(payload["downloads"]), 2)
        self.assertEqual(len(payload["search_failures"]), 6)
        self.assertIn("成功获取 2/8", payload["notes"])


class FirefoxExtensionResultTests(unittest.TestCase):
    def test_partial_result_warning_mentions_success_and_failure(self):
        text = partial_result_warning(
            "火狐扩展合集",
            {
                "downloads": [{"filename": "a.xpi"}, {"filename": "b.xpi"}],
                "search_failures": [{"name": "扩展 C", "error": "HTTP 503"}],
                "notes": "成功获取 2/3 个扩展的下载链接。以下扩展获取失败（已跳过）：扩展 C：HTTP 503",
            },
        )
        self.assertIn("成功获取 2/3", text)
        self.assertIn("扩展 C", text)

    def test_version_checker_preserves_partial_metadata_and_logs_it(self):
        emitted = []
        context = {"current_version": None, "name": "火狐扩展合集", "node": {}}
        checker = types.SimpleNamespace(
            _SCRIPT_RESULT_METADATA=VersionChecker._SCRIPT_RESULT_METADATA,
            _record_partial_result=VersionChecker._record_partial_result,
            _find_context=lambda _path: context,
            _find_software_id_by_script=lambda _path: "firefox",
            _cancelled_checks=set(),
            _retry_counts={},
            _pending_contexts={"firefox": context},
            _standalone_contexts={},
            _set_cached_result=lambda _sid, _result: None,
            checkCompleted=types.SimpleNamespace(emit=lambda _sid, result: emitted.append(result)),
            _on_single_done=lambda: None,
        )
        payload = {
            "success": True,
            "name": "火狐扩展合集",
            "version": "1.0",
            "downloads": [{"url": "https://example.invalid/a.xpi", "filename": "a.xpi"},
                          {"url": "https://example.invalid/b.xpi", "filename": "b.xpi"}],
            "notes": "成功获取 2/8 个扩展的下载链接。失败 6 个。",
            "search_failures": [{"name": "扩展 C", "error": "HTTP 503"}],
        }
        with patch("modules.version_services.version_checker.record_message") as log:
            VersionChecker._on_script_finished(checker, "firefox.py", payload)
        self.assertEqual(len(emitted), 1)
        result = emitted[0]
        self.assertTrue(result["success"])
        self.assertEqual(len(result["downloads"]), 2)
        self.assertEqual(result["search_failures"], payload["search_failures"])
        self.assertEqual(result["notes"], payload["notes"])
        log.assert_called_once()
        self.assertIn("扩展 C", log.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
