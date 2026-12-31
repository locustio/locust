from __future__ import annotations

from locust.exception import (
    CatchResponseError,
    InterruptTaskSet,
    LocustError,
    RescheduleTask,
    RescheduleTaskImmediately,
    ResponseError,
    StopTest,
    StopUser,
)
from locust.user import User
from locust.user.users import RestMixin
from locust.util.deprecation import DeprecatedFastHttpLocustClass as FastHttpLocust  # noqa: F401

import json
import json as unshadowed_json  # some methods take a named parameter called json
import re
import socket
import time
import zlib
from base64 import b64encode
from codecs import getincrementaldecoder
from collections.abc import Mapping
from contextlib import contextmanager
from http.cookiejar import CookieJar
from ssl import SSLError
from typing import TYPE_CHECKING
from urllib.parse import urlencode, urlparse, urlunparse

import gevent
from charset_normalizer import detect
from gevent.timeout import Timeout
from geventhttpclient._parser import HTTPParseError
from geventhttpclient.client import HTTPClientPool
from geventhttpclient.header import Headers
from geventhttpclient.response import HTTPConnectionClosed, HTTPSocketPoolResponse
from geventhttpclient.useragent import CompatRequest, CompatResponse, UserAgent
from geventhttpclient.useragent import RequestError as ConnectionError  # rename for backwards compatibility

# borrow requests's content-type header and URL credentials parsing
from requests.utils import get_auth_from_url, get_encoding_from_headers

if TYPE_CHECKING:
    from collections.abc import Callable, Generator
    from typing import Any, TypedDict, Unpack

    class PostKwargs(TypedDict, total=False):
        name: str | None
        catch_response: bool
        stream: bool
        headers: dict | None
        auth: tuple[str | bytes, str | bytes] | None
        allow_redirects: bool
        context: dict
        params: dict | None
        files: dict | None

    class PutKwargs(PostKwargs, total=False):
        json: Any

    class PatchKwargs(PostKwargs, total=False):
        json: Any

    class RESTKwargs(PostKwargs, total=False):
        data: str | dict | list | tuple | None
        json: Any


# Monkey patch geventhttpclient.useragent.CompatRequest so that Cookiejar works with Python >= 3.3
# More info: https://github.com/requests/requests/pull/871
CompatRequest.unverifiable = False

# Workaround for AttributeError: 'CompatRequest' object has no attribute 'type' in Cookiejar
# https://github.com/locustio/locust/issues/1138
# Might allow secure cookies over non-secure connections but that is a minor concern in a load testing tool
CompatRequest.type = "https"

# Regexp for checking if an absolute URL was specified
absolute_http_url_regexp = re.compile(r"^https?://", re.IGNORECASE)

# List of exceptions that can be raised by geventhttpclient when sending an HTTP request,
# and that should result in a Locust failure
FAILURE_EXCEPTIONS = (
    ConnectionError,
    ConnectionRefusedError,
    ConnectionResetError,
    socket.error,
    SSLError,
    Timeout,
    HTTPConnectionClosed,
    HTTPParseError,
    zlib.error,
)


def _construct_basic_auth_str(username, password):
    """Construct Authorization header value to be used in HTTP Basic Auth"""
    if isinstance(username, str):
        username = username.encode("latin1")
    if isinstance(password, str):
        password = password.encode("latin1")
    return "Basic " + b64encode(b":".join((username, password))).strip().decode("ascii")


def _encode_form(data: Mapping | list | tuple) -> str:
    """Encode a dict or a list of (key, value) pairs as a form, like requests does: a list value
    is sent as one field per item ("arg=a&arg=b"), and a None value is left out"""
    fields: list[tuple[Any, Any]] = []
    for key, values in data.items() if isinstance(data, Mapping) else data:
        if isinstance(values, (str, bytes)) or not hasattr(values, "__iter__"):
            values = [values]
        fields.extend((key, value) for value in values if value is not None)
    return urlencode(fields)


def insecure_ssl_context_factory():
    return gevent.ssl._create_unverified_context()


