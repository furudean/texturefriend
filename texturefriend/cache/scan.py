import logging
import threading
import time
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field, replace

from PySide6.QtCore import QObject, QRunnable, QSize, Qt, QThreadPool, QTimer, Signal, Slot
from PySide6.QtGui import QImage
from texture_courier import Texture, TextureCacheError, Thumbnail

from texturefriend.cache.color import (
    BLIND_BASE_BYTES,
    CLEAR_MIN_PIXELS,
    FLAT_BASE_BYTES,
    FLAT_MAX_DENSITY,
    ColorIndex,
    Signature,
    packed,
    palette,
    signature,
)
from texturefriend.cache.decode import GREY_ALPHA, POOL_THREADS, RGBA
from texturefriend.cache.likeness import Descriptor, LikenessIndex, describe
from texturefriend.view.images import decode_image, thumbnail_pixels

log = logging.getLogger(__name__)

PLACEHOLDER_BYTE = 0x80

SLICE_SECONDS = 0.004

# more than the threads, so a thread that finishes has its next decode waiting
COLORS_IN_FLIGHT = POOL_THREADS * 2


def placeholder(kept: Thumbnail) -> bool:
    return bool(kept.pixels) and kept.pixels.count(PLACEHOLDER_BYTE) == len(kept.pixels)


@dataclass(frozen=True)
class Scan:
    """What a pass over a cache found, a row to an entry"""

    colors: ColorIndex
    likeness: LikenessIndex

    # false until the incomplete textures are read
    everything: bool = True
    alpha: set[int] = field(default_factory=set)
    opaque: set[int] = field(default_factory=set)


@dataclass(frozen=True)
class Traits:
    signature: Signature | None
    descriptor: Descriptor | None
    alpha: bool | None = None


type Stamp = tuple[str, int, int]

type KnownTraits = dict[Stamp, Traits]


def stamp(texture: Texture) -> Stamp:
    return texture.uuid, texture.image_size, texture.body_size


def forget_gone(known: KnownTraits, textures: Iterable[Texture]) -> None:
    """Drop the traits of textures the cache has evicted or rewritten"""

    live = {stamp(texture) for texture in textures}

    for key in [key for key in known if key not in live]:
        del known[key]


def wants_colors(texture: Texture, found: Traits) -> bool:
    return found.signature is not None and not found.signature.flat and texture.complete


