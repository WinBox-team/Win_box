"""Windows 全局热键注册与 Qt 原生消息桥接。"""

import ctypes
import sys
from ctypes import wintypes

from PySide6.QtCore import QAbstractNativeEventFilter, Qt
from PySide6.QtGui import QKeySequence


WM_HOTKEY = 0x0312
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000


class WindowsGlobalHotkey(QAbstractNativeEventFilter):
    """用 RegisterHotKey 注册单组 Windows 全局热键。

    参数：activated 是热键触发后的普通 Python 回调。
    返回值：实例可通过 register() 绑定热键，unregister() 释放热键。
    副作用：注册 Windows 系统级快捷键，并向 QApplication 安装原生消息过滤器。
    调用限制：只支持一组组合键；调用方退出时必须调用 unregister()。
    """

    HOTKEY_ID = 0x57425801

    def __init__(self, activated):
        """保存回调和当前绑定状态；非 Windows 平台保持不可用。"""
        super().__init__()
        self.activated = activated
        self.sequence_text = ""
        self._registered = False
        self._installed = False

    def register(self, sequence_text):
        """注册新的快捷键；成功返回 (True, '')，失败返回原因且保留旧注册。"""
        if not sys.platform.startswith("win"):
            return False, "当前平台不支持 Windows 全局快捷键。"
        try:
            modifiers, key = self._parse(sequence_text)
        except ValueError as error:
            return False, str(error)
        old_text = self.sequence_text
        old_registered = self._registered
        if old_registered:
            self.unregister()
        if not ctypes.windll.user32.RegisterHotKey(None, self.HOTKEY_ID, modifiers | MOD_NOREPEAT, key):
            if old_registered:
                self.register(old_text)
            return False, "该快捷键已被 Windows 或其他软件占用。"
        self.sequence_text = QKeySequence(sequence_text).toString(QKeySequence.PortableText)
        self._registered = True
        self._install_filter()
        return True, ""

    def unregister(self):
        """释放当前 Windows 热键；重复调用安全。"""
        if self._registered and sys.platform.startswith("win"):
            ctypes.windll.user32.UnregisterHotKey(None, self.HOTKEY_ID)
        self._registered = False

    def nativeEventFilter(self, event_type, message):
        """接收 WM_HOTKEY 并调用主线程回调，不轮询也不使用键盘钩子。"""
        if sys.platform.startswith("win"):
            try:
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_HOTKEY and msg.wParam == self.HOTKEY_ID:
                    self.activated()
                    return True, 0
            except (TypeError, ValueError):
                pass
        return False, 0

    def _install_filter(self):
        """首次成功注册后把消息过滤器装入当前 QApplication。"""
        if self._installed:
            return
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        if app is not None:
            app.installNativeEventFilter(self)
            self._installed = True

    @staticmethod
    def _enum_int(value):
        """把 Qt 枚举或标志值转成整数；新版 KeyboardModifier 不能直接 int()，老版可以。"""
        return int(getattr(value, "value", value))

    @staticmethod
    def _parse(sequence_text):
        """将 QKeySequence 文本转换为 RegisterHotKey 的修饰键和虚拟键码。"""
        sequence = QKeySequence(sequence_text)
        if sequence.count() != 1:
            raise ValueError("快捷键必须是一组非空组合键，例如 Alt+Shift+F。")
        first = sequence[0]
        # 新版 PySide6 的索引返回 QKeyCombination，老版返回 int，统一成整数键值后走同一套换算。
        if hasattr(first, "key") and hasattr(first, "keyboardModifiers"):
            value = WindowsGlobalHotkey._enum_int(first.key()) | WindowsGlobalHotkey._enum_int(first.keyboardModifiers())
        else:
            value = int(first)
        if value == 0:
            raise ValueError("快捷键必须是一组非空组合键，例如 Alt+Shift+F。")
        modifiers = 0
        if value & WindowsGlobalHotkey._enum_int(Qt.AltModifier):
            modifiers |= MOD_ALT
        if value & WindowsGlobalHotkey._enum_int(Qt.ControlModifier):
            modifiers |= MOD_CONTROL
        if value & WindowsGlobalHotkey._enum_int(Qt.ShiftModifier):
            modifiers |= MOD_SHIFT
        if value & WindowsGlobalHotkey._enum_int(Qt.MetaModifier):
            modifiers |= MOD_WIN
        key = value & ~WindowsGlobalHotkey._enum_int(Qt.KeyboardModifierMask)
        key = WindowsGlobalHotkey._virtual_key_code(key)
        if key <= 0:
            raise ValueError("快捷键必须包含一个普通按键。")
        return modifiers, key

    @staticmethod
    def _virtual_key_code(qt_key):
        """把 Qt 特殊按键转换成 Windows VK_*；字母、数字和空格可直接使用。"""
        special_keys = {
            int(Qt.Key_Tab): 0x09,
            int(Qt.Key_Backspace): 0x08,
            int(Qt.Key_Return): 0x0D,
            int(Qt.Key_Enter): 0x0D,
            int(Qt.Key_Escape): 0x1B,
            int(Qt.Key_Space): 0x20,
            int(Qt.Key_Left): 0x25,
            int(Qt.Key_Up): 0x26,
            int(Qt.Key_Right): 0x27,
            int(Qt.Key_Down): 0x28,
            int(Qt.Key_Delete): 0x2E,
            int(Qt.Key_Insert): 0x2D,
            int(Qt.Key_Home): 0x24,
            int(Qt.Key_End): 0x23,
            int(Qt.Key_PageUp): 0x21,
            int(Qt.Key_PageDown): 0x22,
        }
        for index in range(1, 25):
            special_keys[int(getattr(Qt, f"Key_F{index}"))] = 0x6F + index
        return special_keys.get(qt_key, qt_key)
