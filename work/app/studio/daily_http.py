"""Qt HTTP transport and background jobs for Daily Picks."""
import hashlib
import io
import itertools
import threading
from pathlib import Path
from urllib.parse import unquote

from PySide6.QtCore import (QBuffer, QEventLoop, QIODevice, QObject, QRunnable, QSize,
                            QThreadPool, QTimer, QUrl, Qt, Signal, Slot)
from PIL import Image, ImageFilter
from PySide6.QtGui import QImage, QImageReader
from PySide6.QtNetwork import (QNetworkAccessManager, QNetworkProxy, QNetworkProxyFactory,
                               QNetworkProxyQuery, QNetworkReply, QNetworkRequest)

from .daily_picks import HttpError, NetworkError, PicksError, parse_proxy, write_atomic


class HttpTransport:
    def __init__(self, proxy, stop):
        self.stop = stop
        self.proxy = parse_proxy(proxy)
        self.manager = QNetworkAccessManager()

    def select_proxy(self, url):
        if self.proxy:
            kind = QNetworkProxy.HttpProxy if self.proxy.scheme == "http" else QNetworkProxy.Socks5Proxy
            return QNetworkProxy(kind, self.proxy.hostname, self.proxy.port,
                                 unquote(self.proxy.username or ""), unquote(self.proxy.password or ""))
        proxies = QNetworkProxyFactory.systemProxyForQuery(QNetworkProxyQuery(url))
        return proxies[0] if proxies else QNetworkProxy(QNetworkProxy.NoProxy)

    def get_bytes(self, url, headers=None, data=None, *, max_bytes=8 * 1024 * 1024,
                  cover=False):
        url = QUrl(url)
        for _ in range(4):
            raw, status, redirect = self._request(url, headers or {}, data, max_bytes)
            if status is not None and 200 <= status < 300:
                return raw
            # Covers are public. API requests always stay on the selected origin.
            if cover and redirect and 300 <= status < 400:
                url = url.resolved(redirect)
                if url.scheme() != "https" or not url.host() or url.userInfo():
                    break
                continue
            if status is not None:
                raise HttpError(status)
            break
        raise NetworkError("HTTP 请求未完成。")

    def _request(self, url, headers, data, max_bytes):
        if self.stop.is_set():
            raise NetworkError("请求已取消。")
        self.manager.setProxy(self.select_proxy(url))
        req = QNetworkRequest(url)
        req.setAttribute(QNetworkRequest.RedirectPolicyAttribute, QNetworkRequest.ManualRedirectPolicy)
        for name, value in headers.items():
            req.setRawHeader(name.encode("ascii"), str(value).encode("utf-8"))
        reply = self.manager.get(req) if data is None else self.manager.post(req, data)
        loop = QEventLoop()
        deadline = QTimer()
        deadline.setSingleShot(True)
        deadline.timeout.connect(reply.abort)
        cancel_timer = QTimer()
        cancel_timer.timeout.connect(lambda: reply.abort() if self.stop.is_set() else None)
        body = bytearray()
        too_large = False

        def read():
            nonlocal too_large
            if not reply.isOpen():
                return
            if len(body) + reply.bytesAvailable() > max_bytes:
                too_large = True
                reply.abort()
                return
            body.extend(bytes(reply.readAll()))

        reply.readyRead.connect(read)
        reply.finished.connect(loop.quit)
        deadline.start(7500)
        cancel_timer.start(100)
        if not reply.isFinished():
            loop.exec()
        read()
        deadline.stop()
        cancel_timer.stop()
        status = reply.attribute(QNetworkRequest.HttpStatusCodeAttribute)
        redirect = reply.attribute(QNetworkRequest.RedirectionTargetAttribute)
        error = reply.error()
        reply.deleteLater()
        if too_large:
            raise NetworkError("HTTP 响应超过大小限制。")
        if self.stop.is_set() or (error != QNetworkReply.NoError and (status is None or status < 400)):
            raise NetworkError("网络请求失败或超时。")
        return bytes(body), status, redirect


def _cover_image(data):
    buffer = QBuffer()
    buffer.setData(data)
    buffer.open(QIODevice.ReadOnly)
    reader = QImageReader(buffer)
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid() and max(size.width(), size.height()) > 720:
        reader.setScaledSize(size.scaled(QSize(720, 720), Qt.KeepAspectRatio))
    return reader.read()


def _cover_pair(image, path, *, cached):
    blurred_path = path.with_suffix(".blur-v2.png")
    if cached and blurred_path.is_file():
        blurred = QImage(str(blurred_path))
        if not blurred.isNull() and blurred.size() == image.size():
            return image, blurred
    rgba = image.convertToFormat(QImage.Format_RGBA8888)
    layer = Image.frombytes("RGBA", (rgba.width(), rgba.height()), bytes(rgba.constBits()))
    flattened = Image.new("RGB", layer.size, "#f8fafc")
    flattened.paste(layer, mask=layer.getchannel("A"))
    radius = max(2, min(17 * layer.width / 180, 17 * layer.height / 128))
    data = io.BytesIO()
    flattened.filter(ImageFilter.GaussianBlur(radius)).save(data, format="PNG")
    png = data.getvalue()
    try:
        write_atomic(blurred_path, png)
    except OSError:
        pass
    return image, QImage.fromData(png)


def fetch_cover(root, url, proxy, stop):
    address = QUrl(url)
    if address.scheme() != "https" or not address.host() or address.userInfo():
        raise NetworkError("封面地址无效。")
    path = Path(root) / "covers" / hashlib.sha256(url.encode("utf-8")).hexdigest()
    if path.is_file() and path.stat().st_size <= 8 * 1024 * 1024:
        image = _cover_image(path.read_bytes())
        if not image.isNull():
            return _cover_pair(image, path, cached=True)
    data = HttpTransport(proxy, stop).get_bytes(url, {"Accept": "image/*"}, cover=True)
    image = _cover_image(data)
    if image.isNull():
        raise NetworkError("封面无法解码。")
    try:
        write_atomic(path, data)
    except OSError:
        pass
    return _cover_pair(image, path, cached=False)


class _Result(QObject):
    delivered = Signal(int, object, str)


class _Job(QRunnable):
    def __init__(self, number, operation, stop):
        super().__init__()
        self.number = number
        self.operation = operation
        self.stop = stop
        self.result = _Result()

    def run(self):
        value, error = None, ""
        try:
            if not self.stop.is_set():
                value = self.operation(self.stop)
        except PicksError as exc:
            error = str(exc)
        except (OSError, ValueError):
            error = "无法读取或保存本地推荐数据。"
        except Exception:
            error = "每日推荐暂不可用，请重试。"
        self.result.delivered.emit(self.number, value, error)


class Background(QObject):
    def __init__(self, workers, parent=None):
        super().__init__(parent)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(workers)
        self.stop = threading.Event()
        self.numbers = itertools.count()
        self.pending = {}

    def start(self, operation, callback):
        number = next(self.numbers)
        worker = _Job(number, operation, self.stop)
        self.pending[number] = callback
        worker.result.delivered.connect(self._delivered, Qt.QueuedConnection)
        self.pool.start(worker)

    @Slot(int, object, str)
    def _delivered(self, number, value, error):
        callback = self.pending.pop(number, None)
        if callback and not self.stop.is_set():
            callback(value, error)

    def cancel(self):
        self.stop.set()
        self.pending.clear()
        self.pool.clear()

    def reset(self):
        self.cancel()
        self.stop = threading.Event()
