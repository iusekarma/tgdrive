"""Sends a stored file, or part of one, over HTTP with Range support: for
downloads in the web UI and Subsonic's `stream` and `download`."""
from __future__ import annotations

from urllib.parse import quote

from fastapi import Request, Response
from fastapi.responses import StreamingResponse

from .httprange import RangeNotSatisfiable, parse_range
from .storage import Drive, Storage


async def file_response(request: Request, store: Storage, drive: Drive, node_id: str, *, size: int,
                        media_type: str, disposition: str, base: int = 0) -> Response:
    """Bytes [base, base + size) of the file, as a file of `size` bytes."""
    try:
        rng = parse_range(request.headers.get("range"), size)
    except RangeNotSatisfiable:
        return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
    start, end = rng or (0, size)
    headers = {
        "Accept-Ranges": "bytes",
        "Content-Length": str(end - start),
        "Content-Disposition": disposition,
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
    }
    if rng:
        headers["Content-Range"] = f"bytes {start}-{end - 1}/{size}"

    # Pull the first piece before committing to a status line, so a missing
    # or corrupted chunk becomes a real error response, not a cut-off 200.
    # A range with an end is what the client wants, all of it. One without
    # ("bytes=0-", as browsers ask for media) may be dropped any moment.
    through = rng is not None and not request.headers["range"].rstrip().endswith("-")
    stream = store.download(drive, node_id, base + start, base + end, through=through)
    try:
        first = await anext(stream)
    except StopAsyncIteration:
        first = b""

    traffic = getattr(request.app.state, "traffic", None)

    async def body():
        try:
            if traffic is not None:
                traffic.serve(node_id, len(first))
            yield first
            async for piece in stream:
                if traffic is not None:
                    traffic.serve(node_id, len(piece))
                yield piece
        finally:
            await stream.aclose()   # a client that went away stops the fetch from Telegram too

    return StreamingResponse(body(), status_code=206 if rng else 200, media_type=media_type, headers=headers)


def disposition(kind: str, filename: str) -> str:
    return f"{kind}; filename*=UTF-8''{quote(filename)}"
