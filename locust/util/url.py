from urllib.parse import urlparse


def is_url(url: str) -> bool:
    """
    Check if path is an url
    """
    try:
        result = urlparse(url)
        port = result.port
        return result.scheme in ("https", "http") and bool(result.netloc) and (port is None or port > 0)
    except ValueError:
        return False
