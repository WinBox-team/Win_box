"""在本机录入 WinBox 发布凭据，并保存到当前 Windows 用户的凭据管理器。"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QLabel, QLineEdit, QFormLayout, QDialog
from modules.common_widgets.frameless_dialog import FramelessDialog
from modules.common_widgets.common_dialogs import apply_common_dialog_theme
from modules.settings_pages.settings_widgets import create_settings_button
from modules.platform_services.publisher_credentials import save_credential

RESULT = ROOT / "build" / "app-update-logs" / "r2_setup_result.json"


class PublisherSetupDialog(FramelessDialog):
    """接收完整发布凭据，在本机校验后写入 Windows 凭据管理器。"""

    def __init__(self):
        super().__init__("WinBox 更新发布设置", inherit_parent_stylesheet=False)
        apply_common_dialog_theme(self, None)
        self.set_scaled_size((650, 440), (760, 520))
        hint = QLabel(
            "请在此电脑本地填写发布凭据。保存后，WinBox 发布程序会从当前 Windows 用户的凭据管理器读取。\n"
            "内容不会写入项目文件或日志，也不需要提供给 AI。签名私钥必须是当前客户端信任的原密钥。\n"
            "Cloudflare API 令牌如果没有，可以留空不填。",
            self,
        )
        hint.setWordWrap(True)
        self.content_layout.addWidget(hint)

        form = QFormLayout()
        self.account = QLineEdit(self)
        self.access = QLineEdit(self)
        self.secret = QLineEdit(self)
        self.api_token = QLineEdit(self)
        self.signing_key = QLineEdit(self)
        self.secret.setEchoMode(QLineEdit.Password)
        self.api_token.setEchoMode(QLineEdit.Password)
        self.signing_key.setEchoMode(QLineEdit.Password)
        self.account.setMaxLength(128)
        self.access.setMaxLength(128)
        self.secret.setMaxLength(256)
        self.api_token.setMaxLength(512)
        self.signing_key.setMaxLength(128)
        self.fields = {
            "CLOUDFLARE_ACCOUNT_ID": ("Cloudflare 账号编号", self.account),
            "AWS_ACCESS_KEY_ID": ("R2 访问密钥 ID", self.access),
            "AWS_SECRET_ACCESS_KEY": ("R2 访问密钥", self.secret),
            "CLOUDFLARE_API_TOKEN": ("Cloudflare API 令牌", self.api_token),
            "ED25519_PRIVATE_KEY": ("更新签名私钥（原有密钥）", self.signing_key),
        }
        for name, (label, field) in self.fields.items():
            field.setObjectName("settingsLineEdit")
            form.addRow(f"{label}\n{name}", field)
        self.content_layout.addLayout(form)

        self.status = QLabel("R2 令牌请选择“对象读写”，并限制到 winbox-updates 存储桶。", self)
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.PlainText)
        self.content_layout.addWidget(self.status)

        save = create_settings_button("保存", self, "primary")
        cancel = create_settings_button("取消", self, "secondary")
        save.clicked.connect(self._save)
        cancel.clicked.connect(self.reject)
        self.button_layout.addWidget(save)
        self.button_layout.addWidget(cancel)

    def _save(self):
        values = {name: field.text().strip() for name, (_, field) in self.fields.items()}
        required = [name for name in self.fields if name != "CLOUDFLARE_API_TOKEN"]
        missing = [self.fields[name][0] for name in required if not values[name]]
        if missing:
            self.status.setText("还需要填写：" + "、".join(missing) + "。Cloudflare API 令牌可以留空。")
            return
        if any(any(char.isspace() for char in value) for value in values.values() if value):
            self.status.setText("凭据中检测到空格或换行；请复制每项完整值，不要包含首尾空白。")
            return

        try:
            import base64
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
            from scripts.publish_app_update import public_key
            from modules.app_update_services.trust import PUBLIC_KEY

            key = Ed25519PrivateKey.from_private_bytes(
                base64.b64decode(values["ED25519_PRIVATE_KEY"], validate=True)
            )
            if public_key(key) != PUBLIC_KEY:
                self.status.setText("签名私钥与此 WinBox 客户端不匹配；请确认使用原发布私钥。")
                return
        except (ValueError, TypeError):
            self.status.setText("签名私钥格式不正确；请粘贴完整的 Base64 私钥。")
            return

        try:
            for name, value in values.items():
                if value:
                    save_credential(name, value)
        except (OSError, ValueError):
            self.status.setText("保存到 Windows 凭据管理器失败；请检查账户权限后重试。")
            return

        for _, field in self.fields.values():
            field.clear()
        saved_count = sum(1 for value in values.values() if value)
        self.status.setText(f"已保存 {saved_count} 项凭据。WinBox 发布程序现在可以从本机凭据管理器读取。")
        self.accept()


def main():
    RESULT.parent.mkdir(parents=True, exist_ok=True)
    RESULT.write_text('{"status":"awaiting_input"}\n', encoding="utf-8")
    app = QApplication(sys.argv)
    dialog = PublisherSetupDialog()
    saved = dialog.exec() == QDialog.Accepted
    RESULT.write_text(json.dumps({"status": "saved" if saved else "cancelled"}) + "\n", encoding="utf-8")
    return 0 if saved else 1


if __name__ == "__main__":
    raise SystemExit(main())
