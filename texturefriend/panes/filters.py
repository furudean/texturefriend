from collections.abc import Callable, Iterable
from functools import partial

from PySide6.QtCore import QBuffer, QByteArray, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QImage, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QApplication,
    QColorDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QToolBar,
    QToolButton,
    QWidget,
)

from texturefriend.panes.alpha import AlphaButton
from texturefriend.panes.chips import CHIP_GAP, CHIP_MARGIN, CHIP_SIZE, Chip
from texturefriend.panes.reference import ReferenceChip

DEFAULT_COLORS = (
    "#c0392b",  # red
    "#3f9d3f",  # green
    "#2f6fd0",  # blue
    "#f2f2f2",  # white
    "#8a8a8a",  # grey
    "#1a1a1a",  # black
)

ON_MARK = "+"
OFF_MARK = "-"

FADED = 0.3

EDGE_ALPHA = 0.25

ZONE_LABEL_GAP = 4
ZONE_RULE_GAP = 8
RULE_HEIGHT = 16

ZONE_LABEL_OPACITY = 0.55

ADD_ICON_SIZE = 12

STORED_PICTURE_SIDE = 256


def plus_button(parent: QWidget, tip: str) -> QToolButton:
    button = QToolButton(parent)
    button.setText("+")
    button.setIcon(QIcon.fromTheme("plus", QIcon.fromTheme(QIcon.ThemeIcon.ListAdd)))
    button.setIconSize(QSize(ADD_ICON_SIZE, ADD_ICON_SIZE))
    button.setToolTip(tip)

    return button


def stored_png(image: QImage) -> QByteArray:
    if max(image.width(), image.height()) > STORED_PICTURE_SIDE:
        image = image.scaled(
            STORED_PICTURE_SIDE,
            STORED_PICTURE_SIDE,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )

    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QBuffer.OpenModeFlag.WriteOnly)
    image.save(buffer, "PNG")  # type: ignore[call-overload]

    return data


