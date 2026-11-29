"""Regenerate the Windows ICO from the title bar's SVG."""
from io import BytesIO

from PIL import Image
from PySide6.QtCore import QBuffer, QIODevice, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtSvg import QSvgRenderer

from studio.branding import APP_ICON, WAVE_LOGO


def main():
    renderer = QSvgRenderer(str(WAVE_LOGO))
    if not renderer.isValid():
        raise ValueError(f"Invalid SVG: {WAVE_LOGO}")
    master = QImage(1024, 1024, QImage.Format_ARGB32_Premultiplied)
    master.fill(Qt.transparent)
    with QPainter(master) as painter:
        painter.setRenderHint(QPainter.Antialiasing)
        renderer.render(painter)

    buffer = QBuffer()
    buffer.open(QIODevice.WriteOnly)
    if not master.save(buffer, "PNG"):
        raise OSError("Could not rasterize the SVG as PNG")
    dimensions = (16, 24, 32, 48, 64, 128, 256)
    with Image.open(BytesIO(bytes(buffer.data()))) as raster:
        raster.save(APP_ICON, sizes=[(size, size) for size in dimensions], bitmap_format="bmp")


if __name__ == "__main__":
    main()
