"""Regression tests for share cards.

v1.5.x bug: /share/{token} built absolute URLs from ``request.base_url``,
which is ``http://`` inside the container. Behind a TLS terminator
(Cloudflare Tunnel / nginx) the page was served over https while the card
image URL stayed http, and the app's own CSP (``img-src 'self' data: https:``)
blocked it. The page then rendered as bare text on its dark background -
no card, no cover - even though the PNG endpoint was healthy. The image is
now referenced with a relative path, and absolute URLs for og:image come
from the configured base_url or the proxy headers.
"""

import pytest

from app.models import Highlight
from app.services import settings_service
from app.services.highlight_card import generate_card, svg_to_png

# 1x1 transparent PNG
_PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGA"
    "hKmMIQAAAABJRU5ErkJggg=="
)


@pytest.fixture(autouse=True)
def _no_configured_base_url(monkeypatch):
    """Ignore data/.settings.json — its base_url must not leak into tests."""
    real_get = settings_service.get
    monkeypatch.setattr(
        settings_service,
        "get",
        lambda key, default=None: "" if key == "base_url" else real_get(key, default),
    )


async def _seed(db_session) -> Highlight:
    hl = Highlight(
        text="Cards keep their covers.",
        book_title="Share Card Test",
        book_author="Test Author",
        source_type="manual",
        share_token="sharetesttoken123",
    )
    db_session.add(hl)
    await db_session.commit()
    return hl


@pytest.mark.asyncio
async def test_share_page_uses_relative_image_behind_proxy(client, db_session):
    await _seed(db_session)

    resp = await client.get(
        "/share/sharetesttoken123",
        headers={
            "host": "192.168.1.130:8765",
            "x-forwarded-proto": "https",
            "x-forwarded-host": "reads.example.com",
        },
    )
    assert resp.status_code == 200
    body = resp.text

    # The in-page image must be same-origin relative, never an absolute URL
    # whose scheme the CSP can reject.
    assert 'src="/share/sharetesttoken123.png"' in body
    assert 'src="http://192.168.1.130:8765/share/sharetesttoken123.png"' not in body

    # Absolute URLs (og:image, canonical) follow the proxy headers.
    assert 'content="https://reads.example.com/share/sharetesttoken123.png"' in body
    assert 'content="http://' not in body


@pytest.mark.asyncio
async def test_share_png_renders_image(client, db_session):
    await _seed(db_session)
    resp = await client.get("/share/sharetesttoken123.png")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == "image/png"
    assert resp.content[:8] == b"\x89PNG\r\n\x1a\n"


def test_svg_to_png_returns_none_instead_of_raising():
    """A cover cairosvg cannot decode must not 500 the share card."""
    assert svg_to_png(b"<svg><not-an-svg") is None


def test_card_includes_cover_when_data_uri_supplied():
    uri = f"data:image/png;base64,{_PNG_B64}"
    svg = generate_card(
        highlight_text="A quote with a cover.",
        book_title="Book",
        book_author="Author",
        cover_data_uri=uri,
    )
    assert "No Cover" not in svg
    assert uri in svg
    # cover image + branding logo
    assert svg.count("<image") == 2
