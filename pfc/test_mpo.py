import unittest
from io import BytesIO

from domain import Hold, prepare
from PIL import Image


class PrimaryPhoto(unittest.TestCase):
    def test_mpo_primary_only(self):
        buf = BytesIO()
        meta = Image.Exif()
        meta[36867] = "2026:12:23 12:30:00"
        meta[34853] = {1: "N", 2: (30, 0, 0), 3: "E", 4: (130, 0, 0)}
        Image.new("RGB", (120, 60), "red").save(
            buf,
            format="MPO",
            save_all=True,
            append_images=[Image.new("RGB", (120, 60), "blue")],
            exif=meta,
        )
        with Image.open(BytesIO(buf.getvalue()), formats=("JPEG",)) as source:
            self.assertEqual(source.format, "MPO")
            self.assertEqual(source.n_frames, 2)
        clean, when, basis = prepare(buf.getvalue(), {})
        self.assertEqual(when.isoformat(), "2026-12-23T12:30:00+09:00")
        self.assertEqual(basis, "EXIF/JST")
        with Image.open(BytesIO(clean)) as output:
            self.assertEqual(output.format, "JPEG")
            self.assertEqual(getattr(output, "n_frames", 1), 1)
            self.assertFalse(output.getexif())
            r, _g, b = output.getpixel((10, 10))
            self.assertGreater(r, 200)
            self.assertLess(b, 30)

    def test_animated_webp_rejected(self):
        buf = BytesIO()
        Image.new("RGB", (20, 20), "red").save(
            buf,
            format="WEBP",
            save_all=True,
            append_images=[Image.new("RGB", (20, 20), "blue")],
            duration=100,
        )
        with self.assertRaisesRegex(Hold, "image"):
            prepare(buf.getvalue(), {"server_modified": "2026-12-23T03:00:00Z"})
