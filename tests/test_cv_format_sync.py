"""One CV format for both apps: Resume Matcher's Formatting panel and Job Agent's Settings write the same place."""
from jobagent import cv_format


def test_round_trip_and_two_way(monkeypatch, tmp_path):
    monkeypatch.setattr(cv_format, "PATH", tmp_path / "cv_format.json")
    store = {"settings": None}

    class H:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def get(self, path): return type("R", (), {"json": lambda s: dict(store)})()
        def put(self, path, json): store["settings"] = json["settings"]; return type("R", (), {"raise_for_status": lambda s: None})()
    monkeypatch.setattr(cv_format, "_rm_http", lambda: H())
    assert cv_format.load() == cv_format.DEFAULT                       # nothing saved anywhere yet
    rm_side = {"template": "modern", "pageSize": "A4", "margins": {"top": 12, "bottom": 12, "left": 14, "right": 14},
               "spacing": {"section": 2, "item": 2, "lineHeight": 2}, "fontSize": {"base": 2, "headerScale": 4, "headerFont": "lato",
               "bodyFont": "inter"}, "compactMode": True, "showContactIcons": True, "accentColor": "green"}
    store["settings"] = rm_side                                        # you changed it in Resume Matcher
    f = cv_format.load()
    assert f["template"] == "modern" and f["marginLeft"] == 14 and f["headerFont"] == "lato" and f["compactMode"] is True
    assert cv_format.to_rm(f) == rm_side                               # nothing lost either way
    cv_format.save({**f, "template": "clean", "accentColor": "red"})   # you changed it in Job Agent's Settings
    assert store["settings"]["template"] == "clean" and store["settings"]["accentColor"] == "red"
    assert cv_format.load()["template"] == "clean"


def test_preview_is_cached_per_text_and_format(monkeypatch):
    """Going back to a format you already looked at is instant; a CV text change makes a fresh preview."""
    renders, text = [], {"v": "a"}
    monkeypatch.setattr(cv_format, "_content_key", lambda fam: text["v"])
    monkeypatch.setattr(cv_format, "_render_pages", lambda f, fam, dpi: renders.append(f.get("template")) or [f.get("template")])
    cv_format._PREVIEWS.clear()
    assert cv_format.preview_pages({"template": "modern"}) == ["modern"]
    assert cv_format.preview_pages({"template": "clean"}) == ["clean"]
    assert cv_format.preview_pages({"template": "modern"}) == ["modern"] and renders == ["modern", "clean"]   # cached
    text["v"] = "b"                                                    # you edited the CV in Resume Matcher
    cv_format.preview_pages({"template": "modern"}); assert renders == ["modern", "clean", "modern"]
