"""The alpha filter, as a dropdown on the filter bar"""

from PySide6.QtGui import QAction, QActionGroup
from PySide6.QtWidgets import QMenu, QToolButton, QWidget

from texturefriend.grid.alpha import ALPHA_LABELS, Alpha, AlphaChanges, alpha_filter, set_alpha_filter

SHORT_LABELS = {
    Alpha.ANY: "Any",
    Alpha.WITH: "With",
    Alpha.WITHOUT: "Without",
}


class AlphaButton(QToolButton):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        self.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        self.clicked.connect(self.showMenu)

        menu = QMenu(self)
        group = QActionGroup(menu)

        self._entries: dict[Alpha, QAction] = {}

        for alpha, (label, tip) in ALPHA_LABELS.items():
            entry = menu.addAction(label)
            entry.setStatusTip(tip)
            entry.setCheckable(True)
            entry.setActionGroup(group)
            entry.triggered.connect(lambda _checked=False, alpha=alpha: set_alpha_filter(alpha))

            self._entries[alpha] = entry

        self.setMenu(menu)

        AlphaChanges.shared().changed.connect(self.sync_action)

        self.sync_action()

    def sync_action(self) -> None:
        alpha = alpha_filter()

        self.setText(SHORT_LABELS[alpha])
        self.setToolTip(ALPHA_LABELS[alpha][1])

        self._entries[alpha].setChecked(True)
