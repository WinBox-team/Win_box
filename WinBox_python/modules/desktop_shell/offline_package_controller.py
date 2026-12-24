"""设置页离线包后台任务、拖放入口与安全更新器交接。"""
import json
import threading
import time
from pathlib import Path

from PySide6.QtCore import QThread, Signal, Slot, Qt, QObject
from PySide6.QtWidgets import QFileDialog, QFrame, QLabel, QVBoxLayout


class _PackageWorker(QThread):
    """在后台生成离线包或验证导入包，不在工作线程创建界面。"""
    progress = Signal(str, int, int)
    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, mode, *, root, desktop=None, catalog=None, archive=None, manifest=None, parent=None):
        super().__init__(parent)
        self.mode = mode
        self.root = Path(root)
        self.desktop = desktop
        self.catalog = catalog
        self.archive = archive
        self.manifest = manifest
        self.cancel_event = threading.Event()

    def cancel(self):
        self.cancel_event.set()

    def run(self):
        last_progress = [0.0]
        from modules.app_update_services.diagnostics import begin_operation, record, exception_chain, persist_operation
        begin_operation("offline_export" if self.mode == "export" else "offline_import")
        def report(phase, done, total):
            now = time.monotonic()
            if now - last_progress[0] >= 0.1 or done == total:
                last_progress[0] = now
                self.progress.emit(phase, done, total)
        try:
            if self.mode == "export":
                from modules.app_update_services.offline_package import export_offline_package
                baseline = self.root / "resources/app-update-baseline.json"
                if self.catalog is None:
                    if not baseline.is_file() or baseline.stat().st_size > 8 * 1024 * 1024:
                        raise ValueError("当前安装缺少有效的文件基线，请先安装完整 WinBox。")
                    self.catalog = json.loads(baseline.read_text(encoding="utf-8"))
                from modules.platform_services.windows_user_paths import current_user_desktop
                result = export_offline_package(
                    self.root, self.catalog, self.desktop or current_user_desktop(),
                    progress=report,
                    cancel=self.cancel_event.is_set,
                )
            else:
                from modules.app_update_services.offline_package import verify_offline_package
                report("checking_files", 0, 0)
                result = verify_offline_package(
                    self.archive, self.manifest, self.cancel_event.is_set,
                    lambda done, total, phase: report(phase, done, total),
                )
                import sys
                if getattr(sys, "frozen", False) and not self.cancel_event.is_set():
                    report("preparing_helper", 0, 0)
                    from modules.platform_services.app_update_install import prepare_helper
                    package_digest = result["archive_sha256"]
                    stage = self.root / ".winbox-update" / package_digest
                    stage.mkdir(parents=True, exist_ok=True)
                    prepare_helper(self.root, stage)
            if not self.cancel_event.is_set():
                self.completed.emit(result)
        except InterruptedError:
            record("offline_export_cancelled" if self.mode == "export" else "offline_import_cancelled",
                   mode=self.mode, cancelled=True)
        except Exception as exc:
            record("offline_export_failed" if self.mode == "export" else "offline_import_failed",
                   mode=self.mode, error_type=type(exc).__name__, chain=exception_chain(exc))
            if not self.cancel_event.is_set():
                self.failed.emit(str(exc))
        finally:
            # 成功事件也必须落到更新日志；否则只在内存中的诊断事件无法进入诊断包。
            persist_operation(self.root)


class _OfflineDropArea(QFrame):
    """只接受单个本地 ZIP 的拖放区域。"""
    fileDropped = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("settingsContentPanel")
        self.setAcceptDrops(True)
        layout = QVBoxLayout(self)
        from modules.settings_pages.settings_widgets import create_hint_label
        label = create_hint_label("请把 WinBox 离线包拖放到该窗口\n或手动选择离线包进行导入", self)
        label.setAlignment(Qt.AlignCenter)
        layout.addWidget(label)
        self.setMinimumHeight(96)

    def dragEnterEvent(self, event):
        urls = event.mimeData().urls()
        if len(urls) == 1 and urls[0].isLocalFile() and urls[0].toLocalFile().lower().endswith(".zip"):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if len(urls) == 1 and urls[0].isLocalFile():
            path = urls[0].toLocalFile()
            if path.lower().endswith(".zip"):
                self.fileDropped.emit(path)
                event.acceptProposedAction()
                return
        event.ignore()


