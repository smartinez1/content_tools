"""Covers: still images with the Lo-Fi effects (engine and /api/covers)."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from helpers import add_song, use_project

import covers

try:
    from fastapi.testclient import TestClient

    import lyrics_sync_ui
except Exception:
    TestClient = None


def make_picture(path: Path, w: int = 240, h: int = 160) -> Path:
    """A picture with a gradient and a bright square, so framing and effects show."""
    img = np.zeros((h, w, 3), np.uint8)
    img[:, :, 0] = np.linspace(40, 200, w, dtype=np.uint8)[None, :]
    img[:, :, 2] = np.linspace(200, 40, h, dtype=np.uint8)[:, None]
    img[h // 4:h // 2, w // 4:w // 2] = 255
    path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(path), img)
    return path


PLAIN = {"fx": {"enabled": False}}


class TestEngine(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.image = covers.load_image(make_picture(self.root / "a.jpg"))

    def tearDown(self):
        self.tmp.cleanup()

    def test_settings_are_completed_and_clamped(self):
        s = covers.normalise({"zoom": 99, "cx": -4, "title_size": "x", "title_color": "nonsense", "size": 5, "fx": {"fog_blur": 9999}})
        self.assertEqual(s["zoom"], covers.FIELDS["zoom"]["max"])
        self.assertEqual(s["cx"], 0.0)
        self.assertEqual(s["title_size"], covers.FIELDS["title_size"]["default"])
        self.assertEqual(s["title_color"], "#f0ece0")
        self.assertEqual(s["size"], 256)
        self.assertLessEqual(s["fx"]["fog_blur"], 30)
        self.assertEqual(covers.normalise(None)["bg"], "#000000")
        self.assertEqual(covers.normalise({"bg": "#fff"})["bg"], "#ffffff")

    def test_the_cover_is_square_at_the_asked_size(self):
        out = covers.render_cover(self.image, PLAIN, 200)
        self.assertEqual(out.shape, (200, 200, 3))

    def test_the_effects_change_the_picture_and_are_repeatable(self):
        plain = covers.render_cover(self.image, PLAIN, 300)
        one = covers.render_cover(self.image, {"highs": 1.0, "seed": 4}, 300)
        two = covers.render_cover(self.image, {"highs": 1.0, "seed": 4}, 300)
        other = covers.render_cover(self.image, {"highs": 1.0, "seed": 5}, 300)
        self.assertGreater(float(np.abs(one.astype(int) - plain).mean()), 2.0)
        np.testing.assert_array_equal(one, two)
        self.assertGreater(float(np.abs(one.astype(int) - other).mean()), 0.5)  # another roll of the grain

    def test_inset_leaves_a_matte_and_zoom_crops_in(self):
        inset = covers.render_cover(self.image, {**PLAIN, "inset": 0.6, "bg": "#102030"}, 200)
        self.assertEqual(tuple(inset[2, 2]), (0x30, 0x20, 0x10))  # BGR of the matte colour in the corner
        self.assertGreater(int(inset[100, 100].sum()), 0)
        wide = covers.render_cover(self.image, PLAIN, 200)
        tight = covers.render_cover(self.image, {**PLAIN, "zoom": 3.0, "cx": 0.2, "cy": 0.2}, 200)
        self.assertGreater(float(np.abs(wide.astype(int) - tight).mean()), 10.0)

    def test_inset_moves_with_the_position_slider(self):
        up = covers.render_cover(self.image, {**PLAIN, "inset": 0.5, "inset_y": -0.4}, 200)
        down = covers.render_cover(self.image, {**PLAIN, "inset": 0.5, "inset_y": 0.4}, 200)
        self.assertGreater(int(up[30].sum()), 0)
        self.assertEqual(int(up[185].sum()), 0)
        self.assertEqual(int(down[15].sum()), 0)
        self.assertGreater(int(down[170].sum()), 0)

    def test_title_is_drawn_where_asked_and_the_colour_is_used(self):
        base = covers.render_cover(np.zeros((100, 100, 3), np.uint8), PLAIN, 300)
        titled = covers.render_cover(np.zeros((100, 100, 3), np.uint8),
                                     {**PLAIN, "title": "abc", "title_y": 0.8, "title_color": "#ff0000", "title_size": 20, "title_opacity": 1.0}, 300)
        self.assertEqual(int(base.sum()), 0)
        lit = titled.sum(axis=2) > 0
        ys, xs = np.nonzero(lit)
        self.assertGreater(len(ys), 100)
        self.assertGreater(ys.mean(), 300 * 0.65)               # near the asked height
        self.assertLess(abs(xs.mean() - 150), 25)                # and centred
        self.assertGreater(int(titled[..., 2].sum()), 10 * int(titled[..., 0].sum()))  # red, not blue
        # no text, or fully transparent text: nothing drawn
        for off in ({"title": "  "}, {"title": "abc", "title_opacity": 0.0}):
            self.assertEqual(int(covers.render_cover(np.zeros((100, 100, 3), np.uint8), {**PLAIN, **off}, 200).sum()), 0)

    def test_a_font_without_kanji_is_not_taken_for_a_japanese_font(self):
        class Box:
            size = (8, 8)

            def __init__(self, data):
                self.data = data

            def __bytes__(self):
                return self.data

        class LatinOnly:
            def getmask(self, ch):
                return Box(b"\x01" * 6)  # the same empty box for every character

        class Real:
            def getmask(self, ch):
                return Box(b"\x01" * 6 if ch == "希" else b"\x02" * 6)

        self.assertFalse(covers._has_cjk_glyphs(LatinOnly()))
        self.assertTrue(covers._has_cjk_glyphs(Real()))
        with mock.patch("PIL.ImageFont.truetype", return_value=LatinOnly()), \
                mock.patch.object(covers.subprocess, "run", return_value=mock.Mock(stdout="/usr/share/fonts/DejaVuSans.ttf\n0")), \
                mock.patch.object(covers, "_CJK_FALLBACKS", ()):
            self.assertIsNone(covers._cjk_font(40))

    def test_japanese_text_is_drawn_with_a_japanese_font(self):
        if covers._cjk_font(40) is None:
            self.skipTest("no Japanese font on this machine")

        def draw(text):
            s = {**PLAIN, "title": text, "title_size": 20, "title_opacity": 1.0, "title_y": 0.5}
            return covers.render_cover(np.zeros((100, 100, 3), np.uint8), s, 400)

        kanji, other, mixed = draw("希望"), draw("夜明け"), draw("cerca 希望")
        self.assertGreater(int((kanji.sum(axis=2) > 0).sum()), 500)
        # a missing glyph is the same empty box for every character; real glyphs differ per word
        self.assertFalse(np.array_equal(kanji, draw("希希")))
        self.assertGreater(int((other.sum(axis=2) > 0).sum()), 500)
        # Latin and Japanese letters share one line
        ys = np.nonzero((mixed.sum(axis=2) > 0).any(axis=1))[0]
        self.assertLess(ys.max() - ys.min(), 400 * 0.2)

    def test_every_export_format_encodes_a_readable_file(self):
        import io

        from PIL import Image

        frame = np.random.default_rng(1).integers(0, 255, (64, 64, 3), dtype=np.uint8)
        sizes = {}
        for kind, info in covers.EXPORT_FORMATS.items():
            data = covers.encode(frame, kind, 90)
            sizes[kind] = len(data)
            if kind == "pdf":
                self.assertTrue(data.startswith(b"%PDF"))
                continue
            img = Image.open(io.BytesIO(data))
            self.assertEqual(img.size, (64, 64), kind)
            if kind in ("png", "tiff", "bmp"):  # lossless: the pixels survive (RGB order, not BGR)
                self.assertTrue(np.array_equal(np.asarray(img.convert("RGB"))[..., ::-1], frame), kind)
        self.assertLess(sizes["jpg"], sizes["png"])
        self.assertGreater(len(covers.encode(frame, "jpg", 95)), len(covers.encode(frame, "jpg", 50)))
        self.assertTrue(covers.encode(frame, "nonsense").startswith(b"\x89PNG"))
        self.assertEqual({f["id"] for f in covers.schema()["formats"]}, set(covers.EXPORT_FORMATS))

    def test_name_is_a_second_text_layer_with_its_own_place_and_colour(self):
        black = np.zeros((100, 100, 3), np.uint8)
        s = {**PLAIN, "title": "", "name": "cerca", "name_y": 0.9, "name_color": "#00ff00", "name_size": 10, "name_opacity": 1.0}
        out = covers.render_cover(black, s, 300)
        ys, _ = np.nonzero(out.sum(axis=2) > 0)
        self.assertGreater(len(ys), 50)
        self.assertGreater(ys.mean(), 300 * 0.8)
        self.assertGreater(int(out[..., 1].sum()), 10 * int(out[..., 2].sum()))  # green
        both = covers.render_cover(black, {**s, "title": "abc", "title_y": 0.1, "title_opacity": 1.0}, 300)
        ys, _ = np.nonzero(both.sum(axis=2) > 0)
        self.assertLess(ys.min(), 300 * 0.2)   # the title is up there too
        self.assertGreater(ys.max(), 300 * 0.8)

    def test_logo_is_screened_on_so_its_black_disappears_and_it_stays_centred_on_the_word(self):
        logo = np.zeros((100, 400, 3), np.uint8)
        logo[:] = 6                                   # a dark, noisy banner
        logo[40:60, 300:380] = 255                    # the word, on the right
        base = np.full((100, 100, 3), 90, np.uint8)
        off = covers.render_cover(base, PLAIN, 200)
        on = covers.render_cover(base, {**PLAIN, "logo_on": True, "logo_size": 50, "logo_x": 0.5, "logo_y": 0.5}, 200, logo)
        np.testing.assert_array_equal(covers.render_cover(base, {**PLAIN, "logo_on": True}, 200, None), off)  # no logo loaded
        changed = (np.abs(on.astype(int) - off.astype(int)).sum(axis=2) > 30)
        ys, xs = np.nonzero(changed)
        self.assertGreater(len(ys), 100)
        self.assertLess(abs(xs.mean() - 100), 8)      # the word is centred, not the banner
        self.assertLess(abs(ys.mean() - 100), 8)
        self.assertEqual(tuple(on[2, 2]), tuple(off[2, 2]))  # the banner's black left the picture alone
        # normal blend keeps the banner; opacity 0 or the switch off leave the picture alone
        normal = covers.render_cover(base, {**PLAIN, "logo_on": True, "logo_screen": False, "logo_size": 50}, 200, logo)
        self.assertGreater(float(np.abs(normal.astype(int) - off).mean()), 5.0)
        for off_case in ({"logo_on": False}, {"logo_on": True, "logo_opacity": 0.0}):
            np.testing.assert_array_equal(covers.render_cover(base, {**PLAIN, **off_case}, 200, logo), off)

    def test_logo_off_the_edge_does_not_break(self):
        logo = np.full((40, 80, 3), 255, np.uint8)
        out = covers.render_cover(self.image, {**PLAIN, "logo_on": True, "logo_x": 1.0, "logo_y": 0.0, "logo_size": 80}, 200, logo)
        self.assertEqual(out.shape, (200, 200, 3))
        far = covers.render_cover(self.image, {**PLAIN, "logo_on": True, "logo_x": 5.0}, 200, logo)  # clamped to the picture
        self.assertEqual(far.shape, (200, 200, 3))

    def test_mids_drive_the_glitch(self):
        calm = covers.render_cover(self.image, {"fx": {"fuzzed_glitch": True, "crt_scanlines": False, "iso_noise": False,
                                                       "fogged_glass_vignette": False, "chromatic_aberration": False,
                                                       "sidechain_pump": False, "color_wash": False}, "mids": 0.0}, 300)
        wild = covers.render_cover(self.image, {"fx": {"fuzzed_glitch": True, "crt_scanlines": False, "iso_noise": False,
                                                       "fogged_glass_vignette": False, "chromatic_aberration": False,
                                                       "sidechain_pump": False, "color_wash": False, "glitch_max_shift": 40}, "mids": 1.0}, 300)
        plain = covers.render_cover(self.image, PLAIN, 300)
        np.testing.assert_array_equal(calm, plain)
        self.assertGreater(float(np.abs(wild.astype(int) - plain).mean()), 0.2)

    def test_every_preset_renders_and_the_schema_leaves_out_the_music_knobs(self):
        for preset in covers.PRESETS:
            out = covers.render_cover(self.image, {**preset["settings"], "title": "x"}, 240)
            self.assertEqual(out.shape, (240, 240, 3), preset["id"])
        schema = covers.schema()
        self.assertNotIn("audio", {g["id"] for g in schema["fx"]["groups"]})
        self.assertFalse([n for n, f in schema["fx"]["fields"].items() if f["group"] in covers.EXCLUDED_FX_GROUPS])
        self.assertIn("wash_amount", schema["fx"]["fields"])

    def test_pixel_sized_effects_look_alike_at_preview_and_export_size(self):
        """The same settings at 1080 and at 2160 px are the same picture, only bigger."""
        s = {"fx": {"chromatic_aberration": True, "ca_shift_px": 6, "iso_noise": False, "fuzzed_glitch": False,
                    "fogged_glass_vignette": False, "crt_scanlines": False}}
        small = covers.render_cover(self.image, s, 1080)
        big = covers.render_cover(self.image, s, 2160)
        shrunk = cv2.resize(big, (1080, 1080), interpolation=cv2.INTER_AREA)
        self.assertLess(float(np.abs(small.astype(int) - shrunk).mean()), 3.0)

    def test_transparent_pictures_sit_on_the_matte_and_bad_files_raise(self):
        from PIL import Image

        rgba = Image.new("RGBA", (40, 40), (255, 0, 0, 0))
        rgba.save(self.root / "t.png")
        self.assertEqual(tuple(covers.load_image(self.root / "t.png", (7, 8, 9))[5, 5]), (7, 8, 9))
        (self.root / "bad.jpg").write_bytes(b"not a picture")
        with self.assertRaises(ValueError):
            covers.load_image(self.root / "bad.jpg")


@unittest.skipIf(TestClient is None, "fastapi not installed")
class TestApi(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "songs").mkdir()
        add_song(self.root, "song", master=True)
        self.stop = use_project(self.root)
        self.client = TestClient(lyrics_sync_ui.app)
        make_picture(self.root / "other_pics" / "cover one.jpg")

    def tearDown(self):
        self.stop()
        self.tmp.cleanup()

    def test_schema_and_sources(self):
        schema = self.client.get("/api/covers/schema").json()
        self.assertEqual({p["id"] for p in schema["presets"]}, {"lofi", "snow", "rain"})
        self.assertIn("zoom", schema["fields"])
        images = self.client.get("/api/covers/sources").json()["images"]
        self.assertEqual([i["path"] for i in images], ["other_pics/cover one.jpg"])

    def test_preview_returns_a_square_jpeg(self):
        res = self.client.post("/api/covers/preview", json={"path": "other_pics/cover one.jpg", "settings": {"title": "hola"}, "size": 320})
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.headers["content-type"], "image/jpeg")
        img = cv2.imdecode(np.frombuffer(res.content, np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(img.shape[:2], (320, 320))
        thumb = self.client.get("/api/covers/image", params={"path": "other_pics/cover one.jpg", "thumb": 100})
        small = cv2.imdecode(np.frombuffer(thumb.content, np.uint8), cv2.IMREAD_COLOR)
        self.assertEqual(max(small.shape[:2]), 100)

    def test_logo_comes_from_the_project_logo_or_a_chosen_picture(self):
        logo = self.root / "gemini_gens" / "logo.png"
        logo.parent.mkdir()
        img = np.zeros((60, 240, 3), np.uint8)
        img[20:40, 150:230] = 255
        cv2.imwrite(str(logo), img)
        post = lambda settings: self.client.post("/api/covers/preview", json={  # noqa: E731
            "path": "other_pics/cover one.jpg", "settings": settings, "size": 300})
        decode = lambda res: cv2.imdecode(np.frombuffer(res.content, np.uint8), cv2.IMREAD_COLOR)  # noqa: E731
        plain = decode(post({"fx": {"enabled": False}}))
        # the test project has no logo configured: asking for it says so
        miss = post({"fx": {"enabled": False}, "logo_on": True})
        self.assertEqual(miss.status_code, 404)
        with mock.patch.object(lyrics_sync_ui, "LOGO_FILE", logo):
            self.assertEqual(self.client.get("/api/covers/schema").json()["default_logo"], "gemini_gens/logo.png")
            with_logo = decode(post({"fx": {"enabled": False}, "logo_on": True, "logo_y": 0.5}))
        self.assertGreater(float(np.abs(with_logo.astype(int) - plain).mean()), 2.0)
        # a picture of the project can be the logo instead; one outside it cannot
        chosen = post({"fx": {"enabled": False}, "logo_on": True, "logo_path": "gemini_gens/logo.png", "logo_y": 0.5})
        np.testing.assert_array_equal(decode(chosen), with_logo)
        self.assertEqual(post({"logo_on": True, "logo_path": "../x.png"}).status_code, 400)

    def test_pictures_must_exist_inside_the_project(self):
        post = lambda path: self.client.post("/api/covers/preview", json={"path": path}).status_code  # noqa: E731
        self.assertEqual(post("../outside.jpg"), 400)
        self.assertEqual(post("/etc/passwd"), 400)
        self.assertEqual(post("other_pics/missing.jpg"), 404)
        self.assertEqual(post(""), 400)
        (self.root / "other_pics" / "notes.txt").write_text("x")
        self.assertEqual(post("other_pics/notes.txt"), 404)
        (self.root / "other_pics" / "bad.jpg").write_bytes(b"nope")
        self.assertEqual(post("other_pics/bad.jpg"), 422)

    def test_upload_keeps_existing_files(self):
        first = self.client.put("/api/covers/upload", params={"filename": "cover one.jpg"}, content=b"\xff\xd8abc")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["name"], "cover one 2.jpg")
        self.assertTrue((self.root / "other_pics" / "cover one.jpg").stat().st_size > 10)  # untouched
        self.assertEqual(self.client.put("/api/covers/upload", params={"filename": "x.exe"}, content=b"a").status_code, 400)
        self.assertEqual(self.client.put("/api/covers/upload", params={"filename": ".hid.jpg"}, content=b"a").status_code, 400)
        self.assertEqual(self.client.put("/api/covers/upload", params={"filename": "e.png"}, content=b"").status_code, 400)
        self.assertEqual(self.client.put("/api/covers/upload", params={"filename": "../../e.png"}, content=b"a").json()["name"], "e.png")

    def test_export_saves_the_cover_and_its_settings_and_can_be_reopened(self):
        res = self.client.post("/api/covers/export", json={
            "path": "other_pics/cover one.jpg", "name": "my/cover", "format": "png", "song": "song",
            "settings": {"size": 512, "title": "erials", "zoom": 1.5},
        })
        self.assertEqual(res.status_code, 200, res.text)
        out = self.root / res.json()["path"]
        self.assertEqual(out.parent, self.root / "songs" / "song" / "exports" / "covers")
        self.assertEqual(out.name, "mycover.png")
        self.assertEqual(cv2.imread(str(out)).shape[:2], (512, 512))
        side = json.loads(out.with_suffix(".cover.json").read_text())
        self.assertEqual(side["source"], "other_pics/cover one.jpg")
        self.assertEqual(side["settings"]["title"], "erials")
        # listed with the song's covers, and its settings come back for editing again
        paths = [i["path"] for i in self.client.get("/api/covers/sources").json()["images"]]
        self.assertIn(res.json()["path"], paths)
        again = self.client.get("/api/covers/settings", params={"path": res.json()["path"]}).json()
        self.assertEqual(again["settings"]["zoom"], 1.5)
        self.assertEqual(again["source"], "other_pics/cover one.jpg")
        self.assertIsNone(self.client.get("/api/covers/settings", params={"path": "other_pics/cover one.jpg"}).json()["settings"])
        # exporting over the same name keeps the old one in the trash instead of losing it
        again = self.client.post("/api/covers/export", json={"path": "other_pics/cover one.jpg", "name": "my/cover", "format": "png",
                                                             "song": "song", "settings": {"size": 300}})
        self.assertEqual(again.status_code, 200)
        self.assertEqual(cv2.imread(str(out)).shape[:2], (300, 300))

    def test_export_in_every_format_and_quality(self):
        for kind, ext in (("webp", "webp"), ("tiff", "tif"), ("bmp", "bmp"), ("pdf", "pdf"), ("png", "png"), ("nonsense", "png")):
            res = self.client.post("/api/covers/export", json={"path": "other_pics/cover one.jpg", "name": f"as {kind}", "format": kind,
                                                               "song": "song", "settings": {"size": 256}})
            self.assertEqual(res.status_code, 200, res.text)
            self.assertEqual(res.json()["name"], f"as {kind}.{ext}")
            self.assertTrue((self.root / res.json()["path"]).stat().st_size > 100)
        sizes = []
        for q in (40, 100):
            res = self.client.post("/api/covers/export", json={"path": "other_pics/cover one.jpg", "name": "q", "format": "jpg", "quality": q,
                                                               "song": "song", "settings": {"size": 256}}).json()
            sizes.append(res["size_mb"])
        self.assertLess(sizes[0], sizes[1])
        self.assertEqual({f["id"] for f in self.client.get("/api/covers/schema").json()["formats"]}, set(covers.EXPORT_FORMATS))

    def test_export_without_a_song_goes_to_other_pics_as_jpeg(self):
        res = self.client.post("/api/covers/export", json={"path": "other_pics/cover one.jpg", "format": "jpg", "settings": {"size": 300}})
        self.assertEqual(res.json()["path"], "other_pics/cover one - cover.jpg")
        self.assertEqual(self.client.post("/api/covers/export", json={"path": "other_pics/cover one.jpg", "song": "ghost"}).status_code, 404)


if __name__ == "__main__":
    unittest.main()
