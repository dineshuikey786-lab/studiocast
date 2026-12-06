"""Headless UI test: open a synthetic recording in the editor and exercise the main features."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402

pytest.importorskip("PySide6.QtWidgets")
from PySide6.QtWidgets import QApplication  # noqa: E402

from studiocast.editor.project import Project  # noqa: E402
from tests.test_engine import project  # noqa: E402,F401  (fixture)


@pytest.fixture(scope="module")
def app():
    a = QApplication.instance() or QApplication([])
    yield a


def test_editor_flow(app, project):  # noqa: F811
    from studiocast.ui.editor_page import EditorPage
    ed = EditorPage()
    ed.resize(1400, 860)
    ed.show()
    ed.load(project.folder)
    app.processEvents()
    assert ed.preview.pix is not None

    # every panel renders/refreshes without errors
    for key in ed.panels:
        ed.show_panel(key)
        app.processEvents()

    ed.panels["background"]._preset("solid", ("#112233",))
    ed.add_item("zoom", 0.5)
    ed.show_panel("zoom")
    ed.select("zoom", 0)
    ed._preview_press(0.2, 0.2)
    assert ed.preview.guides and ed.project.zooms[0].cx < 0.5

    # annotation: add, drag-draw on the preview
    ed.add_annotation("rect", 0.2)
    assert ed.sel_kind == "anno"
    ed._preview_press(0.3, 0.3)
    ed._preview_drag(0.6, 0.6)
    a = ed.project.annotations[0]
    assert a.x1 > a.x0 and a.y1 > a.y0

    # auto zoom (click + typing from the fixture), typing speed-up, pauses
    ed.panels["zoom"]._auto()
    assert any(z.reason for z in ed.project.zooms)
    ed.panels["smartcut"]._typing()
    assert ed.project.speeds and ed.timemap.duration < 3.0

    # undo / redo
    ed._commit()
    n = len(ed.project.annotations)
    ed.select("anno", 0)
    ed.delete_selected()
    ed._commit()
    ed.undo()
    assert len(ed.project.annotations) == n
    ed.redo()
    assert len(ed.project.annotations) == n - 1

    # playback skips cuts
    from studiocast.editor.project import Range
    ed.project.cuts = [Range(0.2, 2.0)]
    ed.on_changed()
    ed.seek(0.0)
    ed.play()
    import time
    t0 = time.time()
    while time.time() - t0 < 0.4:
        app.processEvents()
    ed.stop()
    assert ed.playhead >= 2.0

    # export panel: file type switch
    ed.show_panel("export")
    ex = ed.panels["export"]
    ex.ftype.setCurrentIndex(ex.ftype.findData("gif"))
    assert ed.project.export.format == "gif" and ex.export_btn.text() == "Export GIF"
    assert ex.gif_w.isVisibleTo(ex)
    ex.ftype.setCurrentIndex(ex.ftype.findData("mp4"))

    ed._save()
    saved = Project.load(project.folder)
    assert saved.background.color1 == "#112233" and saved.cuts[0].end == 2.0
    ed.shutdown()
