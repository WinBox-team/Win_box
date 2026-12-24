"""整体缩放回归：只使用临时配置，不启动后台任务或修改系统设置。"""

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase, QFontMetrics, QFont
from PySide6.QtWidgets import QApplication, QPushButton, QStyle, QStyleOptionButton, QStyleOptionViewItem, QWidget

from modules.ui_scale_manager import UiScaleManager
from modules.main_pages.info_panel import InfoPanel
from modules import resources_rc  # noqa: F401


def test_application():
    """离屏插件不自动发现 Windows 中文字体，测试显式加载以检查真实字形。"""
    app = QApplication.instance() or QApplication([])
    if not app.property("scaleTestFontsReady"):
        for name in ("msyh.ttc", "msyhbd.ttc", "consola.ttf"):
            path = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts" / name
            if path.is_file():
                QFontDatabase.addApplicationFont(str(path))
        app.setProperty("scaleTestFontsReady", True)
    if not QFontMetrics(QFont("Microsoft YaHei", 10)).inFontUcs4(ord("界")):
        raise RuntimeError("中文字体未加载，不能判定裁切测试通过")
    return app


class UiScaleTests(unittest.TestCase):
    """验证四档基准、样式转换以及信息窗口的独立字号。"""

    @classmethod
    def setUpClass(cls):
        cls.app = test_application()

    def test_legacy_values_and_font_baseline(self):
        self.assertEqual([UiScaleManager.clamp_global_scale(v) for v in
                          (80, 96, 110, 124, 149, 180, None, "bad")],
                         [100, 100, 100, 125, 150, 175, 100, 100])
        self.assertEqual(UiScaleManager(150, font_size=18).font_pt(), 15)

    def test_stylesheet_uses_original_dimensions(self):
        text = '/* 10px */ QLabel {padding: 0px -4px; font: 10pt "Test12px"; image:url(icon20px.png); color:#123456;}'
        manager = UiScaleManager(150)
        scaled = manager.scale_stylesheet(text)
        self.assertIn('padding: 0px -6px', scaled)
        self.assertIn('font: 15pt "Test12px"', scaled)
        self.assertIn('url(icon20px.png)', scaled)
        self.assertIn('/* 10px */', scaled)
        self.assertEqual(scaled, manager.scale_stylesheet(text))

    def test_bound_metrics_do_not_accumulate(self):
        root = QWidget()
        button = QPushButton(root)
        UiScaleManager().bind_metrics(button, min_height=30, icon_size=18)
        for level in (175, 100, 150, 100):
            manager = UiScaleManager(level)
            manager.apply_bound_metrics(root)
            self.assertEqual(button.minimumHeight(), manager.px(30))
            self.assertEqual(button.iconSize().width(), manager.px(18))
        root.deleteLater()

    def test_info_zoom_survives_global_change(self):
        root = QWidget()
        root.scale_manager = UiScaleManager(100)
        saved = []
        panel = InfoPanel(root, scale_manager=root.scale_manager,
                          initial_font_delta=2, save_font_delta_callback=saved.append,
                          floating_zoom_controls=True)
        for level in (150, 175, 100):
            root.scale_manager = UiScaleManager(level)
            panel.refresh_font()
            self.assertEqual(panel.info_box.font().pointSize(), root.scale_manager.font_pt() + 2)
            self.assertEqual(panel._info_font_delta, 2)
            self.assertEqual(panel.zoom_in_btn.width(), root.scale_manager.px(26))
        panel.zoom_in_btn.click()
        self.assertEqual(saved, [3])
        self.assertEqual(panel.info_box.font().pointSize(), 13)
        root.deleteLater()

    def test_info_panel_log_collapse_defaults_expanded_and_keeps_logging(self):
        root = QWidget()
        panel = InfoPanel(root)
        self.assertFalse(panel._log_collapsed)
        self.assertFalse(panel.info_box.isHidden())
        self.assertFalse(panel.collapse_btn.icon().isNull())
        panel.append_info("before collapse")
        panel.collapse_btn.click()
        self.assertTrue(panel._log_collapsed)
        self.assertTrue(panel.info_box.isHidden())
        self.assertEqual(panel.collapse_btn.accessibleName(), "展开日志窗口")
        panel.append_info("while collapsed")
        self.assertEqual(len(panel.export_entries()), 2)
        panel.collapse_btn.click()
        self.assertFalse(panel._log_collapsed)
        self.assertFalse(panel.info_box.isHidden())
        self.assertIn("while collapsed", panel.info_box.toPlainText())
        root.deleteLater()

    def test_floating_info_panel_collapse_preserves_controls_and_privacy_state(self):
        root = QWidget()
        panel = InfoPanel(root, floating_zoom_controls=True)
        panel.append_info("log entry")
        panel.collapse_btn.click()
        self.assertFalse(panel.zoom_overlay.isHidden())
        self.assertTrue(panel.info_box.viewport().isHidden())
        panel.set_content_hidden(True)
        panel.collapse_btn.click()
        self.assertTrue(panel.info_box.viewport().isHidden())
        self.assertFalse(panel._log_collapsed)
        panel.set_content_hidden(False)
        self.assertFalse(panel.info_box.viewport().isHidden())
        root.deleteLater()

    def test_info_panel_collapses_horizontally_and_restores_workspace(self):
        from modules.main_pages.main_page_workspace import create_main_page_workspace
        root = QWidget()
        root.resize(900, 500)
        root.scale_manager = UiScaleManager(100)
        workspace_parts = create_main_page_workspace(root)
        workspace = workspace_parts.splitter
        right_layout = workspace_parts.right_layout
        toolbar = QPushButton("toolbar", workspace_parts.right_panel)
        right_layout.addWidget(toolbar)
        panel = InfoPanel(root, scale_manager=root.scale_manager)
        right_layout.addWidget(panel, 1)
        workspace_parts.left_layout.addWidget(QPushButton("table fixture", root))
        workspace.setSizes([650, 250])
        root.show()
        self.app.processEvents()
        original = workspace.sizes()
        right = workspace.widget(1)

        for level in (100, 150, 175):
            root.scale_manager = UiScaleManager(level)
            panel.refresh_font()
            panel.collapse_btn.click()
            self.app.processEvents()
            self.assertLessEqual(
                right.width(), root.scale_manager.px(28),
                f"right panel exceeds its button at {level}%: {workspace.sizes()}",
            )
            self.assertGreater(workspace.sizes()[0], original[0])
            self.assertTrue(toolbar.isHidden())
            self.assertTrue(panel.info_box.isHidden())
            self.assertFalse(panel.collapse_btn.isHidden())
            self.assertEqual(panel.collapse_btn.property("iconPath"), ":/icons/images/icons/cil-chevron-left.png")
            self.assertLessEqual(panel.collapse_btn.iconSize().width(), root.scale_manager.px(16))
            button_bottom = panel.collapse_btn.mapTo(right, panel.collapse_btn.rect().bottomRight()).y()
            self.assertGreaterEqual(button_bottom, right.height() - 2)
            panel.append_info("logged while panel is collapsed")
            self.assertIn("logged while panel is collapsed", panel.export_entries()[-1][0])

            panel.collapse_btn.click()
            self.app.processEvents()
            self.assertGreater(workspace.sizes()[1], 100)
            self.assertFalse(toolbar.isHidden())
            self.assertFalse(panel.info_box.isHidden())
            self.assertEqual(panel.collapse_btn.property("iconPath"), ":/icons/images/icons/cil-chevron-right.png")
        root.deleteLater()

    def test_popup_checkmark_rendering(self):
        from modules.common_widgets.combo_box import CommonComboBox
        root = QWidget()
        combo = CommonComboBox(root)
        combo.addItem("核对选项")
        root.resize(400, 200)
        root.show()
        widths = []
        for level in (100, 175):
            manager = UiScaleManager(level)
            manager.publish(root)
            for light in (True, False):
                combo.set_light_theme(light)
                combo.setItemData(0, 0, Qt.CheckStateRole)
                combo.showPopup()
                self.app.processEvents()
                view = combo.view()
                index = combo.model().index(0, 0)
                option = QStyleOptionViewItem()
                option.initFrom(view)
                view.itemDelegate().initStyleOption(option, index)
                option.rect = view.visualRect(index)
                rect = view.style().subElementRect(QStyle.SE_ItemViewItemCheckIndicator, option, view)
                widths.append(rect.width())
                before = view.viewport().grab().toImage()
                combo.setItemData(0, 2, Qt.CheckStateRole)
                self.app.processEvents()
                after = view.viewport().grab().toImage()
                self.assertNotEqual(before, after, (level, light))
                combo.hidePopup()
        self.assertGreater(widths[2], widths[0])
        self.assertEqual(widths[0], widths[1])
        root.deleteLater()


