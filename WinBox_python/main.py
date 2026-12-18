import sys
import os

if __name__ == "__main__":
    # spawn 子进程在任何 Qt/托盘入口之前分流，发布 EXE 不会再次打开界面。
    from multiprocessing import freeze_support
    freeze_support()

# 应用版本号（唯一真相源）：改这里一处，界面底部标签和打包后 exe 文件属性版本一起变。
APP_VERSION = "2.5.2_alpha"
from pathlib import Path
if (__name__ == "__main__" and getattr(sys, "frozen", False)
        and not any(arg in sys.argv for arg in ("--smoke-test", "--winbox-run-python-script"))
        and (Path(sys.executable).parent / ".winbox-update/active.json").is_file()):
    from modules.platform_services.app_update_install import recover_interrupted_update
    if recover_interrupted_update(Path(sys.executable).parent):
        raise SystemExit(0)

from scripts.python_script_host import SCRIPT_HOST_ARG, run_python_script_from_cli

BACKGROUND_ARG = "--background"
LOCAL_GPO_FIREWALL_ARG = "--local-gpo-firewall"
KILL_PROCESSES_ARG = "--kill-processes"
FIREWALL_SESSION_ARG = "--firewall-session"
CLOSE_ACTION_ASK = "ask"
CLOSE_ACTION_EXIT = "exit"
CLOSE_ACTION_TRAY = "tray"

if SCRIPT_HOST_ARG in sys.argv:
    # 打包后执行用户 .py 脚本时走这个隐藏入口，不创建 QApplication 和主窗口。
    # 这样用户电脑不需要安装 Python，也不会把 WinBox.exe 当解释器再次打开 GUI。
    raise SystemExit(run_python_script_from_cli(sys.argv))


if '--cleanup-volume-worker' in sys.argv:
    from modules.platform_services.volume_cleanup_worker import run_worker
    raise SystemExit(run_worker(sys.argv))

if "--hidden-command-worker" in sys.argv:
    from modules.platform_services.elevated_background_command import run_worker
    raise SystemExit(run_worker(sys.argv))

if FIREWALL_SESSION_ARG in sys.argv:
    from modules.platform_services.firewall_session_worker import run_worker
    raise SystemExit(run_worker(sys.argv))

if LOCAL_GPO_FIREWALL_ARG in sys.argv:
    # UAC 提升后的隐藏入口只执行 LocalGPO 操作，不加载 Qt 或创建主窗口。
    from modules.platform_services.local_gpo_firewall import run_request_file

    raise SystemExit(run_request_file(sys.argv))

if KILL_PROCESSES_ARG in sys.argv:
    # UAC 提升后的隐藏入口只执行杀进程操作，不加载 Qt 或创建主窗口，
    # 避免用 cmd.exe 提权弹出黑色控制台窗口。
    from modules.platform_services.elevated_process_kill import run_kill_request_file

    raise SystemExit(run_kill_request_file(sys.argv))

if __name__ == "__main__":
    from modules.error_log_hooks import install_error_logging
    install_error_logging(APP_VERSION)

if __name__ == "__main__" and BACKGROUND_ARG in sys.argv:
    # 后台模式不加载主窗口、页面和设置模块；完整界面只在托盘或快捷命令主动打开时导入。
    sys.argv.remove(BACKGROUND_ARG)
    from modules.desktop_shell.background_bootstrap import run_background
    raise SystemExit(run_background())

from PySide6.QtCore import QSignalBlocker, QSize, Qt, QTimer
from PySide6.QtGui import QIcon, QColor, QPainter, QPalette
from PySide6.QtWidgets import QApplication, QComboBox, QFrame, QLabel, QMainWindow, QPushButton, QToolTip, QVBoxLayout, QWidget

# 导入界面、模块和控件
# ///////////////////////////////////////////////////////////////
from modules.widgets import CustomGrip
from modules.app_functions import AppFunctions
from modules.app_settings import Settings
from modules.config_manager import BASE_DIR, ConfigManager
from modules.config_manager import DownloadConfigManager
from modules.feature_policy import CAPABILITY_NETWORK_DOWNLOAD, FeaturePolicy
from modules.ui_functions import UIFunctions
from modules.app_settings import is_light_theme
from modules.ui_scale_manager import UiScaleManager
from modules.desktop_shell.initial_window_geometry import apply_initial_window_geometry
from modules.desktop_shell.initial_ui_scale import initial_ui_scale
from modules.desktop_shell.application_bootstrap import (
    SMOKE_TEST_ARG,
    app_icon_path,
    run_desktop_application,
)
from modules.main_pages.page_idle_reclaimer import PageIdleReclaimer
from modules.common_widgets.common_dialogs import ConfirmDialog, MessageDialog
from modules.dialog_theme import combo_popup_stylesheet, replace_light_theme_qss_icons
from modules.icon_utils import get_theme_icon
from modules.common_widgets import FloatingFeedback, install_tooltip_policy
from modules.common_widgets.toggle_switch import ToggleSwitch
from modules.portable_runtime import check_portable_directory_writable
# Qt 6 原生跟随各显示器的 Windows DPI，不再强制覆盖为 96 DPI。

# 设置为全局控件
# ///////////////////////////////////////////////////////////////
widgets = None


