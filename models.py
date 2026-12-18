import logging
import threading
import typing
from collections.abc import Iterable
from dataclasses import dataclass, fields, is_dataclass
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from telegram.tdjson import TDJson

from common import handle_threading, ping_url


@dataclass
class ProxyTypeSocks5:
    username: str = ""
    password: str = ""

    @property
    def type(self):
        return "proxyTypeSocks5"


@dataclass
class ProxyTypeHttp:
    username: str = ""
    password: str = ""
    http_only: bool = False

    @property
    def type(self):
        return "proxyTypeHttp"


@dataclass
class ProxyTypeMtproto:
    secret: str

    @property
    def type(self):
        return "proxyTypeMtproto"


ProxyType = ProxyTypeSocks5 | ProxyTypeHttp | ProxyTypeMtproto

TYPES = {
    "proxy": ProxyTypeMtproto,
    "socks": ProxyTypeSocks5,
    "http": ProxyTypeHttp,
}


@dataclass
class Proxy:
    server: str
    port: int
    type: ProxyType

    @property
    def uri(self):
        return Proxy.to_uri(self)

    @classmethod
    def from_uri(cls, uri: str):
        try:
            parsed = urlparse(uri)

            type_string = parsed.netloc if parsed.scheme == "tg" else parsed.path.partition("/")[-1]
            params = {x: y.pop() for x, y in parse_qs(parsed.query).items()}

            server = params.pop("server")
            port = int(params.pop("port"))
            TYPE = TYPES[type_string]
            valid_keys = [field.name for field in fields(TYPE)]
            valid_params = {k: params[k] for k in valid_keys if k in params}
            type_class = TYPE(**valid_params)
        except BaseException as err:
            logging.debug("an error occurred during conversion: %s", err)
            return None
        return Proxy(server, port, type_class)

    @classmethod
    def to_uri(cls, obj: "Proxy") -> str:
        type_string = None
        for k, v in TYPES.items():
            if isinstance(obj.type, v):
                type_string = k
                break
        assert type_string
        params = {"server": obj.server, "port": str(obj.port)}
        valid_keys = [f.name for f in fields(obj.type)]
        for k in valid_keys:
            params[k] = getattr(obj.type, k)
        query = urlencode(params)
        path = f"/{type_string}"
        return urlunparse(("https", "t.me", path, "", query, ""))


def _resolve_name(obj):
    o_type = obj if isinstance(obj, str) else type(obj).__name__
    o_type = o_type[0].lower() + o_type[1:]
    return o_type


def _asdict(obj):
    if is_dataclass(obj):
        result = {}
        for f in fields(obj):
            result[_resolve_name(f.name)] = _asdict(getattr(obj, f.name))
        result["@type"] = _resolve_name(obj)
        return result
    return obj


class Mint:
    """
    Mini Telegram Representative Object for TDJson's
    API, tailored for this specific purpose
    """

    mock_params: typing.ClassVar = {
        "@type": "setTdlibParameters",
        "api_id": 1,  # type matters
        "files_directory": ".telegram",  # to keep the dir-tree clean
        "system_language_code": "en",
        "device_model": "mock",  # all the provided keys are required
        "application_version": "pock",
        "api_hash": "hock",
        "@extra": {"request_id": "params"},
    }

    def __init__(self, tdlib_path=None):
        self.tg = self.init_telegram(tdlib_path)
        self.results: list[tuple[str, int]] = []

    @classmethod
    def init_telegram(cls, tdlib_path=None):
        tg = TDJson(tdlib_path, 0)
        tg.send(cls.mock_params)
        # to keep receiving updates until the
        # expected initial communication ends
        while True:
            value = tg.receive() or {}
            match value.get("@type"):
                case "updateConnectionState":
                    break
                case "error":
                    raise RuntimeError(value)
        return tg

    def test(self, proxies: Iterable[Proxy], max_workers=64):
        self._tests = list(proxies)
        receive_locker = threading.Lock()
        ref_cont = [0]

        def single(proxy):
            query = {
                "@type": "pingProxy",
                "proxy": _asdict(proxy),
                "@extra": {"i": ref_cont[0]},
            }
            self.tg.send(query)
            ref_cont[0] += 1
            with receive_locker:
                # not necessarily the request that's been just sent, but generally helps ...
                result = self.tg.receive()  # keep track of total sent/received requests
            self.handle_result(result)

        for _ in handle_threading(proxies, single, max_workers):
            pass

    def handle_result(self, result):
        extra = result.get("@extra") if result else {}
        i = extra.get("i")
        if not i:
            return

        proxy: Proxy = self._tests[i]
        uri = proxy.uri
        mutual = f"/{i:<3}"

        if result["@type"] == "seconds":
            ms = int(result["seconds"] * 1000)
            logging.info(f"[green]{mutual} %4dms %s", ms, uri)
            self.results.append((uri, ms))
        else:
            code, message = map(result.get, ["code", "message"])
            logging.error(f"[red]{mutual} %4d %s [/][dim]%s", code, message, uri)
        print(f"total: {len(self._tests)}\r", end="")  # end="\r" messes up on keyboard interrupt


class GenericManager:
    def __init__(self, target: str, timeout=5):
        self._i = self._total = 0
        if "://" not in target:
            target = "https://" + target
        self.target = target
        self.timeout = timeout

    def _submitter(self, uri):
        proxies = {"http": uri, "https": uri}
        extra = {"markup": True}
        ping, message = 0, ""

        try:
            ping, status = ping_url(self.target, True, proxies=proxies, timeout=self.timeout)
        except Exception as error:
            message = f"{error.__class__.__name__}: [red]{error.__doc__ or ''} - uri: {uri}"
            firstline = message.splitlines()[0]
            logging.error(firstline, extra=extra)
            logging.debug("more info on the previous error: %s", repr(error))
            # logging.error(repr(error))
        else:
            logging.info(f"[italic green]{uri} status:{status} {ping}ms", extra=extra)

        self._i += 1
        print(f"id: {self._i}/{self._total}\r", end="")
        return (uri, ping, message) if message else (uri, ping)

    def ping_proxies(self, proxies):
        self._total = len(proxies)
        yield from handle_threading(proxies, self._submitter)
