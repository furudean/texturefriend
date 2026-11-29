from uuid import UUID

from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLineEdit, QVBoxLayout, QWidget


def parsed_uuid(text: str) -> str | None:
    try:
        return str(UUID(text.strip()))
    except ValueError:
        return None


def ask_for_uuid(parent: QWidget, initial: str = "") -> str | None:
    dialog = QDialog(parent)
    dialog.setWindowTitle("Find UUID")

    field = QLineEdit(initial)
    field.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
    field.setMinimumWidth(field.fontMetrics().horizontalAdvance("00000000-0000-0000-0000-000000000000") + 24)
    field.selectAll()

    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    find = buttons.button(QDialogButtonBox.StandardButton.Ok)
    find.setText("Find")
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)

    def sync(text: str) -> None:
        find.setEnabled(parsed_uuid(text) is not None)

    field.textChanged.connect(sync)
    sync(initial)

    layout = QVBoxLayout(dialog)
    layout.addWidget(field)
    layout.addWidget(buttons)

    return parsed_uuid(field.text()) if dialog.exec() else None