class FastHttpSession:
    auth_header = None

    def __init__(
        self,
        base_url: str | None,
        request_event,
        user: User | None,
        insecure=True,
        client_pool: HTTPClientPool | None = None,
        ssl_context_factory: Callable | None = None,
        **kwargs,
    ) -> None:
        self.base_url = base_url
        self.request_event = request_event
        self.cookiejar = CookieJar()
        self.user = user

        # Requests can be grouped under a common name by setting request_name, or by using the rename_request context manager
        # This is an alternative to passing in the "name" parameter to the requests function
        self.request_name: str | None = None

        if not ssl_context_factory:
            if insecure:
                ssl_context_factory = insecure_ssl_context_factory
            else:
                ssl_context_factory = gevent.ssl.create_default_context
        self.client = LocustUserAgent(
            cookiejar=self.cookiejar,
            ssl_context_factory=ssl_context_factory,
            insecure=insecure,
            client_pool=client_pool,
            **kwargs,
        )

        # Check for basic authentication
        if self.base_url:
            parsed_url = urlparse(self.base_url)
            username, password = get_auth_from_url(self.base_url)
            # either one can be blank, e.g. an API key as username and no password
            if username or password:
                # remove username and password from the base_url (keeping e.g. the brackets of an IPv6 host)
                netloc = parsed_url.netloc.rpartition("@")[2]
                self.base_url = str(
                    urlunparse(
                        (
                            parsed_url.scheme,
                            netloc,
                            parsed_url.path,
                            parsed_url.params,
                            parsed_url.query,
                            parsed_url.fragment,
                        )
                    )
                )
                # store authentication header (we construct this by using _basic_auth_str() function from requests.auth)
                self.auth_header = _construct_basic_auth_str(username, password)

    def _build_url(self, path: str) -> str:
        """prepend url with hostname unless it's already an absolute URL"""
        if absolute_http_url_regexp.match(path):
            return path
        else:
            return f"{self.base_url}{path}"

    @contextmanager
    def rename_request(self, name: str) -> Generator[None]:
        """Group requests using the "with" keyword"""

        previous_name = self.request_name
        self.request_name = name
        try:
            yield
        finally:
            self.request_name = previous_name

    def _send_request_safe_mode(self, method: str, url: str, **kwargs) -> FastResponse:
        """
        Send an HTTP request, and catch any exception that might occur due to either
        connection problems, or invalid HTTP status codes
        """
        try:
            return self.client.urlopen(url, method=method, **kwargs)
        except FAILURE_EXCEPTIONS as e:
            if hasattr(e, "response"):
                # regular FastResponse object
                resp = e.response
                resp.error = e
            else:
                req = self.client._make_request(
                    url,
                    method=method,
                    headers=kwargs.get("headers"),
                    payload=kwargs.get("payload"),
                    params=kwargs.get("params"),
                )
                # fake FastResponse object
                resp = ErrorResponse(req, e)
            return resp

    def request(
        self,
        method: str,
        url: str | bytes,
        name: str | None = None,
        data: str | dict | list | tuple | None = None,
        catch_response: bool = False,
        stream: bool = False,
        headers: dict | None = None,
        auth: tuple[str | bytes, str | bytes] | None = None,
        json: Any = None,
        allow_redirects: bool = True,
        context: dict = {},
        params: dict | None = None,
        files: dict | None = None,
        **kwargs,
    ) -> ResponseContextManager:  # technically it can also return FastResponse
        """
        Send an HTTP request

        :param method: method for the new :class:`Request` object.
        :param url: path that will be concatenated with the base host URL that has been specified.
            Can also be a full URL, in which case the full URL will be requested, and the base host
            is ignored.
        :param name: (optional) An argument that can be specified to use as label in Locust's
            statistics instead of the URL path. This can be used to group different URL's
            that are requested into a single entry in Locust's statistics.
        :param catch_response: (optional) Boolean argument that, if set, can be used to make a request
            return a context manager to work as argument to a with statement. This will allow the
            request to be marked as a fail based on the content of the response, even if the response
            code is ok (2xx). The opposite also works, one can use catch_response to catch a request
            and then mark it as successful even if the response code was not (i.e. 500 or 404).
        :param data: (optional) String/bytes to send in the body of the request, or a dict or a list of
            (key, value) pairs to send as a form. Like HttpSession, a list value is sent as one field per
            item, and a field whose value is None is left out.
        :param json: (optional) Json to send in the body of the request.
            Automatically sets Content-Type and Accept headers to "application/json".
            Only used if data is not set.
        :param headers: (optional) Dictionary of HTTP Headers to send with the request.
        :param auth: (optional) Auth (username, password) tuple to enable Basic HTTP Auth.
        :param stream: (optional) If set to true the response body will not be consumed immediately
            and can instead be consumed by accessing the stream attribute on the Response object.
            Another side effect of setting stream to True is that the time for downloading the response
            content will not be accounted for in the request time that is reported by Locust.
        :param allow_redirects: (optional) Set to True by default.
        :param params: (optional) Dictionary of query parameters to include in the request.
        :param files: (optional) Dictionary of ``'name': file-like-objects`` for multipart upload.
        :return: A :py:class:`FastResponse <locust.contrib.fasthttp.FastResponse>` object if catch_response is False, and
            :py:class:`ResponseContextManager <locust.contrib.fasthttp.ResponseContextManager>` if True.
        """
        # accept a bytes URL, as HttpSession and requests do, and record its name as text
        if isinstance(url, bytes):
            url = url.decode("utf-8")

        # if group name has been set and no name parameter has been passed in; set the name parameter to group_name
        if self.request_name and not name:
            name = self.request_name

        if isinstance(params, dict):
            # geventhttpclient merges any extra keyword arguments into the params mapping it is given,
            # so pass a copy rather than modifying the caller's dict in place
            params = dict(params)
        if params is not None:
            kwargs["params"] = params
        if files is not None:
            kwargs["files"] = files

        # prepend url with hostname unless it's already an absolute URL
        built_url = self._build_url(url)

        start_time = time.time()  # seconds since epoch

        if self.user:
            context = {**self.user.context(), **context}

        headers = dict(headers) if headers else {}
        if auth:
            headers["Authorization"] = _construct_basic_auth_str(auth[0], auth[1])
        elif self.auth_header:
            headers["Authorization"] = self.auth_header
        if "Accept-Encoding" not in headers and "accept-encoding" not in headers:
            headers["Accept-Encoding"] = "gzip, deflate, br"

        if not data and json is not None:
            data = unshadowed_json.dumps(json)
            if "Content-Type" not in headers and "content-type" not in headers:
                headers["Content-Type"] = "application/json"
            if "Accept" not in headers and "accept" not in headers:
                headers["Accept"] = "application/json"

        if isinstance(data, (Mapping, list, tuple)) and not files:
            # geventhttpclient would send a list value as its repr ("arg=['a', 'b']") and a None value
            # as "None", and fails on a list of pairs, so encode the form here
            data = _encode_form(data)
            if "Content-Type" not in headers and "content-type" not in headers:
                headers["Content-Type"] = "application/x-www-form-urlencoded; charset=utf-8"

        if not allow_redirects:
            old_redirect_response_codes = self.client.redirect_response_codes
            self.client.redirect_response_codes = frozenset()  # type: ignore

        start_perf_counter = time.perf_counter()
        try:
            # send request, and catch any exceptions
            response = self._send_request_safe_mode(method, built_url, payload=data, headers=headers, **kwargs)
        finally:
            # restore redirects even if sending raised, or every later request on this session would ignore them
            if not allow_redirects:
                self.client.redirect_response_codes = old_redirect_response_codes  # type: ignore
        request_meta = {
            "request_type": method,
            "name": name or url,
            "context": context,
            "response": response,
            "exception": None,
            "start_time": start_time,
            "url": built_url,  # this is a small deviation from HttpSession, which gets the final (possibly redirected) URL
        }

        request_meta["response_length"] = 0  # default value, if length cannot be determined

        # get the length of the content, but if the argument stream is set to True, we take
        # the size from the content-length header, in order to not trigger fetching of the body
        if stream:
            if response.headers and "content-length" in response.headers:
                request_meta["response_length"] = int(response.headers["content-length"])  # type: ignore
        else:
            try:
                request_meta["response_length"] = len(response.content) if response.content else 0
            except FAILURE_EXCEPTIONS as e:
                request_meta["response_time"] = (time.perf_counter() - start_perf_counter) * 1000
                request_meta["exception"] = e  # type: ignore
                if catch_response:
                    return ResponseContextManager(response, self.request_event, request_meta, catch_response)
                else:
                    self.request_event.fire(**request_meta)
                    return response  # type: ignore[return-value]

        # Record the consumed time
        # Note: This is intentionally placed after we record the content_size above, since
        # we'll then trigger fetching of the body (unless stream=True)
        request_meta["response_time"] = (time.perf_counter() - start_perf_counter) * 1000

        try:
            response.raise_for_status()
        except FAILURE_EXCEPTIONS as e:
            request_meta["exception"] = e  # type: ignore[assignment] # mypy, why are you so dumb..

        if catch_response:
            return ResponseContextManager(response, self.request_event, request_meta, catch_response)
        else:
            # if not using with-block, report the request immediately
            self.request_event.fire(**request_meta)
            return response  # type: ignore[return-value]

    def delete(self, url: str, **kwargs: Unpack[RESTKwargs]) -> ResponseContextManager:
        """Sends a DELETE request"""
        return self.request("DELETE", url, **kwargs)

    def get(self, url: str, **kwargs: Unpack[RESTKwargs]) -> ResponseContextManager:
        """Sends a GET request"""
        return self.request("GET", url, **kwargs)

    def iter_lines(self, url: str, method: str = "GET", **kwargs: Unpack[RESTKwargs]) -> Generator[str]:
        """Sends a iter_lines request for streaming responses"""
        kwargs["stream"] = True
        response = self.request(method, url, **kwargs)
        response.raise_for_status()

        decoder = getincrementaldecoder("utf-8")(errors="replace")
        buffer = ""
        for chunk in response.iter_content(chunk_size=1024, decode_content=False):
            buffer += decoder.decode(chunk)
            while "\n" in buffer:
                line, buffer = buffer.split("\n", 1)
                yield line

        # Flush a final incomplete character using the same replacement policy.
        buffer += decoder.decode(b"", final=True)
        # Return to the last line that may be incomplete.
        if buffer:
            yield buffer

    def head(self, url: str, **kwargs: Unpack[RESTKwargs]) -> ResponseContextManager:
        """Sends a HEAD request"""
        return self.request("HEAD", url, **kwargs)

    def options(self, url: str, **kwargs: Unpack[RESTKwargs]) -> ResponseContextManager:
        """Sends a OPTIONS request"""
        return self.request("OPTIONS", url, **kwargs)

    def patch(
        self, url: str, data: str | dict | list | tuple | None = None, **kwargs: Unpack[PatchKwargs]
    ) -> ResponseContextManager:
        """Sends a PATCH request"""
        return self.request("PATCH", url, data=data, **kwargs)

    def post(
        self, url: str, data: str | dict | list | tuple | None = None, json: Any = None, **kwargs: Unpack[PostKwargs]
    ) -> ResponseContextManager:
        """Sends a POST request"""
        return self.request("POST", url, data=data, json=json, **kwargs)

    def put(
        self, url: str, data: str | dict | list | tuple | None = None, **kwargs: Unpack[PutKwargs]
    ) -> ResponseContextManager:
        """Sends a PUT request"""
        return self.request("PUT", url, data=data, **kwargs)