class OfflinePackageController(QObject):
    """协调导出/校验后台任务，导入通过后交由现有独立更新器替换。"""
    def __init__(self, presenter):
        super().__init__(presenter)
        self.presenter = presenter
        self.worker = None
        self.progress_dialog = None
        self.import_dialog = None
        self._mode = ""
        self._pending_import = None
        self._worker_succeeded = False
        self._result = None

    @property
    def active(self):
        return self.worker is not None

    def _start_worker(self, worker, mode, title):
        from modules.common_widgets.task_progress_dialog import TaskProgressDialog
        if self.worker is not None:
            return
        self._mode = mode
        self._worker_succeeded = False
        self._result = None
        self.worker = worker
        owner = self.presenter._owner()
        dialog = TaskProgressDialog(title, "", owner, show_immediately=True,
                                    cancel_text="取消导入" if mode == "import" else "取消")
        self.progress_dialog = dialog
        dialog.cancelRequested.connect(worker.cancel)
        dialog.finished.connect(lambda *_: self._progress_closed(dialog))
        worker.progress.connect(self._progress)
        worker.completed.connect(self._completed)
        worker.failed.connect(self._failed)
        worker.finished.connect(self._thread_finished)
        worker.start()
        self.presenter.stateChanged.emit()

    def export(self):
        """按当前安装基线导出到当前用户桌面。"""
        if self.presenter.active or self.presenter.auto_archive.active or self.progress_dialog is not None:
            return
        from modules.config_manager import BASE_DIR
        try:
            from modules.app_update_services.diagnostics import record
            record("offline_export_requested", mode="export")
            worker = _PackageWorker("export", root=BASE_DIR, parent=self)
            self._start_worker(worker, "export", "导出 WinBox 离线包")
        except Exception as exc:
            self.presenter._message("无法开始导出离线包：" + str(exc))

    def open_import(self):
        """打开支持拖放的离线包选择窗口。"""
        if self.presenter.active or self.presenter.auto_archive.active or self.progress_dialog is not None or self.import_dialog is not None:
            return
        from modules.common_widgets.frameless_dialog import FramelessDialog
        from modules.common_widgets.common_dialogs import apply_common_dialog_theme
        from modules.settings_pages.settings_widgets import create_settings_button
        owner = self.presenter._owner()
        dialog = FramelessDialog("导入 WinBox 离线包", owner, inherit_parent_stylesheet=False)
        apply_common_dialog_theme(dialog, owner)
        from modules.ui_scale_manager import UiScaleManager
        UiScaleManager.for_widget(dialog).bind_metrics(dialog, min_width=500)
        drop = _OfflineDropArea(dialog)
        drop.fileDropped.connect(lambda path: self._begin_import(path, dialog))
        dialog.content_layout.addWidget(drop)
        note = QLabel("请只导入可信来源的包。完整性校验不等同于官方签名认证；校验通过后仍需确认重启安装。", dialog)
        note.setWordWrap(True)
        note.setObjectName("settingsHintLabel")
        dialog.content_layout.addWidget(note)
        choose = create_settings_button("选择离线包", dialog, "primary")
        cancel = create_settings_button("取消导入", dialog, "secondary")
        choose.clicked.connect(lambda: self._choose_import_file(dialog))
        cancel.clicked.connect(dialog.reject)
        dialog.button_layout.addWidget(choose)
        dialog.button_layout.addWidget(cancel)
        self.import_dialog = dialog
        dialog.finished.connect(lambda *_: self._clear_import_dialog(dialog))
        dialog.open()

    def _choose_import_file(self, dialog):
        path, _ = QFileDialog.getOpenFileName(dialog, "选择 WinBox 离线包", str(Path.home()), "WinBox 离线包 (*.zip)")
        if path:
            self._begin_import(path, dialog)

    def _begin_import(self, path, dialog):
        if self.worker is not None:
            return
        archive = Path(path).resolve()
        manifest = None
        if not archive.is_file():
            from modules.app_update_services.diagnostics import record
            record("offline_import_failed", mode="import", archive_name=archive.name,
                   error="archive_missing", error_type="FileNotFoundError")
            self.presenter._message("所选离线包 ZIP 不存在，请重新选择有效文件。")
            return
        self._clear_import_dialog(dialog)
        from modules.app_update_services.diagnostics import record
        record("offline_import_requested", mode="import", archive_name=archive.name,
               archive_size=archive.stat().st_size)
        from modules.config_manager import BASE_DIR
        worker = _PackageWorker("import", root=BASE_DIR, archive=archive, parent=self)
        self._pending_import = (archive, manifest)
        self._start_worker(worker, "import", "正在校验 WinBox 离线包")

    def _clear_import_dialog(self, dialog):
        if self.import_dialog is dialog:
            self.import_dialog = None
            dialog.close()
            dialog.deleteLater()

    @Slot(str, int, int)
    def _progress(self, phase, done, total):
        dialog = self.progress_dialog
        if dialog is None:
            return
        labels = {
            "archiving": "正在生成离线包内容…",
            "archive_checking": "正在检查压缩内容…",
            "checking_files": "正在校验离线包文件…",
            "checking_zip": "正在计算离线包校验值…",
            "staging": "正在准备安装文件…",
            "preparing_helper": "正在准备安全安装器…",
        }
        label = labels.get(phase)
        if total > 0:
            dialog.update_progress({"completed": done, "total": total})
            if label and not dialog.cancelling:
                dialog.message.setText(f"{label} {min(100, round(done * 100 / total))}%")
        else:
            dialog.update_stage(label or "正在准备离线包操作…")

    def _completed(self, result):
        if self.worker is None or self.worker.cancel_event.is_set() or self.presenter.runtime._exiting:
            return
        self._worker_succeeded = True
        self._result = result
        from modules.app_update_services.diagnostics import record
        if self._mode == "import":
            record("offline_import_confirmation_ready", mode="import", version=result.get("version"),
                   archive_size=result.get("archive_size"), archive_sha256=result.get("archive_sha256"),
                   file_count=len(result.get("files", [])))
        if self.progress_dialog is not None:
            self.progress_dialog.finish(True)
            self.progress_dialog = None
        if self._mode == "export":
            self.presenter._message("离线包已导出到桌面（校验清单已包含在 ZIP 内）：\n" + str(result))

    def _progress_closed(self, dialog):
        if self.progress_dialog is dialog:
            self.progress_dialog = None

    def _failed(self, message):
        self._worker_succeeded = False
        self._pending_import = None
        if self.progress_dialog is not None:
            self.progress_dialog.finish(False, message)
            self.progress_dialog = None

    def _thread_finished(self):
        worker, self.worker = self.worker, None
        cancelled = worker is None or worker.cancel_event.is_set()
        if worker is not None:
            worker.deleteLater()
        dialog, self.progress_dialog = self.progress_dialog, None
        if dialog is not None and dialog.running:
            dialog.finish(True)
        self.presenter.stateChanged.emit()
        pending, self._pending_import = self._pending_import, None
        if self._worker_succeeded and not cancelled and not self.presenter.runtime._exiting and self._mode == "import" and pending is not None:
            archive, manifest = pending
            self._launch_import(archive, manifest, self._result)

    def _launch_import(self, archive, manifest, catalog):
        """验证通过后仅启动现有独立更新器；替换前会再验一次并保留事务回滚。"""
        from modules.config_manager import BASE_DIR
        from modules.common_widgets.common_dialogs import ConfirmDialog
        blockers = self.presenter.runtime.idle_blockers()
        if blockers:
            self.presenter._message("请先完成或停止其他任务：" + "；".join(blockers))
            return
        dialog = ConfirmDialog("导入离线包", "离线包 v" + catalog["version"] + " 已通过完整性校验。\n将退出 WinBox、备份并替换程序，失败时回滚；当前配置会保留。请先保存未确认的设置。", self.presenter._owner())
        if not dialog.exec():
            from modules.app_update_services.diagnostics import record
            record("offline_import_cancelled", mode="import", cancelled=True)
            return
        try:
            from modules.platform_services.app_update_install import launch_helper
            from modules.app_update_services.diagnostics import record
            digest = catalog["archive_sha256"]
            stage = BASE_DIR / ".winbox-update" / digest
            if stage.is_symlink() or not stage.resolve().is_relative_to(BASE_DIR.resolve() / ".winbox-update"):
                raise ValueError("离线更新暂存路径不安全。")
            stage.mkdir(parents=True, exist_ok=True)
            launch_helper(BASE_DIR, stage, offline_archive=archive)
            record("offline_import_helper_started", mode="import", version=catalog.get("version"),
                   archive_name=archive.name, archive_size=archive.stat().st_size,
                   archive_sha256=digest)
            self.presenter.runtime.exit_application()
        except Exception as exc:
            from modules.app_update_services.diagnostics import exception_chain, record
            record("offline_import_launch_failed", mode="import", archive_name=archive.name,
                   error_type=type(exc).__name__, chain=exception_chain(exc))
            self.presenter._message("离线包已通过预校验，但无法开始替换：" + str(exc))

    def stop(self):
        """应用退出时取消后台校验或导出，等待线程完成文件清理。"""
        if self.import_dialog is not None:
            self.import_dialog.reject()
            self.import_dialog = None
        if self.worker is not None:
            self.worker.cancel()
            self.worker.wait(30000)
        if self.progress_dialog is not None:
            self.progress_dialog.reject()
            self.progress_dialog = None
