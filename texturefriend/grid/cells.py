from bisect import bisect_left, bisect_right
from collections import OrderedDict
from dataclasses import dataclass, field
from math import floor

from PySide6.QtCore import (
    QAbstractItemModel,
    QEvent,
    QItemSelection,
    QItemSelectionModel,
    QModelIndex,
    QObject,
    QPersistentModelIndex,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QFontMetricsF,
    QKeyEvent,
    QMouseEvent,
    QPaintDevice,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
    QResizeEvent,
    QShowEvent,
    QTransform,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QLabel,
    QListView,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QWidget,
)

from texturefriend.grid.model import INCOMPLETE_ROLE, SCORE_ROLE, SIMPLE_ROLE, Index, TextureModel
from texturefriend.grid.prefetch import visible_rows
from texturefriend.grid.selection import KeptSelection
from texturefriend.view.cellsize import RUNG_RATIO, cell_size, scale_cell_size
from texturefriend.view.gestures import pinch_scale, wheel_scale, wheel_zooms
from texturefriend.view.widgets import BORDER_WEIGHT, border_color

CELL_PADDING = 12

SELECTION_INSET = 3
SELECTION_RADIUS = 6

TEXTURE_RADIUS = SELECTION_RADIUS - SELECTION_INSET

# the least a texture's click target spans either way, so a strip a few pixels
# thin still takes a click as easily as a button does
TARGET_MIN = 24

# how far the empty grid's message may run before it wraps, so a window dragged
# wide reads as a line of text in the middle of it rather than as a banner
MESSAGE_WIDTH = 320

# the ring an entry the cache never finished downloading is picked out with. an
# amber saturated enough to hold its own against a texture of any lightness,
# since it is drawn over the image rather than over the background
INCOMPLETE_COLOR = QColor(0xEF, 0x7C, 0x14)
INCOMPLETE_WEIGHT = 2

SIMPLE_COLOR = QColor(0x33, 0x33, 0x33)
SIMPLE_GROUND = QColor(0xFF, 0xFF, 0xFF, 0xB0)
SIMPLE_WEIGHT = 2
SIMPLE_DASH = 2.5

SCORE_GROUND = QColor(0, 0, 0, 0xA0)
SCORE_TEXT = QColor(0xFF, 0xFF, 0xFF)
SCORE_SCALE = 0.8
SCORE_PADDING_X = 4
SCORE_PADDING_Y = 3
SCORE_MARGIN_X = 2
SCORE_MARGIN_Y = 4
SCORE_MIN_CELL = 48

MIN_BAKED_BYTES = 64 * 1024 * 1024
BAKED_SCREENS = 2


def decoration(index: Index) -> QPixmap:
    value = index.data(Qt.ItemDataRole.DecorationRole)

    return value if isinstance(value, QPixmap) else QPixmap()


def slot_size() -> int:
    return round(cell_size()) + SELECTION_INSET * 2


def texture_room(cell: QRect) -> QRect:
    return cell.adjusted(SELECTION_INSET, SELECTION_INSET, -SELECTION_INSET, -SELECTION_INSET)


def fitted(size: QSize, room: QSize) -> QSize:
    """A pixmap's size grown or shrunk to fit the room

    Grown as well, so a cell from before a zoom fills the square its
    replacement will.
    """

    if size.isEmpty():
        return size

    return size.scaled(room, Qt.AspectRatioMode.KeepAspectRatio)


def image_pixels(pixmap: QPixmap, cell: QRect, ratio: float) -> QSize:
    room = texture_room(cell).size()

    # rounded the way cell_pixels is, so a settled cell fits at its own size
    return fitted(pixmap.size(), QSize(round(room.width() * ratio), round(room.height() * ratio)))


def image_box(pixels: QSize, cell: QRect, ratio: float) -> QRectF | None:
    if pixels.isEmpty():
        return None

    room = QRectF(texture_room(cell))
    width = pixels.width() / ratio
    height = pixels.height() / ratio

    left = snapped(room.center().x() - width / 2, ratio)
    top = snapped(room.center().y() - height / 2, ratio)

    return QRectF(left, top, width, height)


def snapped(at: float, ratio: float) -> float:
    # onto a whole device pixel, so a settled cell lands one texel to a pixel.
    # halves go down and right, the way qt centres a box in whole pixels
    return floor(at * ratio + 0.5) / ratio


