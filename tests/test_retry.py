"""Tests for retrying transient Bodhi API failures."""

from unittest.mock import MagicMock, patch

import pytest
import requests
from urllib3.util.retry import RequestHistory, Retry

from fedora_distro_aliases import (
    _SESSION,
    REQUEST_TIMEOUT,
    RETRY_ATTEMPTS,
    RETRY_BACKOFF,
    RETRYABLE_STATUS_CODES,
    _bodhi_get,
)


@pytest.mark.parametrize(
    "url",
    [
        "https://bodhi.fedoraproject.org/releases/",
        "http://bodhi.fedoraproject.org/releases/",
    ],
)
def test_session_retries_transient_errors(url):
    """
    The session adapter is configured to retry transient Bodhi failures.
    """
    retries = _SESSION.get_adapter(url).max_retries

    assert isinstance(retries, Retry)
    assert retries.total == RETRY_ATTEMPTS - 1
    assert retries.connect == RETRY_ATTEMPTS - 1
    assert retries.read == RETRY_ATTEMPTS - 1
    assert retries.status == RETRY_ATTEMPTS - 1
    assert retries.backoff_factor == RETRY_BACKOFF
    assert set(retries.status_forcelist) == RETRYABLE_STATUS_CODES
    assert retries.raise_on_status is False


@pytest.mark.parametrize(
    "failures, expected",
    [
        (1, 0),
        (2, 8),
        (3, 16),
        (4, 32),
    ],
)
def test_backoff_schedule(failures, expected):
    """
    With backoff_factor=4, urllib3 exponentially increases the delays.
    """
    history = tuple(
        RequestHistory("GET", "/", None, 502, None)
        for _ in range(failures)
    )
    retries = Retry(total=RETRY_ATTEMPTS - 1, backoff_factor=RETRY_BACKOFF,
                    history=history)

    assert retries.get_backoff_time() == expected


@pytest.mark.parametrize("status_code", sorted(RETRYABLE_STATUS_CODES))
def test_get_requests_are_retried(status_code):
    """
    GET requests are retryable by default in all supported urllib3 versions
    (we intentionally don't pass ``allowed_methods``, which urllib3 1.24 on
    RHEL/EPEL 8 doesn't know).
    """
    retries = _SESSION.get_adapter("https://bodhi.fedoraproject.org").max_retries

    assert retries.is_retry("GET", status_code)


@patch("fedora_distro_aliases._SESSION.get")
def test_bodhi_get_uses_retrying_session(session_get):
    """
    Requests go through the configured session and use a timeout.
    """
    response = MagicMock()
    session_get.return_value = response

    result = _bodhi_get("https://example.com", params={"page": 1})

    session_get.assert_called_once_with(
        "https://example.com",
        params={"page": 1},
        timeout=REQUEST_TIMEOUT,
    )
    response.raise_for_status.assert_called_once_with()
    assert result is response


@patch("fedora_distro_aliases._SESSION.get")
def test_bodhi_get_raises_http_error(session_get):
    """
    Non-retryable failures are still raised as the usual requests errors.
    """
    response = MagicMock()
    response.raise_for_status.side_effect = requests.exceptions.HTTPError
    session_get.return_value = response

    with pytest.raises(requests.exceptions.HTTPError):
        _bodhi_get("https://example.com", params={})
