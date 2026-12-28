"""Render the SVG masters with the project's locked Chromium.

Run: uv run --frozen --group e2e scripts/brand-assets.py

The approved Interlock logo is outlined in the SVG masters; rendering never
depends on installed fonts or the original image-generation output.
"""

import struct
from base64 import b64encode
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

BRAND = Path(__file__).resolve().parents[1] / "website/public/static/brand"
LOGO_RATIO = 401 / 2010


def render(
    page: Page,
    name: str,
    width: int,
    height: int,
    *,
    canvas: tuple[int, int] | None = None,
) -> bytes:
    """Return a transparent PNG, or center the artwork on a white canvas."""
    source = b64encode((BRAND / name).read_bytes()).decode()
    page.set_viewport_size(
        {
            "width": canvas[0] if canvas else width,
            "height": canvas[1] if canvas else height,
        }
    )
    page.set_content(
        f"""<body style="margin:0;height:100vh;display:grid;place-items:center;
            background:{"white" if canvas else "transparent"}">
        <img src="data:image/svg+xml;base64,{source}" width="{width}" height="{height}">
        """
    )
    page.locator("img").evaluate("image => image.decode()")
    return page.screenshot(omit_background=canvas is None)


def ico(images: dict[int, bytes]) -> bytes:
    """Pack square PNGs into a Windows icon."""
    header = struct.pack("<HHH", 0, 1, len(images))
    offset = len(header) + 16 * len(images)
    for size, png in images.items():
        header += struct.pack("<4B2H2I", size, size, 0, 0, 1, 32, len(png), offset)
        offset += len(png)
    return header + b"".join(images.values())


def write_assets(page: Page) -> None:
    def save(name: str, png: bytes) -> None:
        (BRAND / name).write_bytes(png)

    save("favicon.svg", (BRAND / "tgdrive-icon.svg").read_bytes())
    save("tgdrive-icon.png", render(page, "tgdrive-icon.svg", 512, 512))
    for name in ("tgdrive-logo", "tgdrive-logo-dark"):
        save(f"{name}.png", render(page, f"{name}.svg", 2010, 401))

    favicons = {size: render(page, "favicon.svg", size, size) for size in (16, 32, 48)}
    for size, png in favicons.items():
        save(f"favicon-{size}.png", png)
    save("favicon.ico", ico(favicons))

    for name, size in (
        ("app-icon-192.png", 192),
        ("app-icon-512.png", 512),
        ("apple-touch-icon.png", 180),
    ):
        save(name, render(page, "tgdrive-icon.svg", size, size, canvas=(size, size)))
    # Search results crop this image to its middle square, so the logo fits there.
    logo = render(
        page, "tgdrive-logo.svg", 560, round(560 * LOGO_RATIO), canvas=(1200, 630)
    )
    save("social-preview.png", logo)


def main() -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        write_assets(browser.new_page())
        browser.close()
    print(f"Rendered TGDrive brand assets in {BRAND}")


if __name__ == "__main__":
    main()
