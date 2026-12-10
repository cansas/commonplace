"""Share routes — public PNG/SVG cards and HTML pages with OG tags."""
import secrets
from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, Response, RedirectResponse
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from app.database import get_db
from app.models import Highlight, BookCover
from app.services.highlight_card import generate_card, svg_to_png, fetch_cover_data
from app.services import settings_service
from app.template import render

router = APIRouter(tags=["share"])


def external_base_url(request: Request) -> str:
    """Public base URL for absolute links (og:image, canonical page URL).

    The container speaks plain HTTP behind a TLS terminator (Cloudflare
    Tunnel / nginx / Caddy), so ``request.base_url`` reports ``http://``.
    Those URLs are unusable: the share page's CSP is
    ``img-src 'self' data: https:``, so an http image is blocked and the
    page renders as bare text on the dark background, and social scrapers
    reject an http og:image. Prefer the operator-configured ``base_url``
    setting, then the reverse-proxy headers, then the request itself.
    """
    configured = (settings_service.get("base_url", "") or "").strip().rstrip("/")
    proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip()
    if configured:
        # A configured http:// base behind an https terminator would still
        # produce URLs the share page's CSP refuses to load.
        if proto == "https" and configured.startswith("http://"):
            configured = "https://" + configured[len("http://"):]
        return configured

    host = (request.headers.get("x-forwarded-host") or "").split(",")[0].strip()
    if not host:
        host = (request.headers.get("host") or "").strip()
    if host:
        return f"{proto or request.url.scheme}://{host}".rstrip("/")

    return str(request.base_url).rstrip("/")




def _generate_share_token() -> str:
    """Generate a URL-safe share token."""
    return secrets.token_urlsafe(16)  # 22 chars, URL-safe


async def _get_highlight_by_token(token: str, db: AsyncSession) -> Highlight | None:
    """Look up a highlight by its share token."""
    # Strip .png or .svg suffix for lookup
    key = token
    for suffix in (".png", ".svg"):
        if key.endswith(suffix):
            key = key[: -len(suffix)]
            break
    result = await db.execute(
        select(Highlight).where(Highlight.share_token == key)
    )
    return result.scalar_one_or_none()


@router.get("/share/{share_token}.png")
async def share_png(share_token: str, db: AsyncSession = Depends(get_db)):
    """Return the highlight as a PNG image for social sharing."""
    hl = await _get_highlight_by_token(share_token, db)
    if not hl:
        return JSONResponse(status_code=404, content={"error": "Not found"})

    cover_uri = await _get_cover_data(hl, db)
    svg = generate_card(
        highlight_text=hl.text or "",
        book_title=hl.book_title or "",
        book_author=hl.book_author or "",
        note=hl.note or "",
        highlight_id=hl.id,
        cover_data_uri=cover_uri,
    )
    png = svg_to_png(svg.encode("utf-8"))
    if png is None:
        # Never leave the share page with a broken image: fall back to the
        # SVG, which embeds the same cover as a data URI and renders natively.
        return Response(content=svg, media_type="image/svg+xml",
                        headers={"Cache-Control": "public, max-age=86400"})
    return Response(content=png, media_type="image/png",
                    headers={"Cache-Control": "public, max-age=86400"})


@router.get("/share/{share_token}.svg")
async def share_svg(share_token: str, db: AsyncSession = Depends(get_db)):
    """Return the highlight as raw SVG."""
    hl = await _get_highlight_by_token(share_token, db)
    if not hl:
        return JSONResponse(status_code=404, content={"error": "Not found"})

    cover_uri = await _get_cover_data(hl, db)
    svg = generate_card(
        highlight_text=hl.text or "",
        book_title=hl.book_title or "",
        book_author=hl.book_author or "",
        note=hl.note or "",
        highlight_id=hl.id,
        cover_data_uri=cover_uri,
    )
    return Response(content=svg, media_type="image/svg+xml",
                    headers={"Cache-Control": "public, max-age=86400"})


@router.get("/share/{share_token}", response_class=HTMLResponse)
async def share_page(share_token: str, request: Request, db: AsyncSession = Depends(get_db)):
    """HTML page with OpenGraph/Twitter card meta tags."""
    hl = await _get_highlight_by_token(share_token, db)
    if not hl:
        return render(request, "share.html", {"error": "Not found"}, status_code=404)

    base_url = external_base_url(request)
    # Relative path for the in-page image: scheme/host independent, so it can
    # never be blocked by the CSP or by mixed-content rules.
    card_src = f"/share/{hl.share_token}.png"
    png_url = f"{base_url}{card_src}"
    page_url = f"{base_url}/share/{hl.share_token}"

    response = render(
        request,
        "share.html",
        {
            "highlight": hl,
            "page_url": page_url,
            "png_url": png_url,
            "card_src": card_src,
            "title": f"\u201c{hl.text[:80]}{'...' if len(hl.text) > 80 else ''}\u201d",
            "description": f"From {hl.book_title or 'Unknown Book'}{' by ' + hl.book_author if hl.book_author else ''}",
        },
    )
    response.headers["Cache-Control"] = "public, max-age=86400"
    return response


# ── Helper used by other routes to generate tokens ────────────────────────

def get_share_token() -> str:
    return _generate_share_token()


async def _get_cover_data(hl: Highlight, db: AsyncSession) -> str | None:
    """Fetch cover image data URI for a highlight's book, if available."""
    if not hl.book_title:
        return None
    result = await db.execute(
        select(BookCover).where(
            BookCover.book_title == hl.book_title,
            BookCover.book_author == (hl.book_author or ""),
        )
    )
    cover = result.scalar_one_or_none()
    if cover and cover.cover_url:
        return await fetch_cover_data(cover.cover_url)
    return None
