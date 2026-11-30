"""HTTP body fixtures for the integration tests."""

import asyncio
import json
from unittest.mock import AsyncMock, Mock


def set_body(response, body):
    response.content_length = len(body)
    response.content.readexactly = AsyncMock(side_effect=asyncio.IncompleteReadError(body, len(body) + 1))
    return response


def json_response(payload, status=200):
    return set_body(Mock(status=status), json.dumps(payload).encode())