def target_box(box: QRect, cell: QRect) -> QRect:
    grow_x = max(TARGET_MIN - box.width(), 0) // 2
    grow_y = max(TARGET_MIN - box.height(), 0) // 2

    return box.adjusted(-grow_x, -grow_y, grow_x, grow_y) & cell


def frame_box(box: QRectF | None, cell: QRect) -> QRectF:
    if box is None:
        return QRectF(cell)

    return box.adjusted(-SELECTION_INSET, -SELECTION_INSET, SELECTION_INSET, SELECTION_INSET)


def rounded(rect: QRectF, radius: float) -> QPainterPath:
    path = QPainterPath()
    path.addRoundedRect(rect, radius, radius)

    return path


def ring(box: QRectF, weight: float, inset: float) -> QPainterPath:
    room = inset + weight / 2

    return rounded(box.adjusted(room, room, -room, -room), max(TEXTURE_RADIUS - room, 0))


class BakedCells:
    def __init__(self, budget: int = MIN_BAKED_BYTES) -> None:
        self._budget = budget
        self._bytes = 0
        self._cells: OrderedDict[tuple[int, float, int | None], QPixmap] = OrderedDict()

    def __len__(self) -> int:
        return len(self._cells)

    def make_room(self, screen: int) -> None:
        self._budget = max(MIN_BAKED_BYTES, screen * BAKED_SCREENS)

    def cell(self, pixmap: QPixmap, ratio: float, border: QColor | None) -> QPixmap:
        key = (pixmap.cacheKey(), ratio, border.rgba() if border is not None else None)

        if (baked := self._cells.get(key)) is not None:
            self._cells.move_to_end(key)

            return baked

        baked = bake(pixmap, ratio, border)

        self._cells[key] = baked
        self._bytes += baked_bytes(baked)

        while self._bytes > self._budget and len(self._cells) > 1:
            _, dropped = self._cells.popitem(last=False)
            self._bytes -= baked_bytes(dropped)

        return baked


def baked_bytes(pixmap: QPixmap) -> int:
    return pixmap.width() * pixmap.height() * 4


def screen_bytes(device: QPaintDevice) -> int:
    ratio = device.devicePixelRatioF()

    return round(device.width() * ratio * device.height() * ratio) * 4


def bake(pixmap: QPixmap, ratio: float, border: QColor | None) -> QPixmap:
    baked = QPixmap(pixmap.size())
    baked.setDevicePixelRatio(ratio)
    baked.fill(Qt.GlobalColor.transparent)

    painter = QPainter(baked)
    box = QRectF(QPointF(), baked.deviceIndependentSize())

    paint_texture(painter, texture_brush(pixmap, ratio), box)

    if border is not None:
        mark_border(painter, box, border)

    painter.end()

    return baked


def texture_brush(pixmap: QPixmap, ratio: float) -> QBrush:
    brush = QBrush(pixmap)

    # undoes the ratio, so one texel lands on one pixel
    brush.setTransform(QTransform.fromScale(1 / ratio, 1 / ratio))

    return brush


def paint_texture(painter: QPainter, brush: QBrush, box: QRect | QRectF) -> None:
    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(Qt.PenStyle.NoPen)

    # the brush tiles from its origin, so the texture starts at the box's corner
    painter.setBrushOrigin(box.topLeft())
    painter.setBrush(brush)
    painter.drawPath(rounded(QRectF(box), TEXTURE_RADIUS))
    painter.restore()


def mark_border(painter: QPainter, box: QRectF, color: QColor) -> None:
    weight = BORDER_WEIGHT / painter.device().devicePixelRatioF()

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(color, weight))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(ring(box, weight, 0))
    painter.restore()


def paint_stand_in(painter: QPainter, baked: BakedCells, pixmap: QPixmap, box: QRectF, border: QColor) -> None:
    # a stand-in is baked at its own size and stretched on the way out, so
    # every frame of a zoom draws from the one bake. the hairline goes on
    # after the stretch to stay a device pixel wide
    cell = baked.cell(pixmap, painter.device().devicePixelRatioF(), None)

    painter.save()
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.drawPixmap(box, cell, QRectF(cell.rect()))
    painter.restore()

    mark_border(painter, box, border)


