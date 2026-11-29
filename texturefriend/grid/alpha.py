from enum import StrEnum

from PySide6.QtCore import QSettings

from texturefriend.settings import SettingsWatcher

ALPHA = "alphaFilter"


class Alpha(StrEnum):
    ANY = "any"
    WITH = "with"
    WITHOUT = "without"


ALPHA_LABELS = {
    Alpha.ANY: ("&All Textures", "Show all textures"),
    Alpha.WITH: ("&With Alpha", "List only textures that have an alpha channel"),
    Alpha.WITHOUT: ("With&out Alpha", "List only textures without an alpha channel"),
}


class AlphaChanges(SettingsWatcher):
    pass


def alpha_filter() -> Alpha:
    stored = QSettings().value(ALPHA)

    return next((alpha for alpha in Alpha if alpha.value == stored), Alpha.ANY)


def set_alpha_filter(alpha: Alpha) -> None:
    if alpha == alpha_filter():
        return

    QSettings().setValue(ALPHA, alpha.value)

    AlphaChanges.shared().changed.emit()
