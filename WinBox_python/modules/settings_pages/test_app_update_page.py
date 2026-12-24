"""Offline checks for the real update navigation, shared state and UI lifetime."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import tempfile
import unittest
from contextlib import ExitStack
from configparser import ConfigParser
from pathlib import Path
from unittest.mock import patch
from PySide6.QtCore import QObject, QCoreApplication, QEvent, QPoint
from PySide6.QtWidgets import QApplication, QFrame, QLineEdit, QWidget, QSizePolicy
from modules.app_update_services.manifest import Release
from modules.desktop_shell.app_update_presenter import AppUpdatePresenter
from modules.settings_pages.app_update_page import AppUpdatePage

APP = QApplication.instance() or QApplication([])
RELEASE = Release("2.0.9_alpha", "Notes <script>plain text</script>",
                  "https://example.com/update.zip", "a" * 64, 100, "2026-10-19T12:00:00+08:00")


class UpdatePageTests(unittest.TestCase):
    def setUp(self):
        self.runtime = QObject()
        self.runtime.config = ConfigParser()
        self.runtime._exiting = False
        self.runtime.main_window = QWidget()
        self.runtime.main_window.show()
        self.presenter = AppUpdatePresenter("2.0.8_alpha", self.runtime)
        self.page = AppUpdatePage(self.presenter)
        self.page.show()
        APP.processEvents()

    def tearDown(self):
        self.page.close()
        self.page.deleteLater()
        self.presenter.stop()
        APP.removeEventFilter(self.presenter)
        self.runtime.main_window.close()
        self.runtime.main_window.deleteLater()
        self.runtime.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_shared_manual_result_plain_notes_and_download(self):
        with patch.object(self.presenter.checker, "check") as check:
            self.page.check_button.click()
            check.assert_called_once_with(manual=True)
        self.presenter._completed(RELEASE, True)
        self.assertIsNone(self.presenter.dialog)
        self.assertEqual(self.page.notes.toPlainText(), RELEASE.notes)
        self.assertIn(RELEASE.version, self.page.status_label.text())
        self.assertTrue(self.page.download_button.isVisible())
        with patch("PySide6.QtGui.QDesktopServices.openUrl", return_value=True) as opened:
            self.page.download_button.click()
            self.assertEqual(opened.call_args.args[0].toString(), RELEASE.url)
        self.presenter._inline_check = True
        self.presenter._completed(None, True)
        self.assertIsNone(self.presenter.dialog)
        self.assertFalse(self.page.download_button.isVisible())
        self.assertTrue(self.presenter.last_checked)
        self.assertEqual(self.presenter.state, "current")

    def test_download_progress_and_current_state(self):
        self.presenter.state='downloading'
        self.presenter._transfer_progress(50,100,'resources/private-detail.dll')
        self.assertTrue(self.page.progress_bar.isVisible())
        self.assertEqual(self.page.progress_bar.value(),500)
        self.assertEqual(self.page.progress_label.text(),'50%')
        self.assertNotIn('private-detail',self.page.status_label.text())
        self.presenter.state='ready';self.page.refresh()
        self.assertEqual(self.page.progress_bar.value(),1000)
        self.presenter._inline_check=True;self.presenter._completed(None,True)
        self.assertFalse(self.page.progress_bar.isVisible())

    def test_preview_allows_one_queued_download_and_cancel_clears_it(self):
        from unittest.mock import MagicMock
        from dataclasses import replace
        self.presenter._release=replace(RELEASE,catalog={'files':[],'history':[]})
        self.presenter._worker=MagicMock(download=False)
        self.presenter.state='planning'
        self.presenter.plan={'estimated':True,'download_bytes':1024,'files':[],'removed':[],'unchanged':0,'conflicts':[]}
        self.page.refresh()
        self.assertTrue(self.page.download_button.isEnabled())
        self.page.download_button.click()
        self.assertTrue(self.presenter._download_requested)
        self.page.refresh();self.assertFalse(self.page.download_button.isEnabled())
        self.presenter.cancel_transfer();self.assertFalse(self.presenter._download_requested)
        self.presenter._worker=None

    def test_code_validation_save_failure_and_opt_out(self):
        original=self.presenter.checker.test_code
        with patch("modules.platform_services.app_update_access.save_code") as saved, patch("modules.platform_services.app_update_access.read_code",return_value=original), patch.object(self.presenter.checker,"check",return_value=True):
            self.page.test_code_input.setText("fixture-code")
            self.page.test_code_button.click()
            saved.assert_not_called()
            self.presenter._inline_check=True;self.presenter._completed(RELEASE,True)
            saved.assert_called_once_with("fixture-code")
            self.assertIsNone(self.presenter._pending_test_code)
            saved.reset_mock()
            self.presenter.set_test_code("wrong-code",self.page)
            self.presenter._failed("Invalid testing code",True)
            saved.assert_not_called()
            self.assertEqual(self.presenter.checker.test_code,original)
            self.presenter.checker.test_code="fixture-code"
            self.presenter.set_test_code("",self.page)
            saved.assert_called_once_with("")
            self.assertEqual(self.presenter.checker.test_code,"")
            self.assertIsNone(self.presenter.release)
        self.presenter.checker.test_code=original

    def test_test_code_visibility_toggle(self):
        self.assertEqual(self.page.test_code_input.echoMode(),QLineEdit.Password)
        self.assertEqual(self.page.test_code_visibility_button.text(),"显示")
        self.page.test_code_visibility_button.click()
        self.assertEqual(self.page.test_code_input.echoMode(),QLineEdit.Normal)
        self.assertEqual(self.page.test_code_visibility_button.text(),"隐藏")
        self.page.test_code_visibility_button.click()
        self.assertEqual(self.page.test_code_input.echoMode(),QLineEdit.Password)
        self.assertEqual(self.page.test_code_visibility_button.text(),"显示")
        self.page.test_code_visibility_button.click()
        self.page.test_code_input.setText("fixture-code")
        with patch.object(self.presenter,"set_test_code") as set_code:
            self.page._leave_testing()
            set_code.assert_called_once_with("",self.page)
        self.assertEqual(self.page.test_code_input.echoMode(),QLineEdit.Password)
        self.assertEqual(self.page.test_code_visibility_button.text(),"显示")
        self.assertEqual(self.page.test_code_input.text(),"")

    def test_update_action_rows_share_height_and_test_button_is_primary(self):
        self.page.resize(880,560)
        APP.processEvents()
        self.assertEqual(self.page.update_card.height(),self.page.test_card.height())
        self.assertEqual(self.page.test_code_button.objectName(),"settingsPrimaryButton")
        self.assertEqual(self.page.test_code_button.objectName(),self.page.check_button.objectName())
        check_top=self.page.check_button.mapTo(self.page,self.page.check_button.rect().topLeft()).y()
        test_top=self.page.test_code_button.mapTo(self.page,self.page.test_code_button.rect().topLeft()).y()
        leave_top=self.page.leave_test_button.mapTo(self.page,self.page.leave_test_button.rect().topLeft()).y()
        self.assertEqual((test_top,leave_top),(check_top,check_top))

    def test_offline_actions_have_separate_fixed_row_and_check_action_has_own_style(self):
        APP.processEvents()
        title_x=self.page.offline_title.mapTo(self.page,self.page.offline_title.rect().topLeft()).x()
        export_x=self.page.export_offline_button.mapTo(self.page,self.page.export_offline_button.rect().topLeft()).x()
        import_x=self.page.import_offline_button.mapTo(self.page,self.page.import_offline_button.rect().topLeft()).x()
        check_x=self.page.check_button.mapTo(self.page,self.page.check_button.rect().topLeft()).x()
        self.assertLess(title_x,export_x)
        self.assertLess(export_x,import_x)
        self.assertNotEqual(self.page.offline_card.mapTo(self.page,QPoint(0,0)).y(),
                            self.page.check_button.mapTo(self.page,QPoint(0,0)).y())
        self.assertGreater(self.page.check_button.property("checkUpdateAction"), False)
        self.assertLess(check_x,export_x)
        self.assertIsInstance(self.page.offline_card,QFrame)
        self.assertEqual(self.page.offline_card.sizePolicy().verticalPolicy(),QSizePolicy.Fixed)
        self.assertLessEqual(self.page.offline_card.height(),self.page.export_offline_button.height()+20)
        self.assertLessEqual(abs(self.page.offline_title.geometry().center().y()-self.page.export_offline_button.geometry().center().y()),1)

    def test_thin_blue_download_progress_bar(self):
        from modules.ui_scale_manager import UiScaleManager
        from modules.dialog_theme import task_progress_stylesheet
        for light in (False,True):
            self.presenter.state="downloading";self.presenter._transfer_progress(1,2,"file")
            self.page.progress_bar.setStyleSheet(task_progress_stylesheet(light,UiScaleManager.for_widget(self.page)))
            APP.processEvents()
            self.assertEqual(self.page.progress_bar.height(),6)
            pixels=self.page.progress_bar.grab().toImage()
            self.assertEqual(pixels.pixelColor(pixels.width()//4,pixels.height()//2).name(),"#5ba0e0" if light else "#0078d4")
        # 顶部改为左右两张卡片：内测码在右侧卡片，不再排在更新说明下方。
        self.assertIs(self.page.test_card,self.page.test_code_input.parentWidget())
        card_top=self.page.test_card.mapTo(self.page,self.page.test_card.rect().topLeft()).y()
        notes_top=self.page.notes_host.mapTo(self.page,self.page.notes_host.rect().topLeft()).y()
        self.assertLess(card_top,notes_top)
        self.assertFalse(hasattr(self.page,"hint"))

    def test_offline_toolbar_stays_compact_at_narrow_width_in_both_themes(self):
        """窄窗口和大缩放下工具栏仍按内容取高，明暗主题均绘制公共卡片底色。"""
        from modules.ui_scale_manager import UiScaleManager
        from PySide6.QtWidgets import QLabel
        root=Path(__file__).resolve().parents[2]
        for theme,color in (("light", "#eceff6"),("dark", "#15181c")):
            stylesheet=(root/"themes/settings_partials"/f"settings_{theme}.qss").read_text(encoding="utf-8")
            for scale in (100,150,175):
                manager=UiScaleManager(scale)
                self.page.setStyleSheet(manager.scale_stylesheet(stylesheet))
                manager.apply_bound_metrics(self.page)
                for width in (600,1000):
                    with self.subTest(theme=theme,scale=scale,width=width):
                        self.page.resize(width,600)
                        APP.processEvents()
                        card=self.page.offline_card
                        title=self.page.offline_title
                        section_title=self.page.update_card.findChild(QLabel,"settingsSectionTitle")
                        self.assertAlmostEqual(title.font().pointSizeF(),10*scale/100,places=1)
                        self.assertAlmostEqual(section_title.font().pointSizeF(),11*scale/100,places=1)
                        self.assertEqual(title.font().weight(),section_title.font().weight())
                        self.assertEqual(title.palette().color(title.foregroundRole()),section_title.palette().color(section_title.foregroundRole()))
                        margins=card.layout().contentsMargins()
                        button=self.page.import_offline_button
                        self.assertLessEqual(card.height(),button.height()+margins.top()+margins.bottom()+2*card.frameWidth())
                        self.assertLess(self.page.offline_title.geometry().right(),self.page.export_offline_button.x())
                        self.assertLess(button.geometry().right(),card.width())
                        image=card.grab().toImage()
                        self.assertEqual(image.pixelColor(image.width()//2,image.height()//2).name(),color)

    def test_error_host_mode_and_browser_failure(self):
        self.runtime.config.read_dict({"ui":{"host_mode":"true"}})
        with patch.object(self.presenter.checker, "check") as check:
            self.page.check_button.click()
            check.assert_not_called()
        self.assertEqual(self.presenter.state, "error")
        self.assertIsNone(self.presenter.dialog)
        self.runtime.config.set("ui", "host_mode", "false")
        self.presenter._inline_check = True
        self.presenter._completed(RELEASE, True)
        with patch("PySide6.QtGui.QDesktopServices.openUrl", return_value=False):
            self.page.download_button.click()
        self.assertEqual(self.presenter.state, "error")
        self.assertTrue(self.page.download_button.isEnabled())
        self.assertTrue(self.page.status_label.text())

    def test_host_mode_transition_updates_runtime_before_rebuilding_pages(self):
        import ast
        from types import SimpleNamespace
        source = Path(__file__).resolve().parents[2] / "main.py"
        tree = ast.parse(source.read_text(encoding="utf-8"))
        window = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "MainWindow")
        method = next(node for node in window.body if isinstance(node, ast.FunctionDef) and node.name == "_apply_host_mode_change")
        namespace = {}
        exec(compile(ast.Module(body=[method], type_ignores=[]), str(source), "exec"), namespace)
        class RebuildReached(Exception):
            pass
        def stop_rebuild():
            raise RebuildReached()
        for host_mode in ("false", "true", "false"):
            saved = ConfigParser()
            saved.read_dict({"ui": {"host_mode": host_mode}})
            fake = SimpleNamespace(runtime=self.runtime,
                config_manager=SimpleNamespace(load=lambda: saved),
                _apply_host_mode_navigation=stop_rebuild)
            with self.assertRaises(RebuildReached):
                namespace["_apply_host_mode_change"](fake)
            self.assertIs(self.runtime.config, saved)
            with patch.object(self.presenter.checker, "check") as check:
                self.presenter.check_manually(self.page, inline=True)
                if host_mode == "false":
                    check.assert_called_once_with(manual=True)
                else:
                    check.assert_not_called()

    def test_view_lifetime_does_not_cancel_runtime_check(self):
        from shiboken6 import isValid
        with patch.object(self.presenter.checker, "cancel") as cancel:
            page = AppUpdatePage(self.presenter)
            page.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
            self.assertFalse(isValid(page))
            self.presenter._inline_check = True
            self.presenter._completed(RELEASE, True)
            cancel.assert_not_called()
        with patch.object(self.presenter.checker, "check") as check:
            reopened = AppUpdatePage(self.presenter)
            self.assertEqual(reopened.notes.toPlainText(), RELEASE.notes)
            check.assert_not_called()
            reopened.deleteLater()

    def test_real_navigation_lazy_creation_themes_and_reopen(self):
        from modules import settings_window as module
        with ExitStack() as stack:
            directory = Path(stack.enter_context(tempfile.TemporaryDirectory()))
            for name in ("ConfigManager", "DownloadConfigManager", "SoftwareItemsConfigManager",
                         "UpdateSettingsManager", "ProxyConfigManager", "QuickSettingsManager",
                         "CommandItemsManager", "ShortcutFilesManager"):
                original = getattr(module, name)
                path = directory / (name + ".json")
                stack.enter_context(patch.object(module, name,
                    side_effect=lambda original=original, path=path: original(path=path)))
            previous = getattr(APP, "winbox_app_updates", None)
            APP.winbox_app_updates = self.presenter
            window = module.SettingsWindow()
            try:
                self.assertEqual(window.pages.count(), 8)
                self.assertFalse(hasattr(window, "app_update_page"))
                self.assertIs(window.category_buttons[4], window.update_btn)
                self.assertIs(window.category_buttons[7], window.app_update_btn)
                window.show()
                window.check_app_updates_btn.click()
                APP.processEvents()
                self.assertIs(window.pages.currentWidget(), window.app_update_page)
                page = window.app_update_page
                from dataclasses import replace
                catalog={"history":[{"version":"2.0.8","notes":"Previous release","published_at":"2026-10-18"},
                                    {"version":"2.0.9","notes":"History, small file updates and preserved settings.","published_at":"2026-10-19"}]}
                with patch.object(self.presenter,"prepare_plan"):
                    self.presenter._inline_check=True
                    self.presenter._completed(replace(RELEASE,catalog=catalog),True)
                self.presenter.plan={"files":[{"path":"user_scripts/provider.py","before":"a"*64}],"removed":[],"conflicts":[],"unchanged":123,"download_bytes":1024}
                page.refresh()
                self.assertIn("small file updates",page.notes.toPlainText())
                page.view_mode.setCurrentIndex(1)
                self.assertIn("Previous release",page.notes.toPlainText())
                self.assertEqual(page.view_mode.count(),2)
                self.assertIn("1.0 KB",page.plan_label.text())
                self.assertNotIn("user_scripts/provider.py",page.notes.toPlainText())
                self.assertNotIn("123",page.plan_label.text())
                page.view_mode.setCurrentIndex(0)
                for theme in ("dark.qss", "light.qss"):
                    window.sync_runtime_theme(theme)
                    APP.processEvents()
                    image = window.grab()
                    self.assertFalse(image.isNull())
                    preview = os.environ.get("WINBOX_UPDATE_PREVIEW_DIR")
                    if preview:
                        Path(preview).mkdir(parents=True, exist_ok=True)
                        self.assertTrue(image.save(str(Path(preview) / ("update-page-" + theme + ".png"))))
                window._select_category(0, animate=False)
                window._select_category(7, animate=False)
                self.assertIs(window.app_update_page, page)
                self.assertTrue(window.app_update_btn.isChecked())
                window.reject()
                window.prepare_for_open()
                self.assertEqual(window._selected_category_index, 0)
                window._select_category(7, animate=False)
                self.assertIs(window.app_update_page, page)
            finally:
                window.deleteLater()
                APP.winbox_app_updates = previous
                QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


if __name__ == "__main__":
    unittest.main()