class CellDelegate(QStyledItemDelegate):
    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)

        self._baked = BakedCells()

        self.scores_shown = True

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index: Index) -> None:
        # the selection is drawn here and a cell has no text, focus or
        # background, so the style's item and the option it reads are skipped
        pixmap = decoration(index)
        ratio = painter.device().devicePixelRatioF()
        pixels = image_pixels(pixmap, option.rect, ratio)
        box = image_box(pixels, option.rect, ratio)

        if option.state & QStyle.StateFlag.State_Selected:
            self.mark_selected(painter, frame_box(box, option.rect), option)

        if box is None:
            return

        self._baked.make_room(screen_bytes(painter.device()))

        border = border_color(option.palette)

        if pixmap.size() == pixels:
            painter.drawPixmap(box.topLeft(), self._baked.cell(pixmap, ratio, border))
        else:
            paint_stand_in(painter, self._baked, pixmap, box, border)

        incomplete = bool(index.data(INCOMPLETE_ROLE))

        if index.data(SIMPLE_ROLE):
            self.mark_simple(painter, box, INCOMPLETE_WEIGHT if incomplete else 0)

        if incomplete:
            self.mark_incomplete(painter, box)

        score = index.data(SCORE_ROLE)

        if self.scores_shown and isinstance(score, float) and option.rect.width() >= SCORE_MIN_CELL:
            self.mark_score(painter, box, score, option.font)

    def mark_selected(self, painter: QPainter, rect: QRectF, cell: QStyleOptionViewItem) -> None:
        active = cell.state & QStyle.StateFlag.State_Active
        group = QPalette.ColorGroup.Active if active else QPalette.ColorGroup.Inactive

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(cell.palette.color(group, QPalette.ColorRole.Highlight))
        painter.drawRoundedRect(rect, SELECTION_RADIUS, SELECTION_RADIUS)
        painter.restore()

    def mark_incomplete(self, painter: QPainter, box: QRectF) -> None:
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(INCOMPLETE_COLOR, INCOMPLETE_WEIGHT))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(ring(box, INCOMPLETE_WEIGHT, 0))
        painter.restore()

    def mark_score(self, painter: QPainter, box: QRectF, score: float, font: QFont) -> None:
        text = f"{round(score * 100)}%"

        small = QFont(font)
        small.setPointSizeF(font.pointSizeF() * SCORE_SCALE)
        small.setWeight(QFont.Weight.DemiBold)

        # sized to the digits, which have no descenders to leave room for
        metrics = QFontMetricsF(small)
        width = metrics.horizontalAdvance(text) + SCORE_PADDING_X * 2
        height = metrics.capHeight() + SCORE_PADDING_Y * 2

        badge = QRectF(box.right() - SCORE_MARGIN_X - width, box.bottom() - SCORE_MARGIN_Y - height, width, height)

        # an image too thin to hold the badge has it centred across it instead
        if width + SCORE_MARGIN_X * 2 > box.width():
            badge.moveLeft(box.center().x() - width / 2)

        if height + SCORE_MARGIN_Y * 2 > box.height():
            badge.moveTop(box.center().y() - height / 2)

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(SCORE_GROUND)
        painter.drawRoundedRect(badge, height / 2, height / 2)
        painter.setFont(small)
        painter.setPen(SCORE_TEXT)
        painter.drawText(QPointF(badge.left() + SCORE_PADDING_X, badge.bottom() - SCORE_PADDING_Y), text)
        painter.restore()

    def mark_simple(self, painter: QPainter, box: QRectF, inset: float) -> None:
        path = ring(box, SIMPLE_WEIGHT, inset)
        dashed = QPen(SIMPLE_COLOR, SIMPLE_WEIGHT, Qt.PenStyle.CustomDashLine)
        dashed.setDashPattern([SIMPLE_DASH, SIMPLE_DASH])

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setBrush(Qt.BrushStyle.NoBrush)

        # the pale ring goes down whole and the dark one dashes over it, so a
        # blank of any lightness has one of the two to show it against
        painter.setPen(QPen(SIMPLE_GROUND, SIMPLE_WEIGHT))
        painter.drawPath(path)

        painter.setPen(dashed)
        painter.drawPath(path)

        painter.restore()

    def sizeHint(self, option: QStyleOptionViewItem, index: Index) -> QSize:
        size = slot_size()

        return QSize(size, size)


