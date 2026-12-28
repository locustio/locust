# Note: this User is experimental and may change without notice.
# The filename is oai.py so it doesn't clash with the openai package.
from locust.user import User

import os
import time
from collections.abc import Generator
from contextlib import contextmanager

from openai import OpenAI  # dont forget to install openai

try:
    import httpx
except ModuleNotFoundError:
    # OpenAI SDK 3 installs httpx2 instead of httpx.
    import httpx2 as httpx

if not "OPENAI_API_KEY" in os.environ:
    raise Exception("You need to set OPENAI_API_KEY env var to use OpenAIUser")


def _output_tokens(response) -> int:
    """Get the number of output tokens, or 0 if the body has none (e.g. an HTML error page or a streamed response)"""
    try:
        usage = response.json()["usage"]
        tokens = usage.get("output_tokens", usage.get("completion_tokens"))
    except (AttributeError, KeyError, TypeError, ValueError):
        return 0
    return tokens if type(tokens) is int and tokens > 0 else 0


class _TrackingHttpxClient(httpx.Client):
    """HTTP client that reports both completed responses and transport errors to Locust."""

    def __init__(self, open_ai_client: "OpenAIClient", request_event, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._open_ai_client = open_ai_client
        self._request_event = request_event

    def _fire_request_event(
        self,
        *,
        request,
        response,
        exception,
        start_time: float,
        start_perf_counter: float,
        response_length: int,
    ) -> None:
        target_url = response.url if response is not None else request.url
        self._request_event.fire(
            request_type=request.method,
            name=self._open_ai_client.request_name or target_url.path,
            context={},
            response=response,
            exception=exception,
            start_time=start_time,
            response_time=(time.perf_counter() - start_perf_counter) * 1000,
            # Store the number of output tokens as response_length instead of the actual payload size because it is more useful
            response_length=response_length,
            url=target_url,
        )

    def send(self, request, *args, **kwargs):
        start_time = time.time()
        start_perf_counter = time.perf_counter()
        response = None
        kwargs["stream"] = True
        try:
            response = super().send(request, *args, **kwargs)
            response.read()
        except httpx.HTTPError as e:
            if response is not None:
                response.close()
            self._fire_request_event(
                request=request,
                response=response,
                exception=e,
                start_time=start_time,
                start_perf_counter=start_perf_counter,
                response_length=0,
            )
            raise
        except BaseException:
            if response is not None:
                response.close()
            raise

        exception = None
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as e:
            exception = e
        self._fire_request_event(
            request=request,
            response=response,
            exception=exception,
            start_time=start_time,
            start_perf_counter=start_perf_counter,
            response_length=_output_tokens(response),
        )
        return response


class OpenAIClient(OpenAI):
    def __init__(self, request_event, user, *args, **kwargs):
        self.request_name = None  # used to override url-based request names
        self.user = user  # currently unused, but could be useful later

        super().__init__(
            *args,
            **kwargs,
            http_client=_TrackingHttpxClient(self, request_event),
        )

    @contextmanager
    def rename_request(self, name: str) -> Generator[None]:
        """Group requests using the "with" keyword"""

        previous_name = self.request_name
        self.request_name = name
        try:
            yield
        finally:
            self.request_name = previous_name


class OpenAIUser(User):
    abstract = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.client = OpenAIClient(self.environment.events.request, user=self)