class FastHttpUser(User, RestMixin["RestResponseContextManager"]):
    """
    FastHttpUser provides the same API as HttpUser, but uses geventhttpclient instead of python-requests
    as its underlying client. It uses considerably less CPU on the load generator, and should work
    as a simple drop-in-replacement in most cases.
    """

    # Below are various UserAgent settings. Change these in your subclass to alter FastHttpUser's behaviour.
    # It needs to be done before FastHttpUser is instantiated, changing them later will have no effect

    network_timeout: float = 60.0
    """Parameter passed to FastHttpSession"""

    connection_timeout: float = 60.0
    """Parameter passed to FastHttpSession"""

    max_redirects: int = 30
    """Parameter passed to FastHttpSession."""

    max_retries: int = 0
    """Parameter passed to FastHttpSession."""

    insecure: bool = True
    """Parameter passed to FastHttpSession. Default True, meaning no SSL verification."""

    default_headers: dict | None = None
    """Parameter passed to FastHttpSession. Adds the listed headers to every request."""

    concurrency: int = 10
    """Parameter passed to FastHttpSession. Describes number of concurrent requests allowed by the FastHttpSession. Default 10.
    Note that setting this value has no effect when custom client_pool was given, and you need to spawn a your own gevent pool
    to use it (as Users only have one greenlet). See test_fasthttp.py / test_client_pool_concurrency for an example."""

    proxy_host: str | None = None
    """Parameter passed to FastHttpSession"""

    proxy_port: int | None = None
    """Parameter passed to FastHttpSession"""

    client_pool: HTTPClientPool | None = None
    """HTTP client pool to use. If not given, a new pool is created per single user.

    For example, to have all instances of MyUser share a single HTTP client pool with concurrency of 5, you would do:

    .. code-block:: python

        from geventhttpclient.client import HTTPClientPool

        class MyUser(FastHttpUser):
            client_pool = HTTPClientPool(concurrency=5)
    """

    ssl_context_factory: Callable | None = None
    """A callable that return a SSLContext for overriding the default context created by the FastHttpSession."""

    abstract = True
    """Dont register this as a User class that can be run by itself"""

    def __init__(self, environment) -> None:
        super().__init__(environment)
        if self.host is None:
            raise StopTest(
                "You must specify the base host. Either in the host attribute in the User class, or on the command line using the --host option."
            )

        self.client: FastHttpSession = FastHttpSession(
            base_url=self.host,
            request_event=self.environment.events.request,
            network_timeout=self.network_timeout,
            connection_timeout=self.connection_timeout,
            max_redirects=self.max_redirects,
            max_retries=self.max_retries,
            insecure=self.insecure,
            concurrency=self.concurrency,
            user=self,
            client_pool=self.client_pool,
            ssl_context_factory=self.ssl_context_factory,
            headers=self.default_headers,
            proxy_host=self.proxy_host,
            proxy_port=self.proxy_port,
        )
        """
        Instance of FastHttpSession that is created upon instantiation of User.
        The client support cookies, and therefore keeps the session between HTTP requests.
        """