class EmptyState(QLabel):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        self.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.setForegroundRole(QPalette.ColorRole.Text)

    def set_message(self, message: str) -> None:
        self.setText(message)

        self.setWordWrap(False)

        width = self.sizeHint().width()
        wraps = width > MESSAGE_WIDTH

        self.setWordWrap(wraps)
        self.setFixedWidth(MESSAGE_WIDTH if wraps else width)

        self.adjustSize()


@dataclass(frozen=True)
class Anchor:
    index: Index
    line: int
    fraction: float = 0.0


# the scroll bar's value is a pixel offset, and once rows are hidden or let
# back in it points at other textures, or past the end. the scroll is kept by
# the texture at the top of the view instead, and when that texture is gone
# too, the nearest one after it that is still shown takes its place
@dataclass
class KeptScroll:
    # the texture at the top of the view, then every texture after it in order
    uuids: list[str] = field(default_factory=list)

    # how far down the viewport the first of them sat
    offset: int = 0

    # held on the end, which follows new rows rather than any one texture
    at_end: bool = False

    @classmethod
    def taken(cls, model: TextureModel, row: int, offset: int) -> "KeptScroll":
        return cls([model.texture(after).uuid for after in range(row, model.rowCount())], offset)

    def row(self, model: TextureModel) -> int | None:
        return next((row for uuid in self.uuids if (row := model.row(uuid)) is not None), None)