class Swatch(Chip):
    def __init__(self, color: QColor, parent: QWidget | None = None, *, on: bool = True) -> None:
        super().__init__(parent, on=on)

        self._color = color

        self.sync_tip()

    @property
    def color(self) -> QColor:
        return self._color

    def set_color(self, color: QColor) -> None:
        self._color = color

        self.sync_tip()
        self.update()

    def title(self) -> str:
        return self._color.name().upper()

    def change_label(self) -> str:
        return "Change Color..."

    def paint_body(self, painter: QPainter, box: QRectF) -> None:
        painter.save()

        ring = box.adjusted(0.5, 0.5, -0.5, -0.5)

        painter.setOpacity(1.0 if self.isChecked() else FADED)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._color)
        painter.drawEllipse(ring)

        # one edge for every color holds the pale ones and the faded ones up
        edge = self.palette().color(QPalette.ColorRole.WindowText)
        edge.setAlphaF(EDGE_ALPHA)

        painter.setOpacity(1.0)
        painter.setPen(QPen(edge, 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(ring)

        if not self.isChecked():
            self.paint_slash(painter, box)

        painter.restore()


class FilterBar(QToolBar):
    """The two ways of asking the grid for a texture, side by side

    A colour says what a texture has to hold and a picture says what it has to
    look like, which are different enough questions that asking one of them is
    dropping the other. They stand next to each other on the bar, and taking up
    either puts the other down.
    """

    changed = Signal(list)
    matched = Signal()
    picking = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__("Filters", parent)

        self.setMovable(False)
        self.setFloatable(False)

        self._swatches: list[Swatch] = []

        # pictures handed over so far, of which at most one is on
        self._references: list[ReferenceChip] = []

        # the chip a picture being picked replaces, if any
        self._target: ReferenceChip | None = None
        self._quiet = False

        body = QWidget(self)

        row = QHBoxLayout(body)
        row.setContentsMargins(6, 2, 6, 2)

        row.setSpacing(CHIP_GAP)

        self._add = plus_button(body, "Add a color to filter textures by")
        self._add.clicked.connect(self.add_action)

        self._chips = QHBoxLayout()
        self._chips.setContentsMargins(0, 0, 0, 0)
        self._chips.setSpacing(CHIP_GAP)

        # where the pictures go once there are any, which is beside the colours
        # rather than among them. the row stands as tall as a chip whether there
        # is one on it or not, so the bar does not grow under one
        self._picture = QHBoxLayout()
        self._picture.setContentsMargins(0, 0, 0, 0)
        self._picture.setSpacing(CHIP_GAP)
        self._picture.addStrut(CHIP_SIZE + 2 * CHIP_MARGIN)

        self._match = plus_button(body, "Choose a picture to find textures that look like it")
        self._match.clicked.connect(lambda _checked=False: self.pick_action())

        self.zone(row, "Color")
        row.addLayout(self._chips)
        row.addWidget(self._add)

        self.rule(row)

        self.zone(row, "Image")
        row.addLayout(self._picture)
        row.addWidget(self._match)

        self.rule(row)

        self.zone(row, "Alpha")
        row.addWidget(AlphaButton(body))

        row.addStretch(1)

        self.addWidget(body)

        self.restore()

    def zone(self, row: QHBoxLayout, name: str) -> None:
        label = QLabel(name, row.parentWidget())
        label.setFont(QApplication.font(self._add))

        fade = QGraphicsOpacityEffect(label)
        fade.setOpacity(ZONE_LABEL_OPACITY)
        label.setGraphicsEffect(fade)

        row.addWidget(label)
        row.addSpacing(ZONE_LABEL_GAP)

    def rule(self, row: QHBoxLayout) -> None:
        line = QFrame(row.parentWidget())
        line.setFrameShape(QFrame.Shape.VLine)
        line.setFrameShadow(QFrame.Shadow.Plain)
        line.setForegroundRole(QPalette.ColorRole.Mid)
        line.setFixedHeight(RULE_HEIGHT)

        row.addSpacing(ZONE_RULE_GAP)
        row.addWidget(line)
        row.addSpacing(ZONE_RULE_GAP)

    def colors(self) -> list[QColor]:
        return [swatch.color for swatch in self._swatches if swatch.isChecked()]

    def reference(self) -> QImage | None:

        chip = self.chosen()

        return chip.image if chip is not None else None

    def reference_name(self) -> str | None:
        chip = self.chosen()

        return chip.name if chip is not None else None

    def chosen(self) -> ReferenceChip | None:
        return next((chip for chip in self._references if chip.isChecked()), None)

    def pick_action(self, chip: ReferenceChip | None = None) -> None:
        self._target = chip

        try:
            self.picking.emit()
        finally:
            self._target = None

    def set_reference(self, image: QImage, name: str) -> None:
        target = self._target

        if target is None:
            target = next((chip for chip in self._references if chip.image == image), None)

        if target is not None:
            # the chip would report being switched on, and this is a new picture
            # whether it was on already or not, so the one report of it is the
            # one made at the end of this
            target.blockSignals(True)
            target.setChecked(True)
            target.blockSignals(False)

            target.set_picture(image, name)
        else:
            target = self.attach_reference(image, name, on=True)

        self.switch_off_others(target)
        self.matched_action()

    def attach_reference(self, image: QImage, name: str, *, on: bool) -> ReferenceChip:
        chip = ReferenceChip(image, name, self, on=on)
        chip.zone = lambda: self._references
        chip.removed.connect(partial(self.drop_reference, chip))
        chip.edited.connect(partial(self.pick_action, chip))
        chip.toggled.connect(partial(self.chose_action, chip))
        chip.cleared.connect(self.clear_references)
        chip.emptied.connect(self.empty_references)

        self._references.append(chip)
        self._picture.addWidget(chip)

        return chip

    def picture_state(self) -> list[dict[str, object]]:
        return [{"name": chip.name, "on": chip.isChecked(), "png": stored_png(chip.image)} for chip in self._references]

    def revive_pictures(self, stored: object) -> None:
        if isinstance(stored, dict):
            stored = [stored]

        if not isinstance(stored, list):
            return

        on = False

        for entry in stored:
            if not isinstance(entry, dict):
                continue

            image = QImage.fromData(entry.get("png") or QByteArray())
            name = entry.get("name")

            if image.isNull() or not isinstance(name, str):
                continue

            # only one picture is asked for at a time
            checked = not on and entry.get("on") in (True, "true")
            on = on or checked

            self.attach_reference(image, name, on=checked)

    def switch_off_others(self, keep: ReferenceChip) -> None:
        for chip in self._references:
            if chip is not keep and chip.isChecked():
                chip.blockSignals(True)
                chip.setChecked(False)
                chip.blockSignals(False)

                chip.sync_tip()

    def chose_action(self, chip: ReferenceChip, on: bool) -> None:
        # only one picture is asked for at a time
        if on:
            self.switch_off_others(chip)

        self.matched_action()

    def drop_reference(self, chip: ReferenceChip) -> None:
        if chip not in self._references:
            return

        self._references.remove(chip)
        self._picture.removeWidget(chip)

        chip.setParent(None)
        chip.deleteLater()

        if chip.isChecked():
            self.matched_action()

    def clear_references(self) -> None:
        for chip in [chip for chip in self._references if not chip.isChecked()]:
            self.drop_reference(chip)

    def empty_references(self) -> None:
        on = self.chosen() is not None

        for chip in self._references:
            self._picture.removeWidget(chip)

            chip.setParent(None)
            chip.deleteLater()

        self._references = []

        if on:
            self.matched_action()

    def suggestion(self) -> QColor:
        # a second color is usually picked somewhere near the first, so the
        # picker opens on the last one asked for rather than on wherever it was
        # left. the strip is never empty, but until something on it is enabled
        # none of it has been asked for and there is nothing to open near
        asked = self.colors()

        return asked[-1] if asked else QColor(Qt.GlobalColor.white)

    def add_action(self) -> bool:
        """Ask the picker for a colour, and say whether one came back"""

        picked = QColorDialog.getColor(self.suggestion(), self, "Filter by Color")

        if not picked.isValid():
            return False

        self.add(picked)

        return True

    def add(self, color: QColor) -> None:
        # a color already on the strip asks for nothing new, beyond enabling it
        # again if it is one that had been disabled
        for swatch in self._swatches:
            if swatch.color == color:
                swatch.setChecked(True)
                return

        self.attach(color, on=True)

        self.changed_action()

    def attach(self, color: QColor, *, on: bool) -> None:
        swatch = Swatch(color, self, on=on)
        swatch.zone = lambda: self._swatches
        swatch.removed.connect(partial(self.remove, swatch))
        swatch.edited.connect(partial(self.recolor, swatch))
        swatch.cleared.connect(self.clear)
        swatch.emptied.connect(self.empty)
        swatch.toggled.connect(self.changed_action)

        self._swatches.append(swatch)
        self._chips.addWidget(swatch)

    def replace(self, swatches: Iterable[tuple[QColor, bool]]) -> None:
        for swatch in self._swatches:
            self.retire(swatch)

        self._swatches = []

        for color, on in swatches:
            self.attach(color, on=on)

    def restore(self) -> None:
        self.replace((QColor(color), False) for color in DEFAULT_COLORS)

    def state(self) -> list[str]:
        return [f"{ON_MARK if swatch.isChecked() else OFF_MARK}{swatch.color.name()}" for swatch in self._swatches]

    def revive(self, stored: object) -> None:
        if stored is None:
            self.restore()
            return

        # a list of one comes back out of the store as the string it held
        if isinstance(stored, str):
            stored = [stored]

        remembered: list[tuple[QColor, bool]] = []

        if isinstance(stored, list):
            for entry in stored:
                if not isinstance(entry, str) or entry[:1] not in (ON_MARK, OFF_MARK):
                    continue

                color = QColor(entry[1:])

                if color.isValid():
                    remembered.append((color, entry[0] == ON_MARK))

        self.replace(remembered)

    def remove(self, swatch: Swatch) -> None:
        self._swatches.remove(swatch)
        self.retire(swatch)

        self.changed_action()

    def clear(self) -> None:
        for swatch in [swatch for swatch in self._swatches if not swatch.isChecked()]:
            self._swatches.remove(swatch)
            self.retire(swatch)

        self.changed_action()

    def empty(self) -> None:
        for swatch in self._swatches:
            self.retire(swatch)

        self._swatches = []

        self.changed_action()

    def recolor(self, swatch: Swatch) -> None:
        picked = QColorDialog.getColor(swatch.color, self, "Filter by Color")

        if not picked.isValid() or picked == swatch.color:
            return

        swatch.set_color(picked)

        self.changed_action()

    def disable_action(self) -> None:
        """Put down whatever is being asked for, whichever end of the bar it is on"""

        colors = self.quietly(self.disable_colors)
        picture = self.quietly(self.disable_picture)

        if colors:
            self.changed_action()

        if picture:
            self.matched_action()

    def remove_all(self) -> None:
        self.empty()
        self.empty_references()

    def retire(self, swatch: Swatch) -> None:
        self._chips.removeWidget(swatch)

        swatch.setParent(None)
        swatch.deleteLater()

    def changed_action(self) -> None:
        if self._quiet:
            return

        # asking for a colour is not asking for it inside the picture, it is
        # asking for it instead, so the picture is put down here
        dropped = bool(self.colors()) and self.quietly(self.disable_picture)

        self.changed.emit(self.colors())

        if dropped:
            self.matched.emit()

    def matched_action(self) -> None:
        if self._quiet:
            return

        dropped = self.reference() is not None and self.quietly(self.disable_colors)

        if dropped:
            self.changed.emit(self.colors())

        self.matched.emit()

    def quietly(self, put_down: Callable[[], bool]) -> bool:
        """Put the other ask down without it reporting the change itself"""

        self._quiet = True

        try:
            return put_down()
        finally:
            self._quiet = False

    def disable_colors(self) -> bool:
        """Turn every colour off, and say whether any of them was on"""

        asked = [swatch for swatch in self._swatches if swatch.isChecked()]

        for swatch in asked:
            swatch.setChecked(False)

        return bool(asked)

    def disable_picture(self) -> bool:
        """Turn the picture off, and say whether one was on"""

        chip = self.chosen()

        if chip is None:
            return False

        chip.setChecked(False)

        return True

    def asking(self) -> bool:
        """Whether anything on the bar is enabled, which is when there is something to turn off"""

        return bool(self.colors()) or self.reference() is not None
