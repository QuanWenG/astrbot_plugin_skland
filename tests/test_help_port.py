from io import BytesIO

import pytest
from PIL import Image

from skland.cards import render_help
from skland.renderer import renderer
from skland.schemas.help import help_view
from skland.store import SklandStore
from plugin_harness import Event, make_plugin, run, texts


def test_help_number_name_permissions_and_box():
    menu = help_view("menu", "2.9.0", False)
    entries = [item for section in menu.sections for item in section.items]
    assert all(item.category != "admin" for item in entries)
    for item in entries:
        for key in [item.key, item.func, f"{item.index:02d}"]:
            assert help_view(key, "2.9.0", False).function == item
    assert help_view("box", "2.9.0", False).variant == "roster"
    with pytest.raises(ValueError):
        help_view("admin", "2.9.0", False)
    assert help_view("admin", "2.9.0", True).function.category == "admin"


@pytest.mark.asyncio
async def test_help_cards_and_legacy_text(tmp_path, monkeypatch):
    store = SklandStore(tmp_path / "db")
    await store.initialize()
    obj, _ = make_plugin(store)
    assert "/sk help menu" in texts(await run(obj, Event(group="g"), ["help"]))
    renderer.configure(tmp_path)
    await renderer.start()
    new_context = renderer._browser.new_context

    async def offline(**kwargs):
        context = await new_context(**kwargs)
        await context.route("https://**/*", lambda route: route.abort())
        return context

    monkeypatch.setattr(renderer._browser, "new_context", offline)
    try:
        for key in ("menu", "box", "动态频道"):
            image = Image.open(BytesIO(await render_help(key, "2.9.0", True)))
            assert image.width == 1059 and image.height > 350
    finally:
        await renderer.close()
