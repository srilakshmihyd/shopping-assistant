"""Runs INSIDE the OpenShell box: opens the files of one upload and prints what is safe to use.

   1. scan      look for known malware, before anything opens the files
   2. open      only real JPG, PNG and PDF files
   3. clean up  turn it upright, limit the size, and make a gray copy for OCR
   4. OCR       read the text

It prints JSON: {"files": [...]}, and for each file {"pages": [{"text": ..., "image": ...}]}
or {"rejected": "malware"}.
The image is painted again from the pixels, so nothing hidden in the old file comes along.
If the scanner itself fails, this program crashes on purpose: an unscanned file is never opened.
"""

import base64
import io
import json
import subprocess
import sys

import pypdfium2
from PIL import Image, ImageOps

MAX_PAGES = 5
MAX_PIXELS = 50_000_000  # a small file can unpack into a picture that fills the memory
LONG_SIDE = 2000  # pixels: enough to read small print
MAX_TEXT = 20_000  # letters per page


class Rejected(Exception):
    pass


def scan(paths):
    """Returns the files with malware. All at once, because the scanner needs long to load its list."""
    done = subprocess.run(["clamscan", "--no-summary", *paths], capture_output=True, text=True, timeout=200)
    lines = done.stdout.splitlines()
    infected = {path for path in paths if any(line.startswith(f"{path}: ") and line.endswith(" FOUND") for line in lines)}
    # "Not reported" is not good enough: the scanner must say OK for every other file.
    if done.returncode not in (0, 1) or any(f"{path}: OK" not in lines for path in paths if path not in infected):
        raise RuntimeError(f"The malware scanner failed with code {done.returncode}.")
    return infected


def open_pages(path):
    """The first bytes tell what a file really is. Its name can lie."""
    with open(path, "rb") as file:
        start = file.read(8)
    if start.startswith(b"%PDF-"):
        return open_pdf(path)
    if start.startswith((b"\xff\xd8\xff", b"\x89PNG\r\n\x1a\n")):
        return [open_photo(path)]
    raise Rejected("wrong_type")


def open_photo(path):
    photo = Image.open(path, formats=["JPEG", "PNG"])
    if photo.width * photo.height > MAX_PIXELS:  # known before the pixels are unpacked
        raise Rejected("too_big")
    return photo


def open_pdf(path):
    pdf = pypdfium2.PdfDocument(path)
    if len(pdf) > MAX_PAGES:
        raise Rejected("too_many_pages")
    return [page.render(scale=LONG_SIDE / max(page.get_size())).to_pil() for page in pdf]


def clean(photo):
    photo = ImageOps.exif_transpose(photo)  # phones save photos sideways, with a note to turn them
    photo.thumbnail((LONG_SIDE, LONG_SIDE))
    photo = photo.convert("RGBA")
    page = Image.new("RGBA", photo.size, "white")  # see-through parts become white, like paper
    return Image.alpha_composite(page, photo).convert("RGB")


def straighten(photo):
    """Turns a crooked photo, so the lines of text lie flat. Otherwise a price can seem to belong to the line above."""
    small = ImageOps.autocontrast(ImageOps.grayscale(photo))
    small.thumbnail((700, 700))

    def flatness(angle):
        # Every row of pixels becomes one number. With flat lines, text rows and empty rows are very different.
        turned = small.rotate(angle, resample=Image.BILINEAR, fillcolor=small.getpixel((0, 0)))
        rows = list(turned.resize((1, turned.height), Image.BOX).getdata())
        return sum((a - b) ** 2 for a, b in zip(rows, rows[1:]))

    best = max(range(-20, 21), key=flatness)
    best = max((best + step / 4 for step in range(-4, 5)), key=flatness)
    if abs(best) < 1 or flatness(best) < 1.3 * flatness(0):
        return photo  # it is straight already, or we aren't sure
    return photo.rotate(best, resample=Image.BICUBIC, expand=True, fillcolor=photo.getpixel((0, 0)))


def read_text(photo):
    gray = ImageOps.autocontrast(ImageOps.grayscale(photo))
    done = subprocess.run(["tesseract", "stdin", "stdout"], input=to_bytes(gray, "PNG"), capture_output=True, timeout=60, check=True)
    return done.stdout.decode(errors="replace").strip()[:MAX_TEXT]


def to_bytes(photo, kind):
    file = io.BytesIO()
    photo.save(file, kind)
    return file.getvalue()


def check(path):
    try:
        photos = [straighten(clean(page)) for page in open_pages(path)]
    except Rejected:
        raise
    except Exception:  # broken, locked with a password, or made to confuse us
        raise Rejected("unreadable")
    if not photos:
        raise Rejected("unreadable")
    return [{"text": read_text(photo), "image": base64.b64encode(to_bytes(photo, "JPEG")).decode()} for photo in photos]


def main(paths):
    infected = scan(paths)
    results = []
    for path in paths:
        try:
            if path in infected:
                raise Rejected("malware")
            results.append({"pages": check(path)})
        except Rejected as reason:  # the other files can still be fine
            results.append({"rejected": str(reason)})
    print(json.dumps({"files": results}))


if __name__ == "__main__":
    main(sys.argv[1:])