class FastRequest(CompatRequest):
    payload: str | None = None

    @property
    def body(self) -> str | None:
        return self.payload


class _StreamDecompressor:
    """Decompresses a streamed body chunk by chunk, for the encodings that
    geventhttpclient's ``CompatResponse.content`` decompresses all at once."""

    def __init__(self, content_encoding: str):
        self._encoding = content_encoding
        self._zlib = zlib.decompressobj(16 + zlib.MAX_WBITS) if content_encoding == "gzip" else None
        self._brotli = None
        if content_encoding == "br":
            import brotli  # a geventhttpclient dependency, used the same way for .content

            self._brotli = brotli.Decompressor()
        self._deflate_start = b""

    def decompress(self, chunk: bytes) -> bytes:
        if self._brotli is not None:
            return self._brotli.process(chunk)
        if self._encoding == "deflate" and self._zlib is None:
            # "deflate" bodies are zlib-wrapped, or raw deflate from some servers.
            # Tell them apart by the zlib (RFC 1950) header in the first two bytes.
            self._deflate_start += chunk
            if len(self._deflate_start) < 2:
                return b""
            cmf, flg = self._deflate_start[0], self._deflate_start[1]
            wrapped = (cmf & 0x0F) == 8 and ((cmf << 8) | flg) % 31 == 0
            self._zlib = zlib.decompressobj(zlib.MAX_WBITS if wrapped else -zlib.MAX_WBITS)
            chunk, self._deflate_start = self._deflate_start, b""
        if self._zlib is not None:
            return self._zlib.decompress(chunk)
        return chunk

    def flush(self) -> bytes:
        if self._encoding == "deflate" and self._zlib is None:
            if not self._deflate_start:
                return b""
            self._zlib = zlib.decompressobj(-zlib.MAX_WBITS)
            return self._zlib.decompress(self._deflate_start) + self._zlib.flush()
        return self._zlib.flush() if self._zlib is not None else b""