class PageGeometryTests(unittest.TestCase):
    """公共导航、表头、选框和卡片的实际布局验收，不启动任何任务。"""

    @classmethod
    def setUpClass(cls):
        cls.app = test_application()

    def test_page_geometry(self):
        from PySide6.QtWidgets import QVBoxLayout, QCheckBox
        from modules.common_widgets.grouped_launcher_grid import GroupedLauncherGrid, GroupedLauncherTile
        from modules.main_pages.base_page_styles import light_base_page_stylesheet, dark_base_page_stylesheet, inject_font_points, font_points
        from modules.dialog_theme import combo_popup_stylesheet
        root = QWidget()
        layout = QVBoxLayout(root)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(8)
        check = QCheckBox("任务完成后打开结果目录", root)
        check.setChecked(True)
        grid = GroupedLauncherGrid(root)
        grid.set_nodes([{"id": str(i), "kind": "item", "name": text} for i, text in enumerate(
            ("更改计算机名称", "清理虚拟机磁盘空间", "Cloudflares 一键优选 IP"))])
        for widget in (check, grid):
            layout.addWidget(widget)
        UiScaleManager().register_layout_tree(root)
        root.resize(1450, 850)
        root.show()
        for light in (True, False):
            for level in (100, 125, 150, 175, 100):
                scale = UiScaleManager(level)
                root.scale_manager = scale
                scale.publish(root)
                scale.apply_application_font(self.app)
                scale.apply_bound_metrics(root)
                base = light_base_page_stylesheet("", scale) if light else dark_base_page_stylesheet(scale)
                root.setStyleSheet(base + scale.scale_stylesheet(combo_popup_stylesheet(light)))
                grid.refresh_scale()
                self.app.processEvents()
                self.assertEqual(layout.spacing(), scale.px(8))
                option = QStyleOptionButton()
                check.initStyleOption(option)
                indicator = check.style().subElementRect(QStyle.SE_CheckBoxIndicator, option, check)
                self.assertGreaterEqual(indicator.width(), scale.px(15))
                for tile in grid.findChildren(GroupedLauncherTile):
                    self.assertEqual(tile.width(), scale.px(132))
                    label = tile._name_label
                    self.assertGreaterEqual(label.height(), 2 * label.fontMetrics().lineSpacing())
                    self.assertTrue(tile.rect().contains(label.geometry()))
                root.grab()
                if light and level == 175 and os.environ.get("WINBOX_GEOMETRY_SCREENSHOT"):
                    root.grab().save(os.environ["WINBOX_GEOMETRY_SCREENSHOT"])
        root.close()
        root.deleteLater()

    def test_sidebar_geometry(self):
        from PySide6.QtWidgets import QMainWindow
        from modules.ui_main import Ui_MainWindow
        root = QMainWindow()
        root.ui = Ui_MainWindow()
        root.ui.setupUi(root)
        root.current_base_stylesheet = (Path(__file__).resolve().parents[1] / "themes" / "light.qss").read_text(encoding="utf-8")
        root.resize(1200, 800)
        root.show()
        for level in (100, 175, 125, 100):
            scale = UiScaleManager(level)
            scale.apply_main_window(root)
            self.app.processEvents()
            self.assertEqual(root.ui.leftMenuBg.width(), scale.px(scale.CHROME_EDGE))
            self.assertEqual(root.ui.settingBtn.height(), scale.nav_row_height())
            root.grab()
        root.close()
        root.deleteLater()

    def test_real_launcher_pages(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        from modules.quick_settings import quick_settings_main_page as quick
        from modules.quick_launcher import quick_launcher_dialog as launcher
        from modules.common_widgets.grouped_launcher_grid import GroupedLauncherTile
        from modules.config_manager import ConfigManager
        mock_manager = Mock()
        mock_manager.get_icon_size.return_value = quick.ICON_SIZE_STEPS[2]
        mock_manager.get_items.return_value = [quick.QuickSettingsItem(
            text, "exe", "not-executed.exe") for text in
            ("更改计算机名称", "清理虚拟机磁盘空间", "VirtualBox 文件快捷移动")]
        with tempfile.TemporaryDirectory(prefix="winbox-launcher-scale-") as directory, ExitStack() as stack:
            stack.enter_context(patch.object(quick, "QuickSettingsManager", return_value=mock_manager))
            for name in ("CommandItemsManager", "ShortcutFilesManager"):
                original = getattr(launcher, name)
                path = Path(directory) / (name + ".json")
                stack.enter_context(patch.object(launcher, name,
                    side_effect=lambda original=original, path=path: original(path=path)))
            page = quick.QuickSettingsMainPage(scale_manager=UiScaleManager())
            page.resize(1250, 800)
            page.show()
            owner = QWidget()
            runtime = SimpleNamespace(main_window=owner, config_manager=ConfigManager(Path(directory) / "settings.ini"))
            dialog = launcher.QuickLauncherDialog(runtime)
            dialog.grid.set_nodes([{"id": "test", "kind": "item", "name": "常用命令名称换行测试"}])
            dialog.resize(1250, 800)
            dialog.show()
            for light in (True, False):
                for level in (100, 125, 150, 175, 100):
                    scale = UiScaleManager(level)
                    scale.apply_application_font(self.app)
                    owner.scale_manager = scale
                    page.scale_manager = scale
                    page.set_light_theme(light)
                    page.apply_scale()
                    dialog.apply_theme("light.qss" if light else "dark.qss")
                    self.app.processEvents()
                    for tile in page.findChildren(GroupedLauncherTile) + dialog.grid.findChildren(GroupedLauncherTile):
                        label = tile._name_label
                        self.assertGreaterEqual(label.height(), label.fontMetrics().lineSpacing() * 2)
                        self.assertTrue(tile.rect().contains(label.geometry()))
                    self.assertEqual(dialog.main_button.width(), scale.px(44))
                    self.assertEqual(page.icon_size_selector.toggle_button.iconSize().width(), scale.px(18))
                    page.grab()
                    dialog.grab()
            self.app.removeEventFilter(dialog)
            dialog.close()
            page.close()
            dialog.deleteLater()
            page.deleteLater()
            owner.deleteLater()



class SettingsScaleTests(unittest.TestCase):
    """真实设置页面的保存、取消、再次打开及明暗绘制验收。"""

    @classmethod
    def setUpClass(cls):
        cls.app = test_application()

    def setUp(self):
        from modules import settings_window as module
        self.module = module
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        directory = Path(self.stack.enter_context(tempfile.TemporaryDirectory(prefix="winbox-scale-")))
        self.directory = directory
        self.manager = module.ConfigManager(directory / "settings.ini")
        config = self.manager.load()
        config["ui"]["host_mode"] = "true"
        config["ui"]["scale"] = "96"
        config["ui"]["font_size"] = "18"
        config["launcher"]["hotkey_enabled"] = "false"
        self.manager.save(config)
        for name in ("ConfigManager", "DownloadConfigManager", "SoftwareItemsConfigManager",
                     "UpdateSettingsManager", "ProxyConfigManager", "QuickSettingsManager",
                     "CommandItemsManager", "ShortcutFilesManager"):
            original = getattr(module, name)
            path = directory / ("settings.ini" if name == "ConfigManager" else name + ".json")
            self.stack.enter_context(patch.object(module, name,
                side_effect=lambda original=original, path=path: original(path=path)))
        self.stack.enter_context(patch.object(module, "MessageDialog",
            side_effect=AssertionError("Unexpected blocking dialog")))
        self.window = module.SettingsWindow()
        self.window.resize(1250, 760)
        self.window.show()
        self.app.processEvents()
        self.addCleanup(self.window.deleteLater)

    def test_autosave_close_reopen(self):
        window = self.window
        self.assertEqual(window.ui_scale_combo.count(), 4)
        self.assertEqual(window.ui_scale_combo.currentData(), 100)
        self.assertFalse(hasattr(window, "ui_font_size_slider"))
        observed = []
        window.uiAppearanceChanged.connect(lambda scale, family, size: observed.append((scale, size)))
        window.ui_scale_combo.setCurrentIndex(3)
        self.assertEqual(window.scale_manager.global_scale, 175)
        self.assertEqual(observed[-1], (175, 10))
        # 全局设置即时保存且没有确定/取消按钮，关闭后应保留已选缩放。
        self.assertTrue(window.button_panel.isHidden())
        self.assertEqual(self.manager.load().getint("ui", "scale"), 175)
        window.close_btn.click()
        window.prepare_for_open()
        self.assertEqual(window.ui_scale_combo.currentData(), 175)
        self.assertEqual(window.scale_manager.global_scale, 175)
        window.ui_scale_combo.setCurrentIndex(2)
        self.assertEqual(self.manager.load().getint("ui", "scale"), 150)
        self.assertEqual(self.manager.load().getint("ui", "font_size"), 10)
        window.close_btn.click()
        window.prepare_for_open()
        self.assertEqual(window.ui_scale_combo.currentData(), 150)
        fresh = self.module.SettingsWindow()
        self.assertEqual(fresh.ui_scale_combo.currentData(), 150)
        fresh.deleteLater()

    def test_cancel_tree_edits_keeps_autosaved_global_scale(self):
        """取消用户配置只恢复未保存的树缩放，不撤销已保存的全局缩放。"""
        window = self.window
        window.ui_scale_combo.setCurrentIndex(window.ui_scale_combo.findData(175))
        window._select_category(3, animate=False)
        original_tree_scale = window.software_tree_scale_slider.value()
        window.software_items_manager.save(window.software_items_manager.load())
        saved_tree_config = window.software_items_manager.path.read_bytes()
        window.software_tree_scale_slider.setValue(125 if original_tree_scale != 125 else 150)
        self.assertTrue(window._user_changes.has_pending())
        self.assertFalse(window.button_panel.isHidden())
        window.cancel_btn.click()
        window.prepare_for_open()
        self.assertFalse(window._user_changes.has_pending())
        self.assertEqual(window.software_tree_scale_slider.value(), original_tree_scale)
        self.assertEqual(window.software_items_manager.path.read_bytes(), saved_tree_config)
        self.assertEqual(window.ui_scale_combo.currentData(), 175)
        self.assertEqual(window.scale_manager.global_scale, 175)
        self.assertEqual(self.manager.load().getint("ui", "scale"), 175)

    def test_four_levels_in_both_themes(self):
        from modules.settings_pages.settings_widgets import create_tool_button
        window = self.window
        for theme in ("light.qss", "dark.qss"):
            window.theme_combo.setCurrentText(theme)
            for index, level in enumerate(UiScaleManager.GLOBAL_LEVELS):
                window.ui_scale_combo.setCurrentIndex(index)
                self.app.processEvents()
                for button in (window.export_user_config_btn, window.create_desktop_shortcut_btn,
                               window.global_btn, window.software_items_btn, window.ok_btn):
                    option = QStyleOptionButton()
                    button.initStyleOption(option)
                    rect = button.style().subElementRect(QStyle.SE_PushButtonContents, option, button)
                    width = button.fontMetrics().horizontalAdvance(button.text())
                    if not button.icon().isNull():
                        width += button.iconSize().width() + 4
                    self.assertGreaterEqual(rect.width(), width, (theme, level, button.text(), rect.width(), width))
                    self.assertGreaterEqual(rect.height(), button.fontMetrics().height(),
                                            (theme, level, button.text(), rect.height(), button.fontMetrics().height()))
                window.grab()  # 强制执行整页实际绘制。
                window.ui_scale_combo.showPopup()
                self.app.processEvents()
                view = window.ui_scale_combo.view()
                self.assertGreaterEqual(view.sizeHintForRow(0), view.fontMetrics().height())
                view.grab()
                window.ui_scale_combo.hidePopup()
                popup_style = view.styleSheet()
                self.assertIn(f"width: {11 * level / 100:g}px", popup_style)
                late = create_tool_button("", window.window_frame)
                self.assertEqual(late.iconSize().width(), UiScaleManager(level).px(18))
                late.deleteLater()
                if os.environ.get("WINBOX_SCALE_SCREENSHOT") and theme == "light.qss" and level == 175:
                    window.grab().save(os.environ["WINBOX_SCALE_SCREENSHOT"])
        self.app.processEvents()

    def test_navigation_and_tree_toolbar_scale(self):
        from PySide6.QtWidgets import QStyleOptionSpinBox
        window = self.window
        window._ensure_category_page(3)
        window.pages.setCurrentIndex(3)
        for theme in ("light.qss", "dark.qss"):
            window.theme_combo.setCurrentText(theme)
            for index in (0, 1, 2, 3, 0):
                window.ui_scale_combo.setCurrentIndex(index)
                self.app.processEvents()
                buttons = list(window.category_buttons) + [window.software_add_folder_btn,
                    window.software_add_item_btn, window.software_import_item_btn, window.software_delete_btn]
                for button in buttons:
                    pixmap = button.icon().pixmap(button.iconSize())
                    self.assertAlmostEqual(pixmap.width() / pixmap.devicePixelRatio(), button.iconSize().width(), delta=1,
                                           msg=(theme, index, button.property("iconPath"), button.text()))
                spin = window.software_tree_scale_value_label
                option = QStyleOptionSpinBox()
                spin.initStyleOption(option)
                rect = spin.style().subControlRect(QStyle.CC_SpinBox, option, QStyle.SC_SpinBoxEditField, spin)
                self.assertGreaterEqual(rect.width(), spin.fontMetrics().horizontalAdvance(str(spin.maximum())), (theme, index, rect))
                suffix = window.software_tree_scale_suffix_label
                self.assertGreaterEqual(suffix.contentsRect().width(), suffix.fontMetrics().horizontalAdvance(suffix.text()))
                if os.environ.get("WINBOX_SCALE_SCREENSHOT") and theme == "light.qss" and index == 3:
                    window.grab().save(os.environ["WINBOX_SCALE_SCREENSHOT"])

    def test_update_panels_height_border_and_scrollbar(self):
        from PySide6.QtWidgets import QStyleOptionSlider
        window = self.window
        window._select_category(4, animate=False)
        text = window.update_custom_ext_input
        text.setPlainText(".zip\n.7z\n.exe\n.msi\n.msix\n.rar\n.cab\n.iso\n.img")
        for theme in ("light.qss", "dark.qss"):
            window.theme_combo.setCurrentText(theme)
            for index, level in enumerate(UiScaleManager.GLOBAL_LEVELS):
                window.ui_scale_combo.setCurrentIndex(index)
                self.app.processEvents()
                self.assertGreaterEqual(text.viewport().height(), text.fontMetrics().lineSpacing() * 4, (theme, level))
                self.assertEqual(text.font().pointSize(), UiScaleManager(level).font_pt())
                tree = window.update_positions_list
                self.assertLessEqual(tree.header().geometry().top(), UiScaleManager(level).px(2))
                self.assertLessEqual(tree.header().geometry().left(), UiScaleManager(level).px(2))
                image = tree.grab().toImage()
                dpr = image.devicePixelRatio()
                self.assertNotEqual(image.pixelColor(0, image.height() // 2), image.pixelColor(round(10 * dpr), image.height() // 2))
                bar = text.verticalScrollBar()
                bar._set_revealed(True)
                bar._fade_animation.stop()
                bar._opacity_effect.setOpacity(1)
                option = QStyleOptionSlider()
                bar.initStyleOption(option)
                rect = bar.style().subControlRect(QStyle.CC_ScrollBar, option, QStyle.SC_ScrollBarSlider, bar)
                painted = bar.grab().toImage()
                dpr = painted.devicePixelRatio()
                center = painted.pixelColor(round(rect.center().x() * dpr), round(rect.center().y() * dpr))
                corner = painted.pixelColor(round(rect.left() * dpr), round(rect.top() * dpr))
                self.assertNotEqual(center, corner, (theme, level, rect))
                if os.environ.get("WINBOX_SCALE_SCREENSHOT") and theme == "light.qss" and level == 175:
                    window.grab().save(os.environ["WINBOX_SCALE_SCREENSHOT"])

    def test_embedded_tree_editor_border_and_center(self):
        from modules.settings_pages.settings_page_host import SettingsPageHost
        from modules.settings_pages import software_item_dialog as module
        root = QWidget()
        root.resize(740, 530)
        root.move(30, 30)
        root.show()
        host = SettingsPageHost(root)
        host.resize(root.size())
        host.show()
        window = host.settings_window
        window._ensure_category_page(3)
        window.pages.setCurrentIndex(3)
        window.theme_combo.setCurrentText("light.qss")
        self.app.processEvents()
        with patch.object(module, "UpdateSettingsManager", return_value=window.update_settings_manager):
            dialog = module.SoftwareItemDialog(window.software_items_manager, parent=window.software_tree)
        dialog.show()
        self.app.processEvents()
        self.assertEqual(dialog.styleSheet(), window._active_settings_stylesheet)
        self.assertIs(dialog._visible_owner(), root)
        available = root.screen().availableGeometry()
        center = root.frameGeometry().center()
        expected_x = max(available.left(), min(center.x() - dialog.width() // 2, available.right() - dialog.width() + 1))
        expected_y = max(available.top(), min(center.y() - dialog.height() // 2, available.bottom() - dialog.height() + 1))
        self.assertAlmostEqual(dialog.x(), expected_x, delta=1)
        self.assertAlmostEqual(dialog.y(), expected_y, delta=1)
        image = dialog.window_frame.grab().toImage()
        y = image.height() // 2
        self.assertNotEqual(image.pixelColor(0, y), image.pixelColor(round(10 * image.devicePixelRatio()), y))
        dialog.close()
        dialog.deleteLater()
        root.close()
        root.deleteLater()

    def test_embedded_settings_autosave_and_reopen(self):
        from modules.settings_pages.settings_page_host import SettingsPageHost
        root = QWidget()
        self.addCleanup(root.deleteLater)
        host = SettingsPageHost(root)
        host.resize(1200, 720)
        host.show()
        window = host.settings_window
        window.ui_scale_combo.setCurrentIndex(3)
        self.app.processEvents()
        self.assertEqual(UiScaleManager.for_widget(window.ui_scale_combo).global_scale, 175)
        self.assertIn("width: 19.25px", window.ui_scale_combo.view().styleSheet())
        self.assertEqual(self.manager.load().getint("ui", "scale"), 175)
        window.close_btn.click()
        window.prepare_for_open()
        self.app.processEvents()
        self.assertEqual(window.ui_scale_combo.currentData(), 175)
        self.assertEqual(UiScaleManager.for_widget(window.ui_scale_combo).global_scale, 175)
        self.assertIn("width: 19.25px", window.ui_scale_combo.view().styleSheet())
        window.ui_scale_combo.setCurrentIndex(window.ui_scale_combo.findData(100))
        window.close_btn.click()
        window.prepare_for_open()
        self.app.processEvents()
        self.assertEqual(window.ui_scale_combo.currentData(), 100)
        self.assertEqual(UiScaleManager.for_widget(window.ui_scale_combo).global_scale, 100)
        self.assertEqual(self.manager.load().getint("ui", "scale"), 100)
        self.assertIn("width: 11px", window.ui_scale_combo.view().styleSheet())

    def test_lazy_command_tabs_follow_text_width(self):
        window = self.window
        window.ui_scale_combo.setCurrentIndex(3)
        window._ensure_category_page(6)
        window.pages.setCurrentIndex(6)
        for theme in ("light.qss", "dark.qss"):
            window.theme_combo.setCurrentText(theme)
            for index in (3, 0, 1, 2, 0):
                window.ui_scale_combo.setCurrentIndex(index)
                self.app.processEvents()
                for button in window._shortcut_command_buttons:
                    self.assertLessEqual(button.width(), button.sizeHint().width() + 2)
                    self.assertGreater(button.width(), button.fontMetrics().horizontalAdvance(button.text()))
                    self.assertGreaterEqual(button.height(), button.fontMetrics().height())
                if os.environ.get("WINBOX_COMMAND_TABS_SCREENSHOT") and theme == "light.qss" and index == 0:
                    window.grab().save(os.environ["WINBOX_COMMAND_TABS_SCREENSHOT"])


if __name__ == "__main__":
    unittest.main()
