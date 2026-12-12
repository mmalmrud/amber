"""http_request reads a body that arrives in several chunks (real DLNA servers), and refuses oversized ones."""
import asyncio

import pytest
import pytest_asyncio
from aiohttp import web
from aiohttp.test_utils import TestServer

from amber.backend import nas

pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def server():
    async def chunked(request):
        resp = web.StreamResponse()
        await resp.prepare(request)
        for i in range(20):
            await resp.write(b"<part%02d>" % i + b"x" * 1000)
            await asyncio.sleep(0.005)
        await resp.write_eof()
        return resp
    app = web.Application()
    app.router.add_get("/desc.xml", chunked)
    srv = TestServer(app)
    await srv.start_server()
    yield srv
    await srv.close()


async def test_http_request_reads_every_chunk(server):
    status, body = await nas.http_request("GET", str(server.make_url("/desc.xml")))
    assert status == 200 and len(body) == 20 * 1008 and body.endswith(b"x" * 1000) and b"<part19>" in body


async def test_http_request_refuses_an_oversized_body(server):
    with pytest.raises(nas.NasError):
        await nas.http_request("GET", str(server.make_url("/desc.xml")), limit=5000)