def color_pixels(texture: Texture, reads: threading.Lock) -> bytes | None:
    try:
        with reads:
            codestream = texture.codestream()

        # decode at reduced resolution. we compromise quality over speed
        image = decode_image(codestream, fit=QSize(64, 64))
    except (TextureCacheError, OSError) as e:
        log.debug("no color decode for %s: %s", texture.uuid, e)

        return None

    # every other pixel each way quarters the color count, the scan's main cost.
    # a sample still crosses a thin line that a smooth downscale would blend away
    sampled = image.scaled(
        max(1, image.width() // 2),
        max(1, image.height() // 2),
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.FastTransformation,
    )

    return packed(sampled)


def colored(found: Traits, raw: bytes | None) -> Traits:
    if not raw or found.signature is None:
        return found

    return replace(found, signature=replace(found.signature, colors=palette(raw) or []))


class ColorSignals(QObject):
    landed = Signal(int, object, object, object)


class ColorTask(QRunnable):
    def __init__(self, row: int, texture: Texture, found: Traits, reads: threading.Lock, signals: ColorSignals):
        super().__init__()

        self._row = row
        self._texture = texture
        self._found = found
        self._reads = reads
        self._signals = signals

    @Slot()
    def run(self) -> None:
        self._signals.landed.emit(self._row, self._texture, self._found, color_pixels(self._texture, self._reads))


class CacheScan(QObject):
    done = Signal(object)

    def __init__(
        self,
        textures: list[Texture],
        known: KnownTraits | None = None,
        parent: QObject | None = None,
        reads: threading.Lock | None = None,
    ) -> None:
        super().__init__(parent)

        self._known: KnownTraits = known if known is not None else {}
        self._reads = reads if reads is not None else threading.Lock()

        self._colors = ColorIndex(len(textures))
        self._likeness = LikenessIndex(len(textures))
        self._alpha: set[int] = set()
        self._opaque: set[int] = set()

        self._left: deque[tuple[int, Texture]] = deque()
        self._held: list[tuple[int, Texture]] = []

        self._landed: deque[tuple[int, Texture, Traits, bytes | None]] = deque()
        self._flying = 0
        self._paused = False
        self._cancelled = False

        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(POOL_THREADS)

        self._signals = ColorSignals(self)
        self._signals.landed.connect(self.land)

        for row, texture in enumerate(textures):
            found = self._known.get(stamp(texture))

            if found is not None:
                self.file(row, found)
            elif texture.complete:
                self._left.append((row, texture))
            else:
                self._held.append((row, texture))

        # a zero interval fires once per pass of the event loop, so a slice runs
        # after whatever input and repaints were waiting
        self._timer = QTimer(self)
        self._timer.setInterval(0)
        self._timer.timeout.connect(self.step)

    def start(self) -> None:
        self.step()
        self.resume()

    def read_incomplete(self) -> None:
        self._left.extend(self._held)
        self._held = []

        self.resume()

    def cancel(self) -> None:
        self._cancelled = True
        self._left.clear()
        self._held = []
        self._landed.clear()
        self._timer.stop()

        self._pool.clear()
        self._pool.waitForDone()

    def pause(self) -> None:
        self._paused = True
        self._timer.stop()

    def resume(self) -> None:
        self._paused = False

        if self._left or self._landed:
            self._timer.start()

    @Slot()
    def step(self) -> None:
        stop = time.perf_counter() + SLICE_SECONDS

        while True:
            if self._landed:
                self.file_landed(*self._landed.popleft())
            elif self._left and self._flying < COLORS_IN_FLIGHT:
                self.read(*self._left.popleft())
            else:
                break

            if time.perf_counter() >= stop:
                return

        # whatever is left waits on a decode, and its landing starts the timer again
        self._timer.stop()

        if not self._flying:
            self.done.emit(
                Scan(self._colors, self._likeness, everything=not self._held, alpha=self._alpha, opaque=self._opaque)
            )

    def read(self, row: int, texture: Texture) -> None:
        key = stamp(texture)
        found = self._known.get(key)

        if found is None:
            found = self.traits(texture) or Traits(None, None)

            if wants_colors(texture, found):
                self._flying += 1
                self._pool.start(ColorTask(row, texture, found, self._reads, self._signals))

                return

            self._known[key] = found

        self.file(row, found)

    @Slot(int, object, object, object)
    def land(self, row: int, texture: Texture, found: Traits, raw: bytes | None) -> None:
        if self._cancelled:
            return

        self._flying -= 1
        self._landed.append((row, texture, found, raw))

        if not self._paused:
            self._timer.start()

    def file_landed(self, row: int, texture: Texture, found: Traits, raw: bytes | None) -> None:
        key = stamp(texture)

        # the inspector may have asked for this texture while it was out
        known = self._known.get(key)

        if known is None:
            known = self._known[key] = colored(found, raw)

        self.file(row, known)

    def known(self, texture: Texture) -> Traits:
        key = stamp(texture)
        found = self._known.get(key)

        if found is None:
            found = self.traits(texture) or Traits(None, None)

            if wants_colors(texture, found):
                found = colored(found, color_pixels(texture, self._reads))

            self._known[key] = found

        return found

    def file(self, row: int, found: Traits) -> None:
        if found.signature is not None:
            self._colors.add(row, found.signature)

        if found.descriptor is not None:
            self._likeness.add(row, found.descriptor)

        if found.alpha is not None:
            (self._alpha if found.alpha else self._opaque).add(row)

    def traits(self, texture: Texture) -> Traits | None:
        kept = self.thumbnail(texture)

        if kept is None:
            return None

        image = thumbnail_pixels(kept)

        if image.isNull():
            return None

        return Traits(self.signature(texture, kept, image), describe(image), kept.components in (GREY_ALPHA, RGBA))

    def thumbnail(self, texture: Texture) -> Thumbnail | None:
        try:
            kept = texture.thumbnail
        except (TextureCacheError, OSError) as e:
            # a texture with no readable thumbnail has nothing to be filed
            # under, which leaves it out of the indexes rather than stopping the scan
            log.debug("no thumbnail for %s: %s", texture.uuid, e)

            return None

        if kept is not None and placeholder(kept):
            log.debug("thumbnail for %s is the viewer's fill", texture.uuid)

            return None

        return kept

    def signature(self, texture: Texture, kept: Thumbnail, image: QImage) -> Signature | None:
        found = signature(image)

        if found is None or not found.flat:
            return found

        if not texture.complete or self.dense(texture, kept, clear=found.clear):
            return replace(found, flat=False, clear=False)

        return found

    def dense(self, texture: Texture, kept: Thumbnail, *, clear: bool = False) -> bool:
        if not kept.width or not kept.height:
            return False

        if kept.width * kept.height == 1:
            return texture.image_size > BLIND_BASE_BYTES

        width, height = kept.texture_dimensions
        pixels = width * height

        if clear and pixels < CLEAR_MIN_PIXELS:
            return False

        return texture.image_size > FLAT_BASE_BYTES + pixels * FLAT_MAX_DENSITY