def _declared_charset(headers: Headers | None) -> str:
    """The charset a response declares in its Content-Type header, UTF-8 when it declares none."""
    content_type = ""
    if headers is not None:
        try:
            content_type = headers.getlist("content-type")[0]
        except IndexError:
            pass
    match = re.search(r"charset=([^\s;]+)", content_type, re.IGNORECASE)
    return match.group(1).strip("'\"") if match else "utf-8"


class FastResponse(CompatResponse):
    headers: Headers | None = None  # type: ignore
    """Dict like object containing the response headers"""

    _response: HTTPSocketPoolResponse | None = None  # type: ignore

    encoding: str | float | None = None
    """In some cases setting the encoding explicitly is needed. If so, do it before calling .text"""

    request: FastRequest | None = None

    def __init__(
        self,
        ghc_response: HTTPSocketPoolResponse,
        request: FastRequest | None = None,
        sent_request: str | None = None,
    ):
        super().__init__(ghc_response, request, sent_request)

        self.request = request

    @property
    def text(self) -> str | None:  # type: ignore
        """
        Returns the text content of the response as a decoded string
        """
        if self.content is None:
            return None
        if self.encoding is None:
            if self.headers is None:
                # No information, try to detect
                self.encoding = detect(self.content)["encoding"]
            else:
                self.encoding = get_encoding_from_headers(self.headers)  # type: ignore
                # No information, try to detect
                if not self.encoding:
                    self.encoding = detect(self.content)["encoding"]
        if self.encoding is None:
            return None
        return str(self.content, str(self.encoding), errors="replace")

    @property
    def url(self) -> str | None:  # type: ignore
        """
        Get "response" URL, which is the same as the request URL. This is a small deviation from HttpSession, which gets the final (possibly redirected) URL.
        """
        if self.request is not None:
            return self.request.url

        return None

    def json(self, **kwargs) -> dict:
        """
        Parses the response as json and returns a dict
        """
        return json.loads(self.text, **kwargs)  # type: ignore

    def raise_for_status(self):
        """Raise any connection errors that occurred during the request"""
        if error := getattr(self, "error", None):
            raise error

    def iter_content(self, chunk_size=1024, decode_content=True):
        """
        Simulates the `requests.Response.iter_content` method

        Used for streaming response content

        :param `chunk_size`: The size of the chunk read each time

        :param `decode_content`: Whether to decode the content (from bytes to string)

        :return: A generator that produces one chunk at a time

        Like ``requests``, a gzip, deflate or br encoded body is decompressed first.
        The session asks for these encodings by default.

        With ``decode_content``, the chunks are decoded with the charset the response declares,
        or UTF-8 when it declares none, replacing the bytes that are not valid in that charset,
        the way ``requests`` decodes streamed content. A charset python does not know is not
        decoded, so the chunks are handed over as bytes.
        """
        if not self._response:
            raise LocustError("Cannot iterate content on a response without _response attribute")

        try:
            content_encoding = self.headers.getlist("content-encoding")[0].strip().lower()
        except (AttributeError, IndexError):
            content_encoding = "identity"
        decompressor = _StreamDecompressor(content_encoding)

        # Decode across reads, so a multi-byte character that is split between two of them is
        # decoded as one character instead of two undecodable bytes, and replace the bytes that
        # are not valid in the charset instead of failing on the chunk they happen to be in.
        decoder = None
        if decode_content:
            try:
                decoder = getincrementaldecoder(_declared_charset(self.headers))(errors="replace")
            except LookupError:
                # python does not know this charset: hand the bytes over as they are
                decoder = None

        def decoded(chunk: bytes) -> str | bytes:
            if decoder is None:
                return chunk
            return decoder.decode(chunk)

        while True:
            try:
                chunk = self._response.read(chunk_size)
                if not chunk:
                    break

                chunk = decompressor.decompress(chunk)
                if chunk and (decoded_chunk := decoded(chunk)):
                    yield decoded_chunk
            except (HTTPConnectionClosed, ConnectionError):
                break

        if tail := decompressor.flush():
            if decoded_tail := decoded(tail):
                yield decoded_tail

        if decoder is not None:
            # A character that the body ends in the middle of is replaced here too
            if final_chunk := decoder.decode(b"", final=True):
                yield final_chunk

    @property
    def status_code(self) -> int:
        """
        We override status_code in order to return None if no valid response was
        returned. E.g. in the case of connection errors
        """
        return self._response.get_code() if self._response is not None else 0

    @property
    def ok(self):
        """Returns True if :attr:`status_code` is between 100 and 399, False if not."""
        return 100 <= self.status_code < 400

    def _content(self):  # type: ignore
        if self.headers is None:
            return None
        return super()._content()

    def success(self):
        raise LocustError(
            "If you want to change the state of the request, you must pass catch_response=True. See http://docs.locust.io/en/stable/writing-a-locustfile.html#validating-responses"
        )

    def failure(self, *_args, **_kwargs):
        raise LocustError(
            "If you want to change the state of the request, you must pass catch_response=True. See http://docs.locust.io/en/stable/writing-a-locustfile.html#validating-responses"
        )