class MainWindow(QMainWindow):
    def __init__(self, runtime=None):
        QMainWindow.__init__(self)
        self.runtime = runtime
        from modules.display_privacy import DisplayPrivacy
        self.display_privacy = runtime.display_privacy if runtime else DisplayPrivacy(self)
        self._runtime_disposing = False
        self._window_control_hotkeys = None

        # 设置为全局控件
        # ///////////////////////////////////////////////////////////////
        # 常驻后台模式不会创建主窗口；生成 UI 仅在真正打开完整界面时导入。
        from modules.ui_main import Ui_MainWindow
        self.ui = Ui_MainWindow()
        self.ui.setupUi(self)
        global widgets
        widgets = self.ui
        # 结果反馈挂在主界面根容器上，设置页切换或取消返回后仍能保持可见。
        self.floating_feedback = FloatingFeedback(self.ui.styleSheet)
        # 统一 Tooltip 样式：在 QApplication 上安装事件过滤器，
        # 拦截所有 QEvent.ToolTip 并注入零内边距富文本，消除边距抖动。
        install_tooltip_policy(QApplication.instance())
        self.setMinimumSize(960, 600)
        self.config_manager = runtime.config_manager if runtime else ConfigManager()
        if runtime is not None:
            runtime.connect_startup_firewall_failure(self._on_startup_firewall_audit_failed)
        self.feature_policy = FeaturePolicy.from_config(self.config_manager.load())
        self._portable_directory_warning_pending = False
        writable, self._portable_directory_warning = check_portable_directory_writable(BASE_DIR)
        self._portable_directory_warning_pending = not writable
        self.download_service = None
        self.version_checker = None
        if self.feature_policy.allows(CAPABILITY_NETWORK_DOWNLOAD) and runtime is not None:
            self.download_service = runtime.download_service
            self.version_checker = runtime.version_checker
        elif self.feature_policy.allows(CAPABILITY_NETWORK_DOWNLOAD):
            # 兼容直接构造 MainWindow 的旧调用；正式启动统一经 ResidentRuntime 注入服务。
            from modules.download_services.aria2_downloader import Aria2Downloader
            from modules.version_services.version_checker import VersionChecker
            self.download_service = Aria2Downloader(DownloadConfigManager(), self)
            self.version_checker = VersionChecker(self.config_manager, self)
        self.settings_window = None
        self.settings_page = None
        self.quick_settings_page = None
        self._settings_page_idle_releasable = False
        self._theme_switching = False
        self.scale_manager = UiScaleManager(self.currentUiScale(), self.currentFontFamily(), self.currentFontSize())
        self.software_download_page = None
        self.software_update_page = None
        self._software_download_refresh_pending = False
        self._settings_return_page = None
        self.current_theme_name = self.currentThemeName()
        self._theme_stylesheet_cache = {}
        self._page_idle_reclaimer = PageIdleReclaimer(
            self._can_release_idle_page,
            self._release_idle_page,
            parent=self,
        )

        # 使用自定义标题栏；Mac 或 Linux 下可设为 False
        # ///////////////////////////////////////////////////////////////
        Settings.ENABLE_CUSTOM_TITLE_BAR = True

        # 应用名称
        # ///////////////////////////////////////////////////////////////
        title = "WinBox"
        description = "windows系统功能常用功能集合工具"
        # 应用文本
        self.setWindowTitle(title)
        self.setWindowIcon(QIcon(str(app_icon_path())))
        widgets.titleRightInfo.setText(description)
        widgets.creditsLabel.setText("")
        self._refresh_version_label()
        # 资源批次就地安装后由更新状态信号通知，右下角版本号立即显示新批次，无需重启。
        presenter = getattr(QApplication.instance(), "winbox_app_updates", None)
        if presenter is not None:
            presenter.stateChanged.connect(self._refresh_version_label)
            installed = getattr(presenter, "inplaceInstalled", None)
            if installed is not None:
                installed.connect(self._on_inplace_installed)
        # 132px 紧凑侧栏只保留 Logo；应用名和说明在展开后仍会被裁切，且与标题栏信息重复。
        widgets.titleLeftApp.hide()
        widgets.titleLeftDescription.hide()
        if self._portable_directory_warning_pending:
            QTimer.singleShot(0, self._show_portable_directory_warning)

        # 切换菜单
        # ///////////////////////////////////////////////////////////////
        widgets.toggleButton.clicked.connect(lambda: UIFunctions.toggleMenu(self, True))

        # 设置界面定义
        # ///////////////////////////////////////////////////////////////
        UIFunctions.uiDefinitions(self)
        # Logo 在主题加载后由 _apply_logo() 统一设置，确保不被 QSS 覆盖

        # 保存 ui_main.py 生成后的原始样式。
        # 设置窗口里的"默认主题"指的就是这套内嵌样式，不额外读取 themes 目录里的 qss 文件。
        self.default_theme_stylesheet = self.ui.styleSheet.styleSheet()
        self.current_base_stylesheet = self.default_theme_stylesheet
        # 侧栏图标语义必须在这里固定维护，不能从 ui_main.py 的历史模板样式推断。
        # 生成文件里 btn_software_download 的旧图标是循环箭头，但用户界面约定它必须是下载图标。
        # 每项依次保存：图标来源、标准显示尺寸。侧栏统一通过 setIcon() 绘制。
        self._sidebar_icon_specs = {
            "btn_software_download": (":/icons/images/icons/cil-cloud-download.png", 16),
            "btn_software_update": (":/icons/images/icons/cil-reload.png", 16),
            "btn_new": (":/icons/images/icons/cil-code.png", 18),
            "quickCommandBtn": (str(BASE_DIR / "images" / "icons" / "lucide-zap.svg"), 18),
            "settingBtn": (":/icons/images/icons/icon_settings.png", 18),
            "toggleButton": (":/icons/images/icons/icon_menu.png", 20),
        }
        # 亮色主题会在 AppFunctions.setThemeHack() 里修改这些运行时常量。
        # 切回“默认主题”时必须一起恢复，否则后续按钮高亮会继续使用上一套主题的颜色。
        self.default_runtime_styles = {
            "BTN_RIGHT_BOX_COLOR": Settings.BTN_RIGHT_BOX_COLOR,
            "MENU_SELECTED_STYLESHEET": Settings.MENU_SELECTED_STYLESHEET,
        }

        if self.feature_policy.allows(CAPABILITY_NETWORK_DOWNLOAD):
            self.setupSoftwareDownloadPage()
        self._setup_quick_launcher_shell()
        self.setupQuickLauncherButton()
        from modules.desktop_shell.cleanup_feature import CleanupFeature
        self.cleanup_feature = CleanupFeature(self)
        self.setupMainMenuText()
        self._setup_sidebar_text_labels()
        self._apply_host_mode_navigation()
        self._set_sidebar_compact(True)
        self.setupThemeToggleButton()
        from modules.desktop_shell.privacy_button import PrivacyTitleButton
        self._privacy_title_button = PrivacyTitleButton(self)

        # 按钮点击
        # ///////////////////////////////////////////////////////////////

        # 左侧菜单
        widgets.btn_software_download.clicked.connect(self.buttonClick)
        widgets.btn_software_update.clicked.connect(self.buttonClick)
        widgets.btn_new.clicked.connect(self.buttonClick)

        widgets.settingBtn.clicked.connect(self.buttonClick)
        self.quick_command_btn.clicked.connect(self.toggleQuickLauncher)
        self.theme_toggle_btn.clicked.connect(self.toggleMainTheme)
        self._init_proxy_toggle()

        # 标题栏设置按钮：原 rightbox 入口改为直接打开设置窗口，右侧扩展面板不再使用。
        widgets.settingsTopBtn.setToolTip("设置")
        widgets.settingsTopBtn.hide()
        # 设置入口已经移动到左侧主菜单；代理和主题按钮保留在标题栏最右侧窗口控制按钮旁。
        widgets.horizontalLayout_2.insertStretch(0, 1)
        widgets.extraRightBox.setVisible(False)
        widgets.extraRightBox.setMinimumWidth(0)
        widgets.extraRightBox.setMaximumWidth(0)

        # 先确定初始堆栈页，再应用主题。页面主题刷新依赖当前页，不能放在切换首页之前。
        if self.feature_policy.host_mode:
            self.setupSoftwareUpdatePage()
            widgets.stackedWidget.setCurrentWidget(widgets.software_update_page)
            self._update_sidebar_selection(widgets.btn_software_update)
        else:
            widgets.stackedWidget.setCurrentWidget(widgets.home)
        themeFile = self.currentThemeFile()
        self.applyThemeFile(themeFile or "")
        self.applyUiScale(self.scale_manager.global_scale, self.scale_manager.font_family, self.scale_manager.font_size)
        self.applyPageTheme()
        self._apply_logo()
        apply_initial_window_geometry(self)
        # 所有主题和页面样式准备完成后再显示，避免启动首帧露出亮色外壳和暗色页面的混合状态。
        self.show()
        self._start_window_control_hotkeys()
        # 首帧显示完成后再后台检查默认出站策略，绝不占用 Qt 主线程。
        self._firewall_start_timer = QTimer(self)
        self._firewall_start_timer.setSingleShot(True)
        self._firewall_start_timer.timeout.connect(self._start_startup_firewall_audit)
        self._firewall_start_timer.start(1200)
        # 首次启动检测：弹窗询问是否创建桌面快捷方式。发布冒烟测试必须跳过该
        # 用户交互，并且不能把测试运行产生的标记重新写入最终发布包。
        if SMOKE_TEST_ARG not in sys.argv:
            QTimer.singleShot(1500, self._check_first_launch)

    def _refresh_version_label(self):
        """右下角版本号附带当前资源批次；批次为 0 时保持只显示程序版本。"""
        presenter = getattr(QApplication.instance(), "winbox_app_updates", None)
        checker = getattr(presenter, "checker", None)
        revision = getattr(checker, "resource_revision", 0) or 0
        text = f"v{APP_VERSION}"
        if revision > 0:
            text += f"  (资源更新 {revision})"
        if widgets is not None and widgets.version.text() != text:
            widgets.version.setText(text)

    def _on_inplace_installed(self, _payload=None):
        """资源更新就地安装完成后刷新配置驱动的页面，不等待用户重启。

        参数：_payload 为安装结果字典，只用于匹配信号签名，不参与刷新判断。
        返回值：无。
        副作用：下一轮事件循环重读软件配置并重建下载列表；已创建的常用脚本页同步重载。
        调用限制：只由 AppUpdatePresenter.inplaceInstalled 触发，每个安装批次一次。
        """
        self.refreshSoftwareDownloadPage()
        self.refreshQuickSettingsPage()

    # 按钮点击
    # 在这里编写按钮点击后要执行的函数
    # ///////////////////////////////////////////////////////////////
    def buttonClick(self):
        # 获取被点击的按钮
        btn = self.sender()
        btnName = btn.objectName()

        # 主机模式下即使外部代码误触发旧下载按钮，也不能重新创建联网下载页面。
        if btnName == "btn_software_download" and not self.feature_policy.allows(CAPABILITY_NETWORK_DOWNLOAD):
            return

        if btnName in {"btn_software_download", "btn_software_update", "btn_new"}:
            from modules.settings_pages.settings_leave_guard import confirm_main_window_leave
            if not confirm_main_window_leave(self):
                return
            if self.settings_page is not None:
                self.settings_page.clear_category_selection()
            # settingBtn 位于 bottomMenu，不在 UIFunctions.resetStyle() 遍历的 topMenu 内；
            # 离开设置页时必须单独移除它的选中样式，否则下载页和设置按钮会同时显示选中。
            widgets.settingBtn.setStyleSheet(UIFunctions.deselectMenu(widgets.settingBtn.styleSheet()))

        # 显示首页
        if btnName == "btn_software_download":
            if not self._prepare_page_switch(widgets.home):
                return
            UIFunctions.fade_switch_stack(widgets.stackedWidget, widgets.home)
            # 主题切换期间隐藏页面不会立即重建；切换到前台后在这里补齐样式。
            self.applyPageTheme()
            self._update_sidebar_selection(widgets.btn_software_download)
            # 如果离开期间有软件配置变更，切换到下载页时立即执行延迟刷新。
            if getattr(self, "_software_download_needs_refresh", False):
                self._execute_software_download_reload()

        # 显示控件页面
        if btnName == "btn_software_update":
            if self.software_update_page is None:
                self.setupSoftwareUpdatePage()
            if not self._prepare_page_switch(widgets.software_update_page):
                return
            UIFunctions.fade_switch_stack(widgets.stackedWidget, widgets.software_update_page)
            # 更新页是延迟创建的，必须在加入当前堆栈后应用实际运行主题。
            self.applyPageTheme()
            self._update_sidebar_selection(widgets.btn_software_update)


        # 显示新页面
        if btnName == "btn_new":
            if self.quick_settings_page is None:
                self.setupQuickSettingsPage()
            if not self._prepare_page_switch(self.quick_settings_page):
                return
            UIFunctions.fade_switch_stack(widgets.stackedWidget, self.quick_settings_page)
            # 常用脚本页同样延迟创建，不能沿用构造期的默认暗色样式。
            self.applyPageTheme()
            self._update_sidebar_selection(widgets.btn_new)

        if btnName == "settingBtn":
            self.openSettingsWindow()

        # 打印按钮名称
        print(f'Button "{btnName}" pressed!')

    def currentThemeFile(self):
        theme_name = self.currentThemeName()
        theme_path = self.config_manager.theme_path(theme_name)
        if theme_path:
            return str(theme_path)
        return None

    def preferredThemeName(self, light_theme):
        # 主界面只提供亮色/暗色两个固定入口，避免用户在设置页面对一堆 QSS 文件。
        # 如果对应文件不存在，就回退到默认主题，保证程序还能正常启动。
        theme_name = "light.qss" if light_theme else "dark.qss"
        if self.config_manager.theme_path(theme_name):
            return theme_name
        return self.config_manager.DEFAULT_THEME_LABEL

    def currentThemeName(self):
        config = self.config_manager.load()
        return config.get("ui", "theme", fallback=self.config_manager.DEFAULT_THEME_LABEL)

    def currentUiScale(self):
        return initial_ui_scale(
            self.config_manager, self.screen(), persist=SMOKE_TEST_ARG not in sys.argv
        )

    def currentFontFamily(self):
        # 字体选择保存在 settings.ini 的 [ui] font。
        config = self.config_manager.load()
        return config.get("ui", "font", fallback="default")

    def currentFontSize(self):
        # 全局字体与控件统一缩放；旧 font_size 不再单独叠加。
        return UiScaleManager.BASE_FONT_PT

    def _init_proxy_toggle(self):
        """在标题栏保留原代理开关样式，改为控制主机模式。"""
        self.proxyLabel = QLabel(widgets.rightButtons)
        self.proxyLabel.setObjectName("proxyLabel")
        self.proxyLabel.setStyleSheet("font-size: 11px; padding: 0 4px;")

        self.proxyToggle = ToggleSwitch(widgets.rightButtons)
        self.proxyToggle.setObjectName("proxyToggleBtn")
        self.proxyToggle.setToolTip(
            "开启主机模式后隐藏联网下载、代理设置和下载设置，并停止加载下载引擎。\n"
            "软件更新和已有软件项的更新方案仍可使用。"
        )

        self.proxyToggle.setChecked(self.feature_policy.host_mode)
        self.proxyToggle.sync_knob()
        self.proxyToggle.clicked.connect(self._on_host_mode_toggle)

        widgets.horizontalLayout_2.insertWidget(0, self.proxyLabel)
        widgets.horizontalLayout_2.insertWidget(0, self.proxyToggle)
        self._apply_proxy_toggle_style()

    def _apply_proxy_toggle_style(self):
        """更新主机模式标签文字，并保持原开关的主题色和尺寸。"""
        is_light = is_light_theme(self.current_theme_name)
        self.proxyToggle.set_light_theme(is_light)
        text = "主机模式：开" if self.proxyToggle.isChecked() else "主机模式：关"
        self.proxyLabel.setText(text)
        scale = self.scale_manager
        font_pt = scale.pt(11) if scale is not None else 11
        padding = scale.px(4) if scale is not None else 4
        if is_light:
            self.proxyLabel.setStyleSheet(f"color: #555; font-size: {font_pt}pt; padding: 0 {padding}px;")
        else:
            self.proxyLabel.setStyleSheet(f"color: #aaa; font-size: {font_pt}pt; padding: 0 {padding}px;")

    def _on_host_mode_toggle(self, checked):
        """标题栏主机模式开关：持久化配置并立即重建受影响的界面和服务。"""
        if checked and not self._can_enable_host_mode():
            self.proxyToggle.blockSignals(True)
            self.proxyToggle.setChecked(False)
            self.proxyToggle.blockSignals(False)
            self.proxyToggle.sync_knob()
            self._apply_proxy_toggle_style()
            return
        config = self.config_manager.load()
        config["ui"]["host_mode"] = "true" if checked else "false"
        self.config_manager.save(config)
        self.feature_policy = FeaturePolicy.from_config(config)
        self._apply_proxy_toggle_style()
        self._apply_host_mode_change()

    def _can_enable_host_mode(self):
        """确认没有仍在使用联网下载服务的任务，避免切换时中断任务。"""
        if self.download_service is not None and self.download_service.active_tasks:
            MessageDialog(
                "暂时不能切换主机模式",
                "当前仍有下载任务。请先完成、暂停或取消下载任务，再开启主机模式。",
                self,
            ).exec()
            return False
        if self.version_checker is not None and self.version_checker.is_busy:
            MessageDialog(
                "暂时不能切换主机模式",
                "当前正在检测软件版本。请等待检测结束后再开启主机模式。",
                self,
            ).exec()
            return False
        return True

    def _apply_host_mode_navigation(self):
        """按功能策略显示或隐藏主侧栏入口；隐藏控件会由布局自动收拢。"""
        download_allowed = self.feature_policy.allows(CAPABILITY_NETWORK_DOWNLOAD)
        widgets.btn_software_download.setVisible(download_allowed)

    def _apply_host_mode_change(self):
        """在不重启程序的前提下应用主机模式，并重建受影响页面。"""
        if self.runtime is not None:
            self.runtime.config = self.config_manager.load()
        self._apply_host_mode_navigation()
        if self.feature_policy.host_mode:
            self._release_software_download_page()
            self._release_network_download_services()
            self.setupSoftwareUpdatePage()
            self.software_update_page.set_host_mode(True)
            if not self._prepare_page_switch(widgets.software_update_page):
                return
            UIFunctions.fade_switch_stack(widgets.stackedWidget, widgets.software_update_page)
            self._update_sidebar_selection(widgets.btn_software_update)
        else:
            self._ensure_network_download_services()
            self.setupSoftwareDownloadPage()
            if self.software_update_page is not None:
                self.software_update_page.set_host_mode(False)
            if not self._prepare_page_switch(widgets.home):
                return
            UIFunctions.fade_switch_stack(widgets.stackedWidget, widgets.home)
            self._update_sidebar_selection(widgets.btn_software_download)
        self._rebuild_settings_page_for_feature_policy()
        if self.feature_policy.host_mode:
            self.floating_feedback.show_mode_transition(
                "已进入主机模式",
                "联网下载、代理和下载设置已隐藏",
                self.scale_manager,
            )
        else:
            self.floating_feedback.show_mode_transition(
                "已退出主机模式",
                "联网下载、代理和下载设置已恢复",
                self.scale_manager,
            )

    def _rebuild_settings_page_for_feature_policy(self):
        """丢弃旧模式的嵌入设置页；下次打开或当前显示时按新策略重建。"""
        if self.settings_page is None:
            return
        was_current = widgets.stackedWidget.currentWidget() is self.settings_page
        widgets.stackedWidget.removeWidget(self.settings_page)
        self.settings_page.deleteLater()
        self.settings_page = None
        self.settings_window = None
        if was_current:
            self.setupSettingsPage()
            if not self._prepare_page_switch(self.settings_page):
                return
            UIFunctions.fade_switch_stack(widgets.stackedWidget, self.settings_page)
            self._update_sidebar_selection(widgets.settingBtn)

    def _ensure_network_download_services(self):
        """按需创建下载页依赖的 aria2 服务和版本检测器。"""
        if self.download_service is not None and self.version_checker is not None:
            return
        if self.runtime is not None:
            self.download_service = self.runtime.download_service
            self.version_checker = self.runtime.version_checker
            return
        from modules.download_services.aria2_downloader import Aria2Downloader
        from modules.version_services.version_checker import VersionChecker
        self.download_service = Aria2Downloader(DownloadConfigManager(), self)
        self.version_checker = VersionChecker(self.config_manager, self)

    def _release_network_download_services(self):
        """释放当前窗口持有的联网下载服务；活动任务已在切换前被拦截。"""
        if self.runtime is not None:
            self.runtime.release_network_download_services()
        else:
            if self.download_service is not None:
                self.download_service.stop()
                self.download_service.deleteLater()
            if self.version_checker is not None:
                self.version_checker.deleteLater()
        self.download_service = None
        self.version_checker = None

    def _release_software_download_page(self):
        """释放软件下载页控件树，避免主机模式继续占用下载表格和图标缓存。"""
        if self.software_download_page is None:
            return
        self.software_download_page.setParent(None)
        self.software_download_page.deleteLater()
        self.software_download_page = None

    def openSettingsWindow(self, page_name=None):
        # 记录进入设置前的主堆栈页。设置是嵌入页面，取消时必须回到用户原来的工作位置。
        current_page = widgets.stackedWidget.currentWidget()
        if current_page is not self.settings_page:
            self._settings_return_page = current_page
        created = self.settings_page is None
        if created:
            self.setupSettingsPage()
        else:
            self.settings_window.prepare_for_open()
        self._settings_page_idle_releasable = False
        # prepare_for_open() 会从磁盘回显配置；运行中的主窗口主题可能刚刚被外部切换，
        # 必须以当前主窗口主题覆盖设置页预览，避免出现主界面亮色而设置页暗色的混合状态。
        theme_changed = self.settings_window.theme_combo.currentText() != self.current_theme_name
        if theme_changed:
            self.settings_window.sync_runtime_theme(self.current_theme_name)
        # 新建宿主已同步一次 frame 样式；再次进入仅在运行主题实际变化时才重设 QSS。
        if theme_changed:
            self.settings_page._sync_frame_style()
        # 设置页也可能由下载页内部按钮打开，入口不一定经过 settingBtn.clicked。
        # 统一通过堆栈页刷新侧栏，避免只清理 topMenu 而遗留 bottomMenu 的选中态。
        if not self._prepare_page_switch(self.settings_page):
            return
        UIFunctions.fade_switch_stack(widgets.stackedWidget, self.settings_page)
        self._update_sidebar_selection(widgets.settingBtn)
        if page_name == "download" and hasattr(self.settings_window, "show_download_page"):
            self.settings_window.show_download_page()
        elif page_name == "proxy":
            self.settings_window.show_proxy_page()

    def returnFromSettings(self):
        """取消设置编辑后返回进入设置前的主页面。

        参数：无。返回值：无。
        副作用：切换主堆栈页并刷新侧栏选中态，不保存或修改任何设置配置。
        调用限制：仅连接 SettingsWindow.rejected；“确定”会发出 accepted，不能调用此方法。
        """
        target = self._settings_return_page
        if target is None or target is self.settings_page:
            if self.feature_policy.host_mode:
                self.setupSoftwareUpdatePage()
                target = widgets.software_update_page
            else:
                target = widgets.home
        self._settings_page_idle_releasable = True
        if not self._prepare_page_switch(target):
            return
        UIFunctions.fade_switch_stack(widgets.stackedWidget, target)
        # 已经完成返回，后续离开该页面时不应再因旧设置会话而永久禁止回收。
        self._settings_return_page = None
        # 返回按钮映射：home → 下载页按钮，其他页面 → 对应侧栏按钮
        return_button = {
            widgets.home: widgets.btn_software_download,
            getattr(self, "software_update_page", None): widgets.btn_software_update,
            getattr(self, "quick_settings_page", None): widgets.btn_new,
            self.cleanup_feature.page: self.cleanup_feature.button,
        }.get(
            target,
            widgets.btn_software_update if self.feature_policy.host_mode else widgets.btn_software_download,
        )
        self._update_sidebar_selection(return_button)
        self._show_settings_feedback("已取消更改", "cancel")

    def _on_settings_accepted(self):
        """记录设置已保存，使用户离开设置页后可参与空闲释放。"""
        self._settings_page_idle_releasable = True
        self._settings_return_page = None
        # 软件设置分享包可能带有 host_mode；保存后同步标题栏与页面策略，避免配置已写盘
        # 但当前会话仍沿用旧模式直到重启。
        saved_policy = FeaturePolicy.from_config(self.config_manager.load())
        if saved_policy.host_mode != self.feature_policy.host_mode:
            self.feature_policy = saved_policy
            self.proxyToggle.blockSignals(True)
            self.proxyToggle.setChecked(saved_policy.host_mode)
            self.proxyToggle.blockSignals(False)
            self.proxyToggle.sync_knob()
            self._apply_proxy_toggle_style()
            QTimer.singleShot(0, self._apply_host_mode_change)
        self._show_settings_feedback("设置已保存", "success")

    def _page_idle_key_for_widget(self, page):
        """返回堆栈页对应的可释放缓存键，普通下载主页不参与页面级回收。"""
        if page is self.cleanup_feature.page and page is not None:
            return "system_cleanup"
        if page is self.settings_page:
            return "settings"
        if page is self.quick_settings_page:
            return "quick_settings"
        if page is getattr(widgets, "software_update_page", None):
            return "software_update"
        return ""

    def _prepare_page_switch(self, target):
        """在切换堆栈页前更新可释放页面的活跃/空闲计时状态。

        参数：target 是即将显示的堆栈页面。
        返回值：True 表示允许切换，False 表示用户取消或保存失败。
        副作用：离开的可释放页面开始 15 分钟计时，进入的页面停止对应计时。
        """
        current = widgets.stackedWidget.currentWidget()
        if current is not target and target is not self.settings_page:
            from modules.settings_pages.settings_leave_guard import confirm_main_window_leave
            if not confirm_main_window_leave(self):
                return False
        if current is not target:
            previous_key = self._page_idle_key_for_widget(current)
            if previous_key:
                self._page_idle_reclaimer.deactivate(previous_key)
        target_key = self._page_idle_key_for_widget(target)
        if target_key:
            self._page_idle_reclaimer.activate(target_key)
        return True

    def _can_release_idle_page(self, key):
        """确认指定缓存页离开前台且没有未保存内容或后台任务。"""
        exports = getattr(self.runtime, "_log_export_service", None) if self.runtime else getattr(self, "log_export_service", None)
        if exports is not None and exports.active:
            return False
        current = widgets.stackedWidget.currentWidget()
        if key == "system_cleanup":
            return self.cleanup_feature.can_release()
        if key == "settings":
            return bool(
                self.settings_page is not None
                and current is not self.settings_page
                and self._settings_page_idle_releasable
            )
        if key == "software_update":
            return bool(
                self.software_update_page is not None
                and current is not getattr(widgets, "software_update_page", None)
                and self._settings_return_page is not getattr(widgets, "software_update_page", None)
                and not self.software_update_page.has_background_activity()
            )
        if key == "quick_settings":
            return bool(
                self.quick_settings_page is not None
                and current is not self.quick_settings_page
                and self._settings_return_page is not self.quick_settings_page
            )
        return False

    def _release_idle_page(self, key):
        """释放已离开 15 分钟的动态页面，下次进入时沿用原创建入口重建。

        参数：key 是 settings、software_update 或 quick_settings。
        返回值：无。
        副作用：移除堆栈中的动态页面控件并调用 deleteLater；不会修改任何用户配置。
        调用限制：必须先通过 _can_release_idle_page()，尤其设置页未保存时绝不允许调用。
        """
        if not self._can_release_idle_page(key):
            return
        if key == "system_cleanup":
            self.cleanup_feature.release()
            return
        if key == "settings":
            page = self.settings_page
            settings_window = self.settings_window
            widgets.stackedWidget.removeWidget(page)
            page.hide()
            page.setParent(None)
            page.deleteLater()
            if settings_window is not None:
                settings_window.hide()
                settings_window.deleteLater()
            self.settings_page = None
            self.settings_window = None
            self._settings_page_idle_releasable = False
            self._settings_return_page = None
            return
        if key == "software_update":
            page = self.software_update_page
            layout = widgets.software_update_page.layout()
            if layout is not None:
                layout.removeWidget(page)
            page.hide()
            page.setParent(None)
            page.deleteLater()
            self.software_update_page = None
            return
        if key == "quick_settings":
            page = self.quick_settings_page
            widgets.stackedWidget.removeWidget(page)
            page.hide()
            page.setParent(None)
            page.deleteLater()
            self.quick_settings_page = None
            return

    def _show_settings_feedback(self, text, kind):
        """显示设置操作的真实结果反馈。

        参数：text 是用户可见文字；kind 是 success 或 cancel。
        返回值：无。
        副作用：启动主窗口右下角的短暂上浮淡出动画，不修改配置。
        调用限制：只能由 SettingsWindow.accepted/rejected 等最终结果信号调用；普通按钮点击、
        校验失败和保存尚未完成时不能调用，避免给用户错误的成功暗示。
        """
        self.floating_feedback.show_feedback(text, kind, self.scale_manager)

    def applyThemeFile(self, theme_file):
        from modules.common_widgets.combo_box import popup_theme_transaction
        with popup_theme_transaction():
            if theme_file:
                self.current_theme_name = Path(theme_file).name
                stylesheet = self._load_theme_stylesheet(theme_file)
                self.current_base_stylesheet = stylesheet
                AppFunctions.setThemeHack(self)
                # QApplication.setStyleSheet 即使只放 QToolTip 规则，也会重新 polish 全部控件并造成长时间无响应。
                # 主窗口 QSS 已覆盖主界面，tooltip 使用调色板更新，不再设置应用级 QSS。
                self._apply_tooltip_palette(is_light_theme(self.current_theme_name))
            else:
                self.current_theme_name = self.config_manager.DEFAULT_THEME_LABEL
                self.applyDefaultTheme()
            # applyThemeFile 会整体替换 ui.styleSheet，而主窗口缩放规则也附加在同一个容器里。
            # 启动时 applyUiScale 会补回这层规则；运行中切换主题若漏掉它，侧栏布局会退回 Designer 的弹性尺寸。
            # 这里只重新追加现有缩放 QSS，不重复设置应用字体、不重建隐藏页面，保留主题切换加速效果。
            self.scale_manager.apply_main_window(self)
            self.applyPageTheme(force=True)
            self._refresh_theme_widgets()
            self.updateThemeToggleButton()
            self.refreshSidebarIcons()
            self._apply_logo()
            if hasattr(self, 'proxyToggle'):
                self._apply_proxy_toggle_style()
            if self.runtime:
                # 常驻模式下快捷命令窗口由 ResidentRuntime 持有，不会写入 self.quick_launcher。
                self.runtime.apply_quick_launcher_theme(self.current_theme_name)

    def _load_theme_stylesheet(self, theme_file):
        """读取并缓存主题 QSS，避免反复切换时重复访问磁盘。

        参数：theme_file 是主题 QSS 的绝对路径。
        返回值：主题完整 QSS；读取失败时返回空字符串。
        副作用：首次读取成功后写入内存缓存，不修改界面或配置。
        """
        path = str(Path(theme_file).resolve())
        cached = self._theme_stylesheet_cache.get(path)
        if cached is not None:
            return cached
        try:
            stylesheet = Path(path).read_text(encoding="utf-8")
        except OSError:
            return ""
        # 主题文件只负责页面/窗口整体视觉；公共复选框始终由单独片段在最后覆盖，避免
        # dark.qss、light.qss 和设置窗口各自维护一份容易漂移的 QCheckBox 规则。
        light_theme = is_light_theme(Path(path).name)
        if light_theme:
            # 主窗口此前没有走 dialog_theme 的图标反色步骤，light.qss 里的通用下拉箭头
            # 会保留浅色资源。运行时切换后尤其容易出现箭头没变、重启才恢复的现象。
            stylesheet = replace_light_theme_qss_icons(stylesheet)
        stylesheet = f"{stylesheet}\n\n{combo_popup_stylesheet(light_theme)}"
        self._theme_stylesheet_cache[path] = stylesheet
        return stylesheet

    @staticmethod
    def _apply_tooltip_palette(light_theme):
        """用调色板更新 tooltip 颜色，不触发 QApplication 全量样式重算。"""
        palette = QToolTip.palette()
        if light_theme:
            palette.setColor(QPalette.ToolTipBase, QColor("#ffffff"))
            palette.setColor(QPalette.ToolTipText, QColor("#333333"))
        else:
            palette.setColor(QPalette.ToolTipBase, QColor("#16181b"))
            palette.setColor(QPalette.ToolTipText, QColor("#ffffff"))
        QToolTip.setPalette(palette)

    def applyThemeName(self, theme_name):
        # 所有主题切换统一走这里：保存 settings.ini、应用 QSS、刷新新写页面的明暗样式。
        self.current_theme_name = theme_name
        config = self.config_manager.load()
        config["ui"]["theme"] = theme_name
        self.config_manager.save(config)
        if self.settings_window is not None and hasattr(self.settings_window, "theme_combo"):
            # 主窗口主题按钮也会同步设置页下拉框，但不能再次触发设置页预览信号，
            # 否则会形成“主窗口应用主题 -> 设置页预览 -> 主窗口再次应用主题”的重复链路。
            with QSignalBlocker(self.settings_window.theme_combo):
                self.settings_window.theme_combo.setCurrentText(theme_name)
            self.settings_window._appearance_ctrl.apply_theme_preview(theme_name)
            if self.settings_page is not None:
                self.settings_page._sync_frame_style()
        theme_path = self.config_manager.theme_path(theme_name)
        self.applyThemeFile(str(theme_path) if theme_path else "")

    def toggleMainTheme(self):
        """切换明暗主题，并阻止连续点击叠加多个全局 QSS 更新。

        参数：无。
        返回值：无。
        副作用：会写入主题配置并刷新当前可见页面；切换期间暂时禁用主题按钮。
        """
        if self._theme_switching:
            return
        self._theme_switching = True
        self.theme_toggle_btn.setEnabled(False)
        try:
            # 灯泡亮表示亮色主题，灯泡暗表示暗色主题。
            is_light = is_light_theme(self.current_theme_name)
            self.applyThemeName(self.preferredThemeName(not is_light))
        except Exception:
            self._theme_switching = False
            self.theme_toggle_btn.setEnabled(True)
            raise

        def finish_theme_switch():
            self._theme_switching = False
            self.theme_toggle_btn.setEnabled(True)

        # 让 Qt 完成当前轮样式和重绘事件后再接受下一次切换，避免连续点击排队卡顿。
        QTimer.singleShot(300, finish_theme_switch)

    def applyDefaultTheme(self):
        # 恢复 ui_main.py 自带的样式，供设置窗口里的"默认主题"使用。
        Settings.BTN_RIGHT_BOX_COLOR = self.default_runtime_styles["BTN_RIGHT_BOX_COLOR"]
        Settings.MENU_SELECTED_STYLESHEET = self.default_runtime_styles["MENU_SELECTED_STYLESHEET"]
        # 默认主题来自生成的 ui_main.py，不能手改。运行时在末尾追加公共片段，使默认、
        # 深色、亮色三种主题的复选框都服从同一套规则。
        self.current_base_stylesheet = (
            f"{self.default_theme_stylesheet}\n\n{combo_popup_stylesheet(False)}"
        )
        # 主窗口主题始终设置在 ui.styleSheet 容器，不清空 QApplication 样式，避免默认主题
        # 切换时额外触发全控件 polish；tooltip 已由调色板单独管理。

    def applyUiScale(self, scale, font_family=None, font_size=None):
        # 主窗口接收设置窗口的缩放预览，也会在启动和主题切换后重新应用。
        # 第一版优先处理全局字体和 PyDracula 菜单运行时宽度，旧模板里写死的个别控件后续逐步接入。
        self.scale_manager = UiScaleManager(
            scale,
            font_family or self.currentFontFamily(),
            font_size if font_size is not None else self.currentFontSize(),
        )
        self.scale_manager.apply_application_font(QApplication.instance())
        self.scale_manager.apply_runtime_settings()
        self.scale_manager.apply_main_window(self)
        self._apply_title_bar_scale()
        self.cleanup_feature.refresh_scale()
        if self.software_download_page is not None:
            self.software_download_page.scale_manager = self.scale_manager
            self.software_download_page.apply_scale()
        if self.software_update_page is not None:
            self.software_update_page.scale_manager = self.scale_manager
            self.software_update_page.apply_scale()
        if self.quick_settings_page is not None:
            self.quick_settings_page.scale_manager = self.scale_manager
            self.quick_settings_page.apply_scale()
        # 快捷命令是独立顶层窗口，不继承主窗口的 QSS；字体或缩放变更后需要单独重套样式。
        if self.runtime:
            self.runtime.apply_quick_launcher_theme(self.current_theme_name)

    def _apply_title_bar_scale(self):
        """让标题栏右侧按钮和代理标签跟随界面缩放。"""
        scale = self.scale_manager
        if scale is None:
            return
        if hasattr(self, "_privacy_title_button"):
            self._privacy_title_button.refresh()
        if hasattr(self, "theme_toggle_btn"):
            self.theme_toggle_btn.setFixedSize(scale.px(28), scale.px(28))
            self.theme_toggle_btn.setIconSize(QSize(scale.px(20), scale.px(20)))
        if hasattr(self, "proxyToggle"):
            self.proxyToggle.setFixedSize(scale.px(40), scale.px(22))
        for obj_name in ("settingsTopBtn", "minimizeAppBtn", "maximizeRestoreAppBtn", "closeAppBtn"):
            btn = getattr(widgets, obj_name, None)
            if btn is not None:
                btn.setFixedSize(scale.px(28), scale.px(28))
                # 标题栏图标共用逻辑尺寸，不能继续沿用旧关闭位图的 11px。
                icon_side = scale.px(20)
                btn.setIconSize(QSize(icon_side, icon_side))
        if hasattr(self, "proxyLabel"):
            self._apply_proxy_toggle_style()

    def setupSoftwareDownloadPage(self):
        """创建软件下载页；后台模式不会执行本方法，因此延迟导入页面模块。"""
        if not self.feature_policy.allows(CAPABILITY_NETWORK_DOWNLOAD):
            return
        if self.software_download_page is not None:
            return
        self._ensure_network_download_services()
        from modules.main_pages.software_download_page import SoftwareDownloadPage
        # ui_main.py 里的 home 页原本是 PyDracula 演示 Logo。
        # 这里不修改生成文件，而是在运行时清空 home 页布局并挂载 WinBox 自己的软件下载页面。
        widgets.home.setStyleSheet("background-image: none; background: transparent;")
        for child in widgets.home.findChildren(QWidget):
            child.hide()
            child.setParent(None)
            child.deleteLater()
        layout = widgets.home.layout()
        if layout is None:
            layout = QVBoxLayout(widgets.home)
            layout.setContentsMargins(0, 0, 0, 0)
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self.software_download_page = SoftwareDownloadPage(
            widgets.home,
            open_settings_callback=self.openSettingsWindow,
            scale_manager=self.scale_manager,
            download_service=self.download_service,
            version_checker=self.version_checker,
            software_item_dialog_factory=self._create_software_item_dialog,
        )
        layout.addWidget(self.software_download_page)
        self._connect_download_page_signals()
        # 模式切换时新下载页可能尚未成为当前堆栈页；必须强制刷新，避免先显示默认暗色。
        self.software_download_page.set_light_theme(is_light_theme(self.current_theme_name), force=True)

    def _connect_download_page_signals(self):
        """连接下载页和后台服务信号，只在下载页实际创建后执行一次。"""
        page = self.software_download_page
        if page is None or self.download_service is None or self.version_checker is None:
            return
        self.download_service.taskStatusChanged.connect(page._on_task_status_changed)
        self.download_service.taskCompleted.connect(page._on_task_completed)
        self.download_service.taskFailed.connect(page._on_task_failed)
        self.download_service.engineError.connect(
            lambda msg, target=page: target._append_info(f"[引擎] {msg}")
        )
        if hasattr(page, "version_checker"):
            self.version_checker.checkCompleted.connect(page._on_check_result)
            self.version_checker.checkFailed.connect(page._on_check_failed)
            self.version_checker.allChecksCompleted.connect(page._on_all_checks_completed)
            self.version_checker.checkRetrying.connect(page._on_check_retrying)

    def setupSoftwareUpdatePage(self):
        """首次进入更新页时创建真实页面并触发包扫描。

        参数：无。返回值：无。
        副作用：清理 Designer 占位内容、创建 SoftwareUpdatePage，并在其构造流程中读取更新配置。
        调用限制：此方法可重复调用，但只会创建一次，避免离开再进入页面时重复扫描下载目录。
        """
        if self.software_update_page is not None:
            return
        from modules.main_pages.software_update_page import SoftwareUpdatePage
        # ui_main.py 已有 software_update_page 占位页；这里运行时挂载真正的软件更新页面。
        widgets.software_update_page.setStyleSheet("background-image: none; background: transparent;")
        for child in widgets.software_update_page.findChildren(QWidget):
            child.hide()
            child.setParent(None)
            child.deleteLater()
        layout = widgets.software_update_page.layout()
        if layout is None:
            layout = QVBoxLayout(widgets.software_update_page)
            layout.setContentsMargins(0, 0, 0, 0)
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self.software_update_page = SoftwareUpdatePage(
            widgets.software_update_page,
            scale_manager=self.scale_manager,
            software_item_dialog_factory=self._create_software_item_dialog,
            runtime=self.runtime,
            host_mode=self.feature_policy.host_mode,
        )
        layout.addWidget(self.software_update_page)
        # 主机模式首次启动时更新页在设为当前页前已创建，强制应用当前主题。
        self.software_update_page.set_light_theme(is_light_theme(self.current_theme_name), force=True)

    def _create_software_item_dialog(self, config_manager, item_data, parent):
        """创建软件下载项编辑弹窗，供主页面通过回调打开设置域弹窗。

        参数：config_manager 是软件配置管理器；item_data 是新建或编辑数据；parent 是父窗口。
        返回值：SoftwareItemDialog 实例。
        副作用：只创建弹窗，不执行 exec()，不保存配置。
        """
        from modules.settings_pages.software_item_dialog import SoftwareItemDialog

        return SoftwareItemDialog(
            config_manager,
            item_data,
            parent,
            host_mode=self.feature_policy.host_mode,
        )

    def setupSettingsPage(self):
        """创建并挂载主窗口内嵌设置页面。

        参数：无。
        返回值：无。
        副作用：创建 SettingsPageHost，复用 SettingsWindow 的配置和保存逻辑，并加入主窗口堆栈。
        """
        if self.settings_page is not None:
            return
        from modules.settings_pages.settings_page_host import SettingsPageHost
        self.settings_page = SettingsPageHost(self, widgets.pagesContainer)
        self.settings_window = self.settings_page.settings_window
        # uiAppearanceChanged 已携带缩放、字体和字号完整参数。
        # 不再连接只带缩放值的旧信号，避免一次滑块变化完整刷新主窗口两次。
        self.settings_window.uiAppearanceChanged.connect(self.applyUiScale)
        # 设置页预览或取消主题时同步主窗口；applyThemeFile 不写配置，不改变确定/取消语义。
        self.settings_window.themeChanged.connect(self.applyThemeFile)
        self.settings_window.rejected.connect(self.returnFromSettings)
        self.settings_window.accepted.connect(self._on_settings_accepted)
        self.settings_window.softwareItemsChanged.connect(self.refreshSoftwareDownloadPage)
        self.settings_window.downloadConfigChanged.connect(self.refreshDownloadConfig)
        self.settings_window.updateOptionsChanged.connect(self.refreshUpdateOptions)
        self.settings_window.proxyConfigChanged.connect(self.refreshProxyState)
        self.settings_window.quickSettingsChanged.connect(self.refreshQuickSettingsPage)
        self.settings_window.commandItemsChanged.connect(self.refreshQuickLauncher)
        self.settings_window.shortcutFilesChanged.connect(self.refreshQuickLauncher)
        self.settings_window.launcherHotkeyChanged.connect(self.applyLauncherHotkey)
        if self.runtime:
            self.settings_window.runtimeSettingsChanged.connect(self.runtime.apply_settings)
        widgets.stackedWidget.addWidget(self.settings_page)
        self.settings_page.hide()

    def setupQuickSettingsPage(self):
        """首次进入时创建并挂载主窗口内嵌的常用脚本堆栈页面。

        参数：无。返回值：无。
        副作用：创建 QuickSettingsMainPage 并加入主窗口堆栈；首次创建会读取常用脚本配置。
        调用限制：可重复调用但只会创建一次，避免每次切换页面都重建控件和读取配置。
        """
        if self.quick_settings_page is not None:
            return
        from modules.quick_settings.quick_settings_main_page import QuickSettingsMainPage
        self.quick_settings_page = QuickSettingsMainPage(
            widgets.pagesContainer,
            scale_manager=self.scale_manager,
        )
        widgets.stackedWidget.addWidget(self.quick_settings_page)
        self.quick_settings_page.hide()


    def refreshSoftwareDownloadPage(self):
        """在设置保存完成后异步刷新软件下载列表。

        参数：无。返回值：无。
        副作用：下一轮事件循环重新读取软件配置、重建下载行并清空版本检测缓存。
        调用限制：由 softwareItemsChanged 或就地安装完成后触发；同一轮内的重复保存会合并，
        避免“确定”按钮等待几十个表格单元格控件创建完成。缩放已由设置页实时预览，
        此处不能重复 apply_scale()。
        """
        if self.software_download_page is None or self._software_download_refresh_pending:
            return
        self._software_download_refresh_pending = True
        QTimer.singleShot(0, self._reload_software_download_page)

    def _reload_software_download_page(self):
        """执行已排队的软件列表刷新。如果下载页不在前台则延迟到切换过去时再执行。"""
        self._software_download_refresh_pending = False
        if self.software_download_page is None:
            return
        # 如果下载页不在当前堆栈，标记为需要刷新，切换过去时再执行。
        current_page = widgets.stackedWidget.currentWidget()
        if current_page is not widgets.home:
            self._software_download_needs_refresh = True
            return
        self._execute_software_download_reload()

    def _execute_software_download_reload(self):
        """实际执行软件列表刷新：重建行并清空版本检测缓存。"""
        self._software_download_needs_refresh = False
        if self.software_download_page is None:
            return
        self.software_download_page.reload_items()
        if hasattr(self.software_download_page, "version_checker") and self.software_download_page.version_checker:
            self.software_download_page.version_checker.invalidate_cache()

    def refreshDownloadConfig(self):
        """刷新下载配置，并立即同步运行中 aria2 的总下载限速。

        返回值：无。
        副作用：刷新软件下载页的代理状态；aria2 已就绪时通过本机 RPC 更新总限速，
        未启动时仅保存配置，待下次启动自动应用。
        """
        if self.software_download_page is not None:
            self.software_download_page._auto_action_coordinator.refresh_settings()
            self.software_download_page.refresh_proxy_state()
        config = DownloadConfigManager().load()
        from modules.download_services.compatibility_mode import (
            effective_total_download_limit_mbps,
        )
        limit_mbps = effective_total_download_limit_mbps(config)
        if self.download_service:
            self.download_service.set_total_download_limit_mbps(limit_mbps)

    def refreshProxyState(self):
        """只刷新当前下载页的代理状态，不重建软件列表。"""
        self.refreshDownloadConfig()

    def refreshQuickSettingsPage(self):
        """设置窗口保存常用脚本后，立即刷新主窗口中的快捷设置页面。"""
        if self.quick_settings_page is not None:
            self.quick_settings_page.reload_items()

    def _setup_quick_launcher_shell(self):
        """启动快捷启动的托盘和全局热键控制器。

        参数：无。返回值：无。
        副作用：创建托盘和全局热键服务、读取并注册用户快捷键；不创建快捷启动弹窗。
        调用限制：弹窗本身会在首次点击侧栏按钮或触发全局热键时由 _ensure_quick_launcher()
        延迟创建。这样不影响热键可用性，同时避免首帧读取并构建隐藏的命令和文件列表。
        """
        if self.runtime:
            self.runtime.attach_main_window(self)
            return
        # 无运行时只用于发布冒烟测试。不能在这里恢复旧的托盘/热键实现，否则主窗口
        # 又会重新持有常驻资源，也会让测试意外注册系统热键。
        return

    def _ensure_quick_launcher(self):
        """从常驻运行时取得按需创建的快捷启动弹窗。

        参数：无。返回值：有 ResidentRuntime 时返回可复用快捷启动弹窗，否则返回 None。
        副作用：首次调用会由常驻运行时读取快捷命令和常用文件配置并创建弹窗。
        调用限制：主窗口不持有快捷启动弹窗；无运行时的发布冒烟构造不能调用本方法创建窗口。
        """
        if self.runtime:
            return self.runtime.quick_feature().ensure_dialog()
        return None

    def setupQuickLauncherButton(self):
        """在左侧设置入口上方添加快捷命令按钮。

        按钮图标和侧栏布局由 refreshSidebarIcons() 统一设置；点击复用快捷弹窗切换入口。
        """
        self.quick_command_btn = QPushButton(widgets.bottomMenu)
        self.quick_command_btn.setObjectName("quickCommandBtn")
        self.quick_command_btn.setMinimumSize(0, 45)
        self.quick_command_btn.setCursor(Qt.PointingHandCursor)
        self.quick_command_btn.setProperty("_menuText", "快捷命令")
        self.quick_command_btn.setText("快捷命令")
        self.ui.quickCommandBtn = self.quick_command_btn
        self._style_quick_command_button()
        widgets.verticalLayout_9.insertWidget(0, self.quick_command_btn)


    def _style_quick_command_button(self):
        """清理快捷命令按钮的模板样式，图标由 refreshSidebarIcons() 统一设置。"""
        self.quick_command_btn.setIcon(QIcon())
        self.quick_command_btn.setStyleSheet("")

    def toggleQuickLauncher(self):
        """由 Windows 全局热键显示或隐藏置顶快捷启动弹窗。"""
        if self.runtime:
            self.runtime.toggle_quick_launcher()

    def refreshQuickLauncher(self):
        """命令或常用文件配置保存后重新读取快捷弹窗数据。"""
        if self.runtime:
            self.runtime.refresh_quick_launcher()

    def applyLauncherHotkey(self, sequence_text, notify_failure=True):
        """注册用户配置的快捷键，失败时回退到 Alt+Shift+Space 并修正配置。

        输入参数：sequence_text 是设置页保存的一组快捷键；notify_failure 控制启动阶段是否弹窗。
        返回值：实际生效的快捷键文本。
        副作用：更新 Windows 全局热键注册；注册失败时只启用临时备用键，不覆盖用户保存值。
        """
        if self.runtime:
            return self.runtime.apply_launcher_hotkey(sequence_text)
        return ""

    def exitApplication(self):
        """托盘"退出 WinBox"的唯一显式退出入口。"""
        if self.runtime:
            self.runtime.exit_application()
            return
        QApplication.instance().quit()

    def _check_first_launch(self):
        """首次启动检测：弹窗询问是否在桌面创建 WinBox 快捷方式。

        标记文件 config/.first_launch_done 存在时跳过。创建或跳过都会写入标记，
        后续启动不再弹窗。
        """
        from modules.config_manager import CONFIG_DIR
        marker = CONFIG_DIR / ".first_launch_done"
        if marker.exists():
            return
        # 写入标记，即使用户取消也不再弹窗
        try:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("", encoding="utf-8")
        except OSError:
            return
        dialog = ConfirmDialog(
            "桌面快捷方式",
            "是否在桌面创建 WinBox 快捷方式？\n\n方便从桌面或开始菜单快速启动 WinBox。",
            self,
        )
        if dialog.exec():
            self._create_desktop_shortcut_from_main()

    def _create_desktop_shortcut_from_main(self):
        """从主窗口创建桌面快捷方式（首次启动弹窗使用）。"""
        from modules.platform_services.windows_shortcuts import create_winbox_shortcut
        create_winbox_shortcut()

    def refreshUpdateOptions(self):
        """更新显示位置配置变化后，重新扫描更新包并刷新标签和缩放。"""
        if self.software_update_page is not None:
            self.software_update_page.scan_packages()
            self.software_update_page.apply_scale()

    def setupMainMenuText(self):
        """设置侧栏菜单按钮的文字（从英语默认改为中文）和提示。"""
        texts = {
            "btn_software_download": "软件下载",
            "btn_software_update": "软件更新",
            "btn_new": "常用脚本",
            "quickCommandBtn": "快捷命令",
            "settingBtn": "设置",
        }
        for obj_name, text in texts.items():
            btn = getattr(widgets, obj_name, None)
            if btn:
                # _menuText 是侧栏展开时恢复文字的唯一来源。
                # 折叠状态会把按钮 text 清空，避免 Qt 因文字被裁切自动弹出混乱 tooltip。
                btn.setProperty("_menuText", text)
                btn.setText(text)
        # 右上角最小化、最大化、关闭按钮是常识图标，不再显示提示词。
        for obj_name in ("minimizeAppBtn", "maximizeRestoreAppBtn", "closeAppBtn"):
            btn = getattr(widgets, obj_name, None)
            if btn:
                btn.setToolTip("")

        # 旧模板默认侧栏宽度可能就是 60px；此时必须初始化就清空文字，
        # 否则第一次悬停仍会触发 Qt 的裁切文字自动提示。
        if widgets.leftMenuBg.width() <= 60:
            for obj_name in texts:
                btn = getattr(widgets, obj_name, None)
                if btn:
                    btn.setText("")

    def _on_sidebar_animation_finished(self, expanded):
        """在宽度动画结束后切换文本布局，避免展开过程中文字被压缩。"""
        scale = self.scale_manager
        self.ui.leftMenuBg.setFixedWidth(scale.px(scale.NAV_EXPANDED_WIDTH if expanded else scale.CHROME_EDGE))
        self._set_sidebar_compact(not expanded)
        if self.quick_settings_page is not None and self.quick_settings_page.isVisible():
            self.quick_settings_page.set_sidebar_resizing(False)

    def _setup_sidebar_text_labels(self):
        """为侧栏入口创建固定图标层和可展开文字标签。

        图标和文字都由按钮内部的 QLabel 绘制：图标固定在折叠栏中心，
        文字仅在展开完成后显示。侧栏宽度动画不会参与图标布局计算。
        副作用：为各菜单按钮创建 QLabel 子控件，不写入配置或文件。
        """
        self._sidebar_text_labels = {}
        self._sidebar_icon_labels = {}
        for object_name, (_, icon_size) in self._sidebar_icon_specs.items():
            button = getattr(widgets, object_name, None)
            if button is None:
                continue
            icon_label = QLabel(button)
            icon_label.setObjectName("sidebarMenuIcon")
            icon_label.setAttribute(Qt.WA_TransparentForMouseEvents)
            icon_label.setAlignment(Qt.AlignCenter)
            side = self.scale_manager.px(icon_size)
            icon_label.setGeometry((self.scale_manager.px(self.scale_manager.CHROME_EDGE) - side) // 2, 0, side, self.scale_manager.nav_row_height())
            icon_label.show()
            self._sidebar_icon_labels[button] = icon_label

            if object_name == "toggleButton":
                continue
            text = str(button.property("_menuText") or "")
            if not text:
                continue
            label = QLabel(text, button)
            label.setObjectName("sidebarMenuText")
            label.setProperty("sidebarMenuText", True)
            label.setAttribute(Qt.WA_TransparentForMouseEvents)
            label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            label.hide()
            self._sidebar_text_labels[button] = label

    def _set_sidebar_compact(self, compact):
        """切换侧栏按钮的折叠布局和文字显示。

        参数：compact 为 True 时仅显示居中图标；False 时显示左侧图标和菜单文字。
        副作用：修改侧栏按钮动态属性和文本，并重新 polish 按钮以应用主题 QSS。
        """
        self._sidebar_compact = bool(compact)
        for object_name in self._sidebar_icon_specs:
            button = getattr(widgets, object_name, None)
            if button is None:
                continue
            # 按钮始终保持空图标和空文字，避免 Qt 重新布局图标。
            button.setText("")
            # 折叠时没有可见文字，鼠标悬停提示入口名称；展开后由右侧标签承担说明。
            if compact:
                tooltip = "展开侧栏" if object_name == "toggleButton" else str(
                    button.property("_menuText") or ""
                )
                button.setToolTip(tooltip)
            else:
                button.setToolTip("")
            label = getattr(self, "_sidebar_text_labels", {}).get(button)
            if label is None:
                continue
            if compact:
                label.hide()
            else:
                # 图标区域结束于 48px，标签占用右侧剩余空间且不覆盖按钮图标。
                scale = self.scale_manager
                label.setGeometry(scale.px(48), 0, max(1, scale.px(scale.NAV_EXPANDED_WIDTH - 48 - 6)), scale.nav_row_height())
                label.show()

    def _update_sidebar_selection(self, active_button):
        """轻量侧栏选中态切换，只更新前一个和当前按钮（最多 2 个），不刷新图标。

        参数：active_button 是当前页面对应的侧栏按钮。
        副作用：只更新前一个和当前按钮的 sidebarSelected 属性，不遍历全部按钮。
        """
        prev = getattr(self, "_last_active_sidebar_button", None)
        if prev is active_button:
            return
        self._last_active_sidebar_button = active_button
        # 只收集需要更新的按钮（前一个 + 当前）
        to_update = []
        for btn in (prev, active_button):
            if btn is not None and btn not in to_update:
                to_update.append(btn)
        for button in to_update:
            selected = button is active_button
            if bool(button.property("sidebarSelected")) != selected:
                button.setProperty("sidebarSelected", selected)
                button.style().unpolish(button)
                button.style().polish(button)
                button.update()
            label = getattr(self, "_sidebar_text_labels", {}).get(button)
            if label is not None and bool(label.property("sidebarSelected")) != selected:
                label.setProperty("sidebarSelected", selected)
                label.style().unpolish(label)
                label.style().polish(label)
                label.update()

    def _set_sidebar_selected_button(self, active_button):
        """标记当前页面对应的侧栏入口，由主题 QSS 绘制选中圆角背景。

        参数：active_button 是当前页面入口按钮；没有对应入口时传入 None。
        副作用：更新所有侧栏按钮的 sidebarSelected 动态属性，不创建额外覆盖控件。
        """
        # 全量刷新通常发生在启动和主题切换。同步轻量切换器的旧按钮记录，
        # 否则首次点击其他页面时只会选中新按钮，启动页按钮不会被取消选中。
        self._last_active_sidebar_button = active_button
        for object_name in self._sidebar_icon_specs:
            button = getattr(widgets, object_name, None)
            if button is None:
                continue
            selected = button is active_button
            # QSS 动态属性本身不会自动触发重绘，只在选中状态实际变化时重新 polish。
            if bool(button.property("sidebarSelected")) != selected:
                button.setProperty("sidebarSelected", selected)
                button.style().unpolish(button)
                button.style().polish(button)
                button.update()
            label = getattr(self, "_sidebar_text_labels", {}).get(button)
            if label is not None and bool(label.property("sidebarSelected")) != selected:
                label.setProperty("sidebarSelected", selected)
                label.style().unpolish(label)
                label.style().polish(label)
                label.update()

    def setupThemeToggleButton(self):
        # 不修改 ui_main.py 生成文件，运行时把主题切换按钮插到标题栏右侧按钮区。
        self.theme_toggle_btn = QPushButton(widgets.rightButtons)
        self.theme_toggle_btn.setObjectName("themeToggleBtn")
        self.theme_toggle_btn.setMinimumSize(28, 28)
        self.theme_toggle_btn.setMaximumSize(28, 28)
        self.theme_toggle_btn.setCursor(Qt.PointingHandCursor)
        self.theme_toggle_btn.setText("")
        self.theme_toggle_btn.setIconSize(QSize(20, 20))
        widgets.horizontalLayout_2.insertWidget(0, self.theme_toggle_btn)
        self.updateThemeToggleButton()

    def _apply_logo(self):
        """用绝对路径设置左上角 Logo。"""
        logo_file = "WB_Cyan_40.png" if is_light_theme(self.current_theme_name) else "WB_Blue_40.png"
        logo_path = BASE_DIR / "images" / "images" / "WB_Logo" / logo_file
        logo_path = logo_path.as_posix()
        self.ui.topLogo.setStyleSheet(
            f'border-image: url("{logo_path}") 0 0 0 0 stretch stretch;'
            "background-color: transparent;"
        )

    def updateThemeToggleButton(self):
        if hasattr(self, "_privacy_title_button"):
            self._privacy_title_button.refresh()
        if not hasattr(self, "theme_toggle_btn"):
            return
        is_light = "light" in str(self.current_theme_name or "").lower()
        icon_name = "cil-sun.png" if is_light else "cil-moon.png"
        icon_path = str(BASE_DIR / "images" / "icons" / icon_name)
        self.theme_toggle_btn.setIcon(get_theme_icon(icon_path, is_light))
        self.theme_toggle_btn.setToolTip("切换到暗色主题" if is_light else "切换到亮色主题")

    def applyPageTheme(self, force=False):
        """刷新已创建页面的主题样式。

        参数：force 为 True 时刷新所有已创建页面，供低频主题切换使用；False 时仅刷新
        当前页面，供普通页面切换使用。此前主题切换只更新前台页面，隐藏页可能保留旧 QSS，
        随后又因内部缓存跳过重套，造成部分下拉箭头和弹出视图显示旧主题。
        返回值：无。副作用：会重设目标页面 QSS 和图标，不修改配置。
        """

        light = is_light_theme(self.current_theme_name)
        self.cleanup_feature.refresh_theme(force)
        current_page = widgets.stackedWidget.currentWidget()
        if self.software_download_page is not None and (force or current_page is widgets.home):
            self.software_download_page.set_light_theme(light, force=force)
        if self.software_update_page is not None and (force or current_page is widgets.software_update_page):
            self.software_update_page.set_light_theme(light, force=force)
        if self.quick_settings_page is not None and (force or current_page is self.quick_settings_page):
            self.quick_settings_page.set_light_theme(light, force=force)

    def _refresh_theme_widgets(self):
        """只刷新独立下拉弹出视图；普通控件由原生 QSS 变更更新。"""
        from modules.common_widgets.combo_box import CommonComboBox
        light=is_light_theme(self.current_theme_name)
        processed=set()
        for root in (self,self.settings_window):
            if root is None:continue
            for combo in root.findChildren(QComboBox):
                if isinstance(combo,CommonComboBox):
                    combo.set_light_theme(light)
                    continue
                view=combo.view()
                for target in (view,view.viewport(),view.window()):
                    if id(target) in processed:continue
                    processed.add(id(target))
                    style=target.style()
                    style.unpolish(target);style.polish(target)
                    QWidget.update(target)

    def refreshSidebarIcons(self):
        """按当前主题刷新侧栏图标和选中状态。

        侧栏不再使用 QSS background-image：折叠和展开都由 QPushButton 的标准图标布局处理，
        亮色主题通过 get_theme_icon() 返回深色图标，避免生成临时图片文件。
        """
        is_light = is_light_theme(self.current_theme_name)
        for obj_name, (icon_path, icon_size) in self._sidebar_icon_specs.items():
            btn = getattr(widgets, obj_name, None)
            if btn is None:
                continue
            themed_icon = get_theme_icon(icon_path, is_light,
                                         dark_color=btn.property("_sidebarDarkIconColor"))
            # 仅在旧模板内联样式残留时清除，避免每次主题切换重复触发按钮样式重算。
            if btn.styleSheet():
                btn.setStyleSheet("")
            btn.setIcon(QIcon())
            icon_label = getattr(self, "_sidebar_icon_labels", {}).get(btn)
            if icon_label is not None:
                side = self.scale_manager.px(icon_size)
                icon_label.setPixmap(themed_icon.pixmap(QSize(side, side)))
                icon_label.setGeometry((self.scale_manager.px(self.scale_manager.CHROME_EDGE) - side) // 2, 0, side, self.scale_manager.nav_row_height())
                icon_label.show()

        # 刷新后只恢复当前堆栈页对应的主菜单选中态，避免重复追加选中 QSS。
        current_page = widgets.stackedWidget.currentWidget()
        active_button = {
            widgets.home: widgets.btn_software_download,
            widgets.software_update_page: widgets.btn_software_update,
            self.quick_settings_page: widgets.btn_new,
            self.cleanup_feature.page: self.cleanup_feature.button,
            self.settings_page: widgets.settingBtn,
        }.get(current_page)
        self._set_sidebar_selected_button(active_button)

        # 标题栏右侧按钮：setIcon 无折叠问题
        for icon_path, obj_name in [
            (":/icons/images/icons/icon_settings.png", "settingsTopBtn"),
            (":/icons/images/icons/icon_minimize.png", "minimizeAppBtn"),
            (":/icons/images/icons/icon_restore.png" if self.isMaximized() else ":/icons/images/icons/icon_maximize.png", "maximizeRestoreAppBtn"),
            (":/icons/images/icons/icon_close.png", "closeAppBtn"),
        ]:
            btn = getattr(widgets, obj_name, None)
            if btn is not None:
                btn.setIcon(get_theme_icon(icon_path, is_light))

    def _show_portable_directory_warning(self):
        """在主窗口首次显示后提示便携目录不可写。

        返回值无。副作用：显示公共 MessageDialog；仅在当前实例检测到程序目录
        不可写时调用，不会自动迁移或修改用户文件，避免便携版数据被意外分散。
        """

        if not self._portable_directory_warning_pending:
            return
        self._portable_directory_warning_pending = False
        MessageDialog("WinBox 程序目录不可写", self._portable_directory_warning, self).exec()

    def resizeEvent(self, event):
        # 更新窗口缩放拖拽区域
        UIFunctions.resize_grips(self)
        if hasattr(self, "sizegrip"):
            self.ui.frame_size_grip.setFixedSize(20, 20)
            self.sizegrip.setGeometry(0, 0, 20, 20)
        if hasattr(self, "floating_feedback"):
            self.floating_feedback.reposition(self.scale_manager)

    def _start_startup_firewall_audit(self):
        """在主窗口首帧稳定后委托运行时执行防火墙审计。

        返回值：无。
        副作用：运行时可能在后台创建防火墙规则；本窗口不创建线程或执行平台命令。
        调用限制：正式启动总是由 ResidentRuntime 创建窗口；无运行时的冒烟构造不执行审计。
        """
        if self.runtime is not None:
            self.runtime.start_startup_firewall_audit()

    def _on_startup_firewall_audit_failed(self, message):
        """将运行时防火墙审计错误转交给下载页既有反馈通道。

        参数：message 是平台层整理后的用户可读错误文本。
        返回值：无。
        副作用：下载服务存在时发出 engineError 信号，不直接创建弹窗。
        """
        if self.download_service is not None:
            self.download_service.engineError.emit(message)

    def _start_download_service_async(self):
        """按下载设置后台启动 aria2。

        主要作用：统一控制启动时机，避免 main.py 里多个 QTimer 分别抢跑。
        输入参数：无。
        返回值：无。
        副作用：可能启动 aria2c.exe 子进程；真正等待 RPC 就绪的工作在后台线程。
        """

        try:
            download_config = DownloadConfigManager().load()
            if DownloadConfigManager.bool_value(download_config.get("aria2_rpc", "enabled", fallback="true")):
                self.download_service.start_async()
        except Exception as exc:
            print(f"[下载引擎] 启动失败：{exc}")


    def minimize_to_tray(self):
        """显式隐藏到托盘；无常驻运行时时退回任务栏，避免窗口无法找回。"""
        if self.runtime is not None:
            self.runtime.request_hide_main_window(self)
        else:
            self.showMinimized()

    def closeEvent(self, event):
        """窗口关闭时按下载设置清理 aria2。

        主要作用：用户退出 WinBox 时，如果“退出软件时关闭 aria2”开启，就同步停止
        本次由 WinBox 管理的 aria2c.exe，避免主程序退出后后台进程继续残留。
        输入参数：event 是 Qt 关闭事件。
        返回值：无。
        副作用：可能通过 RPC shutdown 或进程 kill 结束 aria2c.exe。
        """
        if not self._runtime_disposing:
            from modules.settings_pages.settings_leave_guard import confirm_main_window_leave
            if not confirm_main_window_leave(self):
                event.ignore()
                return
        if not self.runtime and self.cleanup_feature.active:
            event.ignore()
            self.cleanup_feature.shutdown(self.close)
            return
        if self.runtime:
            if self._runtime_disposing:
                super().closeEvent(event)
                return
            action = self._close_button_action()
            if action == CLOSE_ACTION_ASK:
                action = self._ask_close_button_action()
                if action is None:
                    event.ignore()
                    return
                self._save_close_button_action(action)
            from modules.desktop_shell.close_task_guard import confirm_task_close
            action = confirm_task_close(self, action)
            if action is None:
                event.ignore()
                return
            if action == CLOSE_ACTION_TRAY:
                self.runtime.request_hide_main_window(self)
                event.ignore()
                return
            # exit_application 负责停止常驻功能、下载服务、托盘和单实例服务；不能只调用
            # QMainWindow.close()，否则常驻运行时仍可能留在后台。
            self._stop_window_control_hotkeys()
            self.runtime.exit_application()
            event.ignore()
            return
        from modules.log_services import defer_close_for_export
        if defer_close_for_export(self, event):
            return
        try:
            download_manager = self.download_service.download_manager
            config = download_manager.load()
            shutdown_on_exit = download_manager.bool_value(
                config.get("aria2_rpc", "shutdown_on_exit", fallback="true")
            )
            if shutdown_on_exit:
                self.download_service.stop()
        except Exception as exc:
            # 退出阶段不能因为清理失败阻止窗口关闭；详细原因留给控制台/调试器。
            print(f"关闭 aria2 失败：{exc}")
        # 防火墙规则持久化，关闭时不做清理
        self._stop_window_control_hotkeys()
        super().closeEvent(event)

    def _start_window_control_hotkeys(self):
        """启用无边框窗口的 Win+Up/Win+Down 窗口控制快捷键。

        无边框窗口没有系统非客户区，Aero 贴靠热键不生效；由低层键盘钩子
        在前台时接管。启动失败仅打印原因，不影响主窗口正常使用。
        """
        try:
            from modules.platform_services.window_control_hotkeys import WindowControlHotkeys

            if getattr(self, "_window_control_hotkeys", None) is not None:
                return
            service = WindowControlHotkeys(self)
            service.actionGained.connect(self._on_window_control_hotkey, Qt.QueuedConnection)
            if service.start(int(self.winId())):
                self._window_control_hotkeys = service
            else:
                service.deleteLater()
        except Exception as exc:
            print(f"启用窗口控制快捷键失败：{exc}")

    def _on_window_control_hotkey(self, action):
        """处理 Win+Up/Win+Down：最大化、还原或按常驻规则最小化。

        参数：action 是 "win_up" 或 "win_down"。
        返回值：无。
        副作用：修改窗口状态并同步标题栏最大化按钮与缩放边框。
        调用限制：仅由 WindowControlHotkeys 信号在窗口前台时触发。
        """
        if not self.isVisible():
            return
        maximized = UIFunctions.returStatus(self)
        if action == "win_up":
            if not maximized:
                UIFunctions.maximize_restore(self)
            return
        if maximized:
            UIFunctions.maximize_restore(self)
            return
        self.showMinimized()

    def _stop_window_control_hotkeys(self):
        """卸载窗口控制钩子；待机释放和退出前必须调用。"""
        service = getattr(self, "_window_control_hotkeys", None)
        if service is not None:
            service.stop()
            service.deleteLater()
            self._window_control_hotkeys = None

    def _close_button_action(self):
        """读取关闭行为，缺失或无效值默认隐藏到托盘，保留显式用户设置。"""
        action = self.config_manager.load().get("runtime", "close_button_action", fallback=CLOSE_ACTION_TRAY)
        return action if action in {CLOSE_ACTION_ASK, CLOSE_ACTION_EXIT, CLOSE_ACTION_TRAY} else CLOSE_ACTION_TRAY

    def _save_close_button_action(self, action):
        """保存用户首次选择的关闭行为，后续关闭按钮直接按该选择执行。"""
        if action not in {CLOSE_ACTION_EXIT, CLOSE_ACTION_TRAY}:
            return
        config = self.config_manager.load()
        config["runtime"]["close_button_action"] = action
        self.config_manager.save(config)
        if self.runtime is not None:
            self.runtime.config = config

    def _ask_close_button_action(self):
        """首次点击关闭按钮时询问用户关闭软件或最小化到托盘。"""
        dialog = ConfirmDialog(
            "关闭 WinBox",
            "关闭按钮可以关闭软件，也可以最小化到托盘继续运行。\n\n"
            "本次选择会作为以后点击关闭按钮时的默认行为，可在全局设置中修改。",
            self,
        )
        dialog.yes_button.setText("关闭软件")
        dialog.no_button.setText("最小化到托盘")
        choice = {"action": None}
        dialog.yes_button.clicked.disconnect()
        dialog.no_button.clicked.disconnect()

        def choose_exit():
            choice["action"] = CLOSE_ACTION_EXIT
            dialog.accept()

        def choose_tray():
            choice["action"] = CLOSE_ACTION_TRAY
            dialog.reject()

        dialog.yes_button.clicked.connect(choose_exit)
        dialog.no_button.clicked.connect(choose_tray)
        dialog.exec()
        return choice["action"]

    def has_background_activity(self):
        """返回更新页面是否仍持有后台 worker。"""
        return bool(self.memory_cleanup_blockers())

    def memory_cleanup_blockers(self):
        """返回主窗口层面阻止待机释放的后台活动说明。"""
        blockers = []
        if self.cleanup_feature.active:
            blockers.append("系统清理任务仍在运行")
        export_service = getattr(self, "log_export_service", None)
        if export_service is not None and export_service.active:
            blockers.append("\u65e5\u5fd7\u5bfc\u51fa\u4ecd\u5728\u8fd0\u884c")
        update_busy = bool(self.software_update_page is not None and self.software_update_page.has_background_activity())
        pending_downloads = bool(
            self.software_download_page is not None
            and getattr(self.software_download_page, "_pending_download_ids", [])
        )
        if update_busy:
            blockers.append("软件更新任务仍在运行")
        if pending_downloads:
            blockers.append("下载等待队列仍有任务")
        return blockers

    def prepare_for_runtime_dispose(self):
        """待机释放前断开主界面 Python 引用；常驻服务不属于 MainWindow。

        Qt 会在 deleteLater() 时删除子控件，但模块级 widgets 和本窗口属性仍可能保留
        Python 包装对象。提前清空它们，避免已释放的页面包装器继续占用 Python 堆内存。
        """
        self._runtime_disposing = True
        self.cleanup_feature.dispose()
        self._page_idle_reclaimer.stop_all()
        self._stop_window_control_hotkeys()
        if self.settings_window is not None: self.settings_window.hide()
        self.hide()
        global widgets
        if widgets is self.ui:
            widgets = None
        self.software_download_page = None
        self.software_update_page = None
        self.settings_page = None
        self.settings_window = None
        self.quick_settings_page = None
        self.ui = None

    # 鼠标点击事件
    # ///////////////////////////////////////////////////////////////
    def mousePressEvent(self, event):
        # 设置窗口拖拽位置
        self.dragPos = event.globalPos()

        # 打印鼠标事件
        if event.buttons() == Qt.LeftButton:
            print('Mouse click: LEFT CLICK')
        if event.buttons() == Qt.RightButton:
            print('Mouse click: RIGHT CLICK')

if __name__ == "__main__":
    # main.py 只提供完整窗口；应用生命周期、单实例和常驻服务由 desktop_shell 编排。
    raise SystemExit(run_desktop_application(MainWindow, app_version=APP_VERSION))
