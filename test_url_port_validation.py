import importlib.util
import os

import pytest

MODULE_PATH = os.path.join(os.path.dirname(__file__), "locust", "util", "url.py")
spec = importlib.util.spec_from_file_location("locust_util_url", MODULE_PATH)
url_util = importlib.util.module_from_spec(spec)
spec.loader.exec_module(url_util)


@pytest.mark.parametrize(
    "value",
    [
        "http://example.com:notaport",
        "https://example.com:99999",
        "http://example.com:-1",
    ],
)
def test_is_url_rejects_invalid_port(value):
    assert url_util.is_url(value) is False


def test_is_url_accepts_valid_port_and_host():
    assert url_util.is_url("https://example.com:8080/path") is True
    assert url_util.is_url("http://") is False