class ErrorResponse(FastResponse):  # we're really just pretending to be a FastResponse
    """
    This is used as a dummy response object when geventhttpclient raises an error
    that doesn't have a real Response object attached. E.g. a socket error or similar
    """

    headers: Headers | None = None
    content = None  # type: ignore
    status_code = 0  # type: ignore
    error: Exception | None = None
    text: str | None = None  # type: ignore
    request: CompatRequest  # type: ignore

    def __init__(self, request: CompatRequest, error: Exception):
        self.request = request  # type: ignore
        self.error = error

    def raise_for_status(self):
        if self.error:
            raise self.error


class LocustBadStatusCode(ConnectionError):
    def __repr__(self):
        repr_str = super().__repr__()
        if self.kw_text:
            return repr_str.replace(repr(self.url) + ", ", "")
        return repr_str


class LocustUserAgent(UserAgent):
    response_type = FastResponse
    request_type = FastRequest
    valid_response_codes = frozenset([200, 201, 202, 203, 204, 205, 206, 207, 208, 226, 301, 302, 303, 304, 307, 308])
    redirect_response_codes = frozenset([301, 302, 303, 307, 308])
    # Leave out a header that is set to None, like HttpSession (requests) does, also when it overrides
    # one of the default headers. geventhttpclient would raise a TypeError instead.
    drop_none_headers = True

    def __init__(self, client_pool: HTTPClientPool | None = None, **kwargs):
        super().__init__(**kwargs)

        if client_pool is not None:
            self.clientpool = client_pool

    def _urlopen(self, request):
        """Override _urlopen() in order to make it use the response_type attribute"""
        client = self.clientpool.get_client(request.url_split)
        # quoted_uri (percent-encoded, as geventhttpclient's own UserAgent sends it) was added in geventhttpclient 2.3.4
        request_uri = getattr(request.url_split, "quoted_uri", request.url_split.request_uri)
        resp = client.request(request.method, request_uri, body=request.payload, headers=request.headers)
        return self.response_type(resp, request=request, sent_request=resp._sent_request)

    def _verify_status(self, status_code, url=None):
        """Hook for subclassing"""
        if status_code not in self.valid_response_codes:
            raise LocustBadStatusCode(url, code=status_code)


