"""The shared drawing kit (services/charts.py): fonts, palette roles, a sheet that becomes a PNG of the right size."""

import colorsys
import struct

from matplotlib import font_manager

from planner.services import charts


def png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    return struct.unpack(">II", data[16:24])


def test_sheet_renders_a_png_of_the_asked_size():
    fig = charts.sheet(1024, 1280)
    charts.title(fig, "Ноябрь 2026", "подзаголовок")
    charts.tiles(fig, [("48", "закрыто"), ("71%", "плана")])
    assert png_size(charts.to_png(fig)) == (1024, 1280)


def test_empty_data_does_not_break_a_panel_or_tiles():
    fig = charts.sheet(1024, 1024)
    charts.tiles(fig, [])
    gs = fig.add_gridspec(1, 1)
    ax = charts.panel(fig, gs[0, 0], "Пусто")
    ax.plot([], [])
    assert png_size(charts.to_png(fig)) == (1024, 1024)


def test_the_bundled_font_is_found_and_has_a_fallback():
    path = font_manager.findfont(charts.FONT, fallback_to_default=False)
    assert "Inter" in path
    assert charts.FONT_BOLD and font_manager.findfont(
        font_manager.FontProperties(family=charts.FONT, weight="bold"), fallback_to_default=False)
    assert "DejaVu Sans" in charts.FONT_FAMILY


def test_numbers_use_a_comma_and_a_real_minus():
    assert charts.num(-1.5) == "−1,5" and charts.signed(-0.94) == "−0,9" and charts.signed(2.4) == "+2,4"


def test_palette_has_no_red_and_roles_are_distinct():
    roles = [charts.MINE, charts.BENCH, charts.BODY, charts.MOOD]
    assert len(set(roles)) == 4
    for c in [*roles, *charts.HEAT]:
        h, s, v = colorsys.rgb_to_hsv(*(int(c[i:i + 2], 16) / 255 for i in (1, 3, 5)))
        assert not (s > .5 and v > .5 and (h < .03 or h > .96))  # nothing red (orange sits at hue ~.05)


def test_the_bundled_fonts_stay_small():
    from pathlib import Path

    folder = Path(charts.__file__).parent / "fonts"
    assert sum(p.stat().st_size for p in folder.glob("*.ttf")) <= 400_000
    assert (folder / "LICENSE").exists()
