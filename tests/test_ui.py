"""Headless UI test: open a synthetic recording in the editor and exercise the main features."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest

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
    ed.resize(1200, 800)
    ed.show()
    ed.load(project.folder)
    app.processEvents()
    assert ed.preview.pix is not None

    ed.panels["background"]._preset("solid", ("#112233",))
    ed.add_item("zoom", 0.5)
    ed.add_item("text", 0.2)
    ed.tabs.setCurrentWidget(ed.panels["zoom"])
    ed.timeline.select("zoom", 0)
    ed._preview_point(0.2, 0.2)
    assert ed.preview.guide is not None
    assert ed.project.zooms[0].cx < 0.5

    ed._commit()
    ed.delete_selected()
    assert ed.project.zooms == []
    ed._commit()
    ed.undo()
    assert len(ed.project.zooms) == 1
    ed.redo()
    assert ed.project.zooms == []

    ed._save()
    saved = Project.load(project.folder)
    assert saved.background.color1 == "#112233" and len(saved.texts) == 1
    ed.shutdown()
