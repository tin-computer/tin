"""HTTP for the screenshots in a Slack note about a drafted post (blog_announce.py). The
address is the credential: no session, one PNG, nothing else served here."""

from fastapi import APIRouter, Request
from fastapi.responses import Response

from tin_lite import blog_announce

router = APIRouter()


@router.get("/api/procedure-screenshots/{token}.png")
async def procedure_screenshot(token: str, request: Request):
    png = await blog_announce.read(request.app.state.runtime.database.pool, token)
    if png is None:
        return Response(status_code=404)
    return Response(
        content=bytes(png),
        media_type="image/png",
        headers={"Cache-Control": "public, max-age=86400", "X-Robots-Tag": "noindex"},
    )