class TextureGrid(QListView):
    dragged = Signal()
    previewed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)

        self._pinned = False
        self._kept: tuple[KeptSelection, KeptScroll] | None = None
        self._anchor: Anchor | None = None
        self._focus: Anchor | None = None
        self._dragged = False
        self._pressed = QPointF()

        # fusion leaves the scroll bar's outer edge for the frame to draw. other
        # styles close the scroll bar themselves, and their frame lands as a
        # hard line across the top of the window under the title bar
        if self.style().name() != "fusion":
            self.setFrameShape(QFrame.Shape.NoFrame)

        # a child of the viewport rather than of the view, so it is clipped to
        # the area the textures are drawn in and not to the frame around it
        self._empty = EmptyState(self.viewport())
        self.verticalScrollBar().rangeChanged.connect(self.apply_pin)
        self.verticalScrollBar().actionTriggered.connect(self.unpin)

        self.sync_empty()

    def set_message(self, message: str) -> None:
        self._empty.set_message(message)

        self.centre_empty()

    def is_empty(self) -> bool:
        model = self.model()

        return model is None or model.rowCount() == 0

    def setModel(self, model: QAbstractItemModel | None) -> None:
        old = self.model()

        if old is not None:
            old.modelReset.disconnect(self.sync_empty)
            old.rowsInserted.disconnect(self.sync_empty)
            old.rowsRemoved.disconnect(self.sync_empty)
            old.modelAboutToBeReset.disconnect(self.hold_view)
            old.modelReset.disconnect(self.release_view)

        super().setModel(model)

        if model is not None:
            model.modelReset.connect(self.sync_empty)
            model.rowsInserted.connect(self.sync_empty)
            model.rowsRemoved.connect(self.sync_empty)

            # filtering, ranking and hiding rows reset the model, which drops
            # the selection and leaves the scroll bar pointing at other rows
            model.modelAboutToBeReset.connect(self.hold_view)
            model.modelReset.connect(self.release_view)

        self.sync_empty()

    def sync_empty(self) -> None:
        # a grid with textures in it says what it holds by showing them, and
        # the panel would only be laid over the top of them
        self._empty.setVisible(self.is_empty())

    def pin_to_bottom(self) -> None:
        self._pinned = True

        self.apply_pin()

    def apply_pin(self) -> None:
        if self._pinned:
            self.scrollToBottom()

    def unpin(self) -> None:
        # the view has been moved on purpose, so neither the place it was held
        # at nor the cell it was looking at describes it any more
        self._pinned = False
        self._anchor = None
        self._focus = None

    def selected_index(self) -> QModelIndex:
        selection = self.selectionModel()
        current = self.currentIndex()

        if current.isValid() and selection.isSelected(current):
            return current

        selected = selection.selectedIndexes()

        return selected[-1] if selected else QModelIndex()

    def hold_view(self) -> None:
        self._kept = self.kept_selection(), self.kept_scroll()

    def release_view(self) -> None:
        if self._kept is None:
            return

        (selection, scroll), self._kept = self._kept, None

        # putting the current row back scrolls to it, so the scroll goes back last
        self.restore_selection(selection)
        self.restore_scroll(scroll)

    def kept_selection(self) -> KeptSelection:
        model = self.model()

        if not isinstance(model, TextureModel):
            return KeptSelection()

        current = self.selected_index()

        return KeptSelection.taken(
            model,
            [index.row() for index in self.selectionModel().selectedIndexes()],
            current.row() if current.isValid() else None,
        )

    def restore_selection(self, kept: KeptSelection) -> None:
        model = self.model()

        if isinstance(model, TextureModel):
            kept.restore(model, self.selectionModel())

    def kept_scroll(self) -> KeptScroll:
        if self._pinned:
            return KeptScroll(at_end=True)

        model = self.model()
        index = self.topmost()

        if not (isinstance(model, TextureModel) and index.isValid()):
            return KeptScroll()

        return KeptScroll.taken(model, index.row(), self.visualRect(index).top())

    def restore_scroll(self, kept: KeptScroll) -> None:
        if kept.at_end:
            self.pin_to_bottom()
            return

        model = self.model()

        if not isinstance(model, TextureModel):
            return

        row = kept.row(model)

        if row is None:
            return

        self.unpin()

        # the rows are laid out lazily, and the row's place is not known until they are
        self.executeDelayedItemsLayout()
        self.restore_anchor(Anchor(QPersistentModelIndex(model.index(row, 0)), kept.offset))

    def anchor(self) -> Anchor | None:
        if self._pinned:
            return None

        if self._anchor is None or not self._anchor.index.isValid():
            self._anchor = self.take_anchor()

        return self._anchor

    def take_anchor(self) -> Anchor | None:
        if self.model() is None:
            return None

        index: Index = self.currentIndex()

        if not (index.isValid() and self.viewport().rect().intersects(self.visualRect(index))):
            index = self.topmost()

        if not index.isValid():
            return None

        return Anchor(QPersistentModelIndex(index), self.visualRect(index).top())

    def focus(self) -> Anchor | None:
        if self._pinned:
            return None

        # kept across a whole run of zooms, so rounding never walks the view off
        if self._focus is None or not self._focus.index.isValid():
            self._focus = self.take_focus()

        # the cell a resize holds onto moves with the zoom
        self._anchor = None

        return self._focus

    def take_focus(self) -> Anchor | None:
        middle = self.viewport().rect().center()
        index = self.nearest(middle)

        if not index.isValid():
            return None

        cell = self.visualRect(index)

        return Anchor(QPersistentModelIndex(index), middle.y(), (middle.y() - cell.top()) / max(cell.height(), 1))

    def restore_anchor(self, anchor: Anchor | None) -> None:
        if anchor is None or not anchor.index.isValid():
            return

        bar = self.verticalScrollBar()
        cell = self.visualRect(anchor.index)
        at = cell.top() + round(anchor.fraction * cell.height())

        bar.setValue(bar.value() + at - anchor.line)

    def visible(self) -> tuple[TextureModel, int, int] | None:
        model = self.model()

        if not isinstance(model, TextureModel):
            return None

        rows = visible_rows(self, model)

        return None if rows is None else (model, *rows)

    def nearest(self, point: QPoint) -> Index:
        visible = self.visible()

        if visible is None:
            return QModelIndex()

        model, first, last = visible

        def distance(row: int) -> int:
            return (self.visualRect(model.index(row, 0)).center() - point).manhattanLength()

        return model.index(min(range(first, last + 1), key=distance), 0)

    def topmost(self) -> Index:
        visible = self.visible()

        if visible is None:
            return QModelIndex()

        # the rows are laid out in order, so the first one on screen is the one
        # in the top left corner
        model, first, _ = visible

        return model.index(first, 0)

    def indexAt(self, point: QPoint) -> QModelIndex:
        index = super().indexAt(point)

        if not index.isValid():
            return index

        return index if self.target(index).contains(point) else QModelIndex()

    def target(self, index: Index) -> QRect:
        cell = self.visualRect(index)
        ratio = self.viewport().devicePixelRatioF()
        box = image_box(image_pixels(decoration(index), cell, ratio), cell, ratio)

        return cell if box is None else target_box(box.toAlignedRect(), cell)

    def setSelection(self, rect: QRect, command: QItemSelectionModel.SelectionFlag) -> None:
        box = rect.normalized()
        reach = QApplication.startDragDistance()

        if box.width() > reach or box.height() > reach:
            selection = self.touched(box)
        else:
            pressed = self.indexAt(rect.topLeft())
            selection = QItemSelection(pressed, pressed) if pressed.isValid() else QItemSelection()

        self.selectionModel().select(selection, command)

    def touched(self, box: QRect) -> QItemSelection:
        model = self.model()
        selection = QItemSelection()

        if model is None:
            return selection

        rows = range(model.rowCount())

        # the grid lays rows out in order, so the cells level with the box are
        # one run of them
        first = bisect_left(rows, box.top(), key=lambda row: self.visualRect(model.index(row, 0)).bottom())
        last = bisect_right(rows, box.bottom(), key=lambda row: self.visualRect(model.index(row, 0)).top())

        start: Index | None = None
        end: Index | None = None

        for row in range(first, last):
            index = model.index(row, 0)
            cell = self.visualRect(index)

            # only a cell the box's edge cuts through needs its target measured
            if not box.contains(cell) and not self.target(index).intersects(box):
                continue

            if end is not None and end.row() == row - 1:
                end = index
                continue

            if start is not None and end is not None:
                selection.select(start, end)

            start = end = index

        if start is not None and end is not None:
            selection.select(start, end)

        return selection

    def scrollTo(self, index: Index, hint: QListView.ScrollHint = QListView.ScrollHint.EnsureVisible) -> None:
        # something has a particular texture it wants in view, which outranks
        # the standing wish for the end of the grid
        self.unpin()

        super().scrollTo(index, hint)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)

        self.apply_pin()

    def resizeEvent(self, event: QResizeEvent) -> None:
        anchor = self.anchor()

        # the middle of the view moves with its size
        self._focus = None

        super().resizeEvent(event)

        self.executeDelayedItemsLayout()
        self.restore_anchor(anchor)

        self.apply_pin()
        self.centre_empty()

    def centre_empty(self) -> None:
        viewport = self.viewport().rect()

        # a viewport too small to hold the panel crops it rather than letting
        # it hang off the edges, so what is left of it stays in the middle
        box = QRect(QPoint(), self._empty.sizeHint().boundedTo(viewport.size()))
        box.moveCenter(viewport.center())

        self._empty.setGeometry(box)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self._dragged = False
        self._pressed = event.position()

        self.unpin()

        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragged and event.buttons() != Qt.MouseButton.NoButton:
            return

        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        dragged, self._dragged = self._dragged, False

        if dragged:
            return

        drift = event.position() - self._pressed

        if drift.manhattanLength() < QApplication.startDragDistance():
            event = QMouseEvent(
                event.type(),
                self._pressed,
                event.scenePosition() - drift,
                event.globalPosition() - drift,
                event.button(),
                event.buttons(),
                event.modifiers(),
                event.pointingDevice(),
            )

        super().mouseReleaseEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if wheel_zooms(event):
            event.accept()
            scale_cell_size(wheel_scale(event, RUNG_RATIO))
            return

        self.unpin()

        super().wheelEvent(event)

    def viewportEvent(self, event: QEvent) -> bool:
        scale = pinch_scale(event)

        if scale is None:
            return super().viewportEvent(event)

        scale_cell_size(scale)

        return True

    def keyPressEvent(self, event: QKeyEvent) -> None:
        self.unpin()

        if event.key() == Qt.Key.Key_Space:
            self.previewed.emit()
            return

        super().keyPressEvent(event)

    def has_selection(self) -> bool:
        selection = self.selectionModel()

        return selection is not None and bool(selection.selectedIndexes())

    def startDrag(self, actions: Qt.DropAction) -> None:
        self._dragged = True

        self.dragged.emit()