class ResponseContextManager(FastResponse):
    """
    A Response class that also acts as a context manager that provides the ability to manually
    control if an HTTP request should be marked as successful or a failure in Locust's statistics

    This class is a subclass of :py:class:`FastResponse <locust.contrib.fasthttp.FastResponse>`
    with two additional methods: :py:meth:`success <locust.contrib.fasthttp.ResponseContextManager.success>`
    and :py:meth:`failure <locust.contrib.fasthttp.ResponseContextManager.failure>`.
    """

    _manual_result = None
    _entered = False

    def __init__(self, response, request_event, request_meta, catch_response: bool):
        # copy data from response to this object (use update to avoid sharing
        # the dict reference, which creates a GC-reference cycle that Python 3.13+
        # can collect mid-request — see #3388)
        self.__dict__.update(response.__dict__)
        try:
            self._cached_content = response._cached_content
        except AttributeError:
            pass
        self._request_event = request_event
        self.request_meta = request_meta
        self._catch_response = catch_response

    def __enter__(self):
        if not self._catch_response:
            raise LocustError("In order to use a with-block for requests, you must also pass catch_response=True")
        self._entered = True
        return self

    def __exit__(self, exc, value, traceback):
        # if the user has already manually marked this response as failure or success
        # we ignore the default behaviour of letting the response code determine the outcome
        if self._manual_result is not None:
            if self._manual_result is True:
                self.request_meta["exception"] = None
                self._report_request()
            elif isinstance(self._manual_result, Exception):
                self.request_meta["exception"] = self._manual_result
                self._report_request()

            return exc is None

        if exc:
            if isinstance(value, ResponseError):
                self.request_meta["exception"] = value
                self._report_request()
            elif isinstance(
                value, (StopUser, StopTest, RescheduleTask, RescheduleTaskImmediately, InterruptTaskSet)
            ) or not isinstance(value, Exception):
                # Task-control exceptions (and KeyboardInterrupt/GreenletExit)
                # discard the sample, as before; just propagate.
                return False
            else:
                # The request completed, so report it as failed, but let the
                # exception (e.g. a failed validation assert) propagate.
                self.request_meta["exception"] = value
                self._report_request()
                return False
        else:
            try:
                self.raise_for_status()
            except FAILURE_EXCEPTIONS as e:
                self.request_meta["exception"] = e
            self._report_request()

        return True

    def _report_request(self):
        self._request_event.fire(**self.request_meta)

    def success(self):
        """
        Report the response as successful

        Example::

            with self.client.get("/does/not/exist", catch_response=True) as response:
                if response.status_code == 404:
                    response.success()
        """
        if not self._entered:
            raise LocustError(
                "Tried to set status on a request that has not yet been made. Make sure you use a with-block, like this:\n\nwith self.client.request(..., catch_response=True) as response:\n    response.success()"
            )
        self._manual_result = True

    def failure(self, exc):
        """
        Report the response as a failure.

        if exc is anything other than a python exception (like a string) it will
        be wrapped inside a CatchResponseError.

        Example::

            with self.client.get("/", catch_response=True) as response:
                if response.content == "":
                    response.failure("No data")
        """
        if not self._entered:
            raise LocustError(
                "Tried to set status on a request that has not yet been made. Make sure you use a with-block, like this:\n\nwith self.client.request(..., catch_response=True) as response:\n    response.failure(...)"
            )
        if not isinstance(exc, Exception):
            exc = CatchResponseError(exc)
        self._manual_result = exc

    def raise_for_status(self):
        """Raise any connection errors that occurred during the request"""
        if not self._manual_result:
            super().raise_for_status()
        elif isinstance(self._manual_result, Exception):
            raise self._manual_result


class RestResponseContextManager(ResponseContextManager):
    js: dict  # This is technically an Optional, but I dont want to force everyone to check it
    error: Exception  # This one too
    headers: Headers  # .. and this one
