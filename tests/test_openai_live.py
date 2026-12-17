from unittest.mock import patch

import pytest

from hel.adapters.openai_live import send_once


@pytest.mark.parametrize("status", [200, 307, 429, 500, None])
def test_one_attempt(status, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "fake")
    with patch("hel.adapters.openai_live.HTTPSConnection") as ctor:
        conn = ctor.return_value
        response = conn.getresponse.return_value
        response.status = status
        response.read.return_value = b'{"id":"test"}'
        if status is None:
            conn.getresponse.side_effect = TimeoutError
        body = {"store": False, "service_tier": "default"}
        if status == 200:
            assert send_once(body) == {"id": "test"}
        else:
            with pytest.raises((RuntimeError, TimeoutError)):
                send_once(body)
        conn.request.assert_called_once()
        conn.close.assert_called_once()
