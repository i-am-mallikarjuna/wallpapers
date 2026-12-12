#!/usr/bin/env python3
"""Builds viewable previews and the README gallery from the sketches attached to this repo's releases.

The originals in the releases are never changed. Each one gets a PNG preview (flattened on white,
at most MAX_SIDE px on the long side) and a small JPEG thumbnail for the gallery. Only new or replaced
files are downloaded; previews of deleted files are removed.

Needs GITHUB_TOKEN and GITHUB_REPOSITORY (owner/name) in the environment.
"""
import json
import os
import pathlib
import re
import shutil
import tempfile
import urllib.request

from PIL import Image, ImageOps

Image.MAX_IMAGE_PIXELS = None  # sketches can be very large

ROOT = pathlib.Path(__file__).resolve().parent.parent
PREVIEWS = ROOT / "previews"
THUMBS = ROOT / "thumbs"
INDEX = PREVIEWS / "index.json"
README = ROOT / "README.md"
EXTENSIONS = {".tif", ".tiff", ".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".psd"}
MAX_SIDE = 6000
THUMB_WIDTH = 480
COLUMNS = 3

REPO = os.environ["GITHUB_REPOSITORY"]
TOKEN = os.environ["GITHUB_TOKEN"]


class _DropAuthOnRedirect(urllib.request.HTTPRedirectHandler):
    # Asset downloads redirect to signed storage URLs, which reject a second Authorization header.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None:
            new.remove_header("Authorization")
        return new


_opener = urllib.request.build_opener(_DropAuthOnRedirect)


def _request(url, accept="application/vnd.github+json"):
    return urllib.request.Request(url, headers={"Authorization": f"Bearer {TOKEN}", "Accept": accept})


def release_assets():
    assets, page = [], 1
    while True:
        with _opener.open(_request(f"https://api.github.com/repos/{REPO}/releases?per_page=100&page={page}")) as r:
            releases = json.load(r)
        for release in releases:
            if release["draft"]:
                continue
            for asset in release["assets"]:
                if pathlib.Path(asset["name"]).suffix.lower() in EXTENSIONS and asset["state"] == "uploaded":
                    assets.append(asset)
        if len(releases) < 100:
            return assets
        page += 1


def download(asset, folder):
    path = pathlib.Path(folder) / asset["name"]
    with _opener.open(_request(asset["url"], "application/octet-stream")) as r, open(path, "wb") as out:
        shutil.copyfileobj(r, out, 1 << 20)
    if path.stat().st_size != asset["size"]:
        raise IOError(f"downloaded {path.stat().st_size} of {asset['size']} bytes")
    return path


def viewable(im):
    im.seek(0)  # first page of multi-page files
    im = ImageOps.exif_transpose(im)
    if im.mode.startswith("I"):  # 16/32-bit greyscale
        im = im.convert("I").point(lambda v: v / 256).convert("L")
    if im.mode in ("RGBA", "LA", "PA") or (im.mode == "P" and "transparency" in im.info):
        im = im.convert("RGBA")
        flat = Image.new("RGB", im.size, "white")
        flat.paste(im, mask=im.getchannel("A"))
        return flat
    return im.convert("RGB")


def slug(name, taken):
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", pathlib.Path(name).stem).strip("-.") or "sketch"
    candidate, n = base, 2
    while candidate in taken:
        candidate, n = f"{base}-{n}", n + 1
    return candidate


def write_readme(entries):
    cells = [
        f'<td align="center" valign="top"><a href="previews/{e["slug"]}.png">'
        f'<img src="thumbs/{e["slug"]}.jpg" width="240" alt="{e["title"]}"></a><br>'
        f'{e["title"]}<br><sub>{e["width"]}×{e["height"]}</sub></td>'
        for e in entries
    ]
    rows = ["<tr>\n" + "\n".join(cells[i:i + COLUMNS]) + "\n</tr>" for i in range(0, len(cells), COLUMNS)]
    gallery = "<table>\n" + "\n".join(rows) + "\n</table>" if rows else "_No sketches yet._"
    README.write_text(
        f"# {REPO.split('/')[1].replace('-', ' ').title()}\n\n"
        f"Original files are in [Releases](https://github.com/{REPO}/releases) and stay exactly as uploaded.\n"
        "Tap a picture to open its full preview.\n\n"
        f"{gallery}\n\n"
        "## Adding sketches\n\n"
        "Open **Releases → Originals**, tap the pencil icon (Edit), attach the files and tap **Update release**.\n"
        "Previews and this gallery update by themselves within an hour. For an instant update, open\n"
        "**Actions → Previews → Run workflow** (`tools/previews.py` does the work).\n"
    )


def main():
    PREVIEWS.mkdir(exist_ok=True)
    THUMBS.mkdir(exist_ok=True)
    index = json.loads(INDEX.read_text()) if INDEX.exists() else {}
    current = {str(a["id"]): a for a in release_assets()}

    for key in [k for k in index if k not in current]:
        (PREVIEWS / f"{index[key]['slug']}.png").unlink(missing_ok=True)
        (THUMBS / f"{index[key]['slug']}.jpg").unlink(missing_ok=True)
        print(f"removed {index.pop(key)['name']}")

    with tempfile.TemporaryDirectory() as tmp:
        for key, asset in current.items():
            known = index.get(key)
            if known and known["updated"] == asset["updated_at"] and (PREVIEWS / f"{known['slug']}.png").exists():
                continue
            taken = {e["slug"] for k, e in index.items() if k != key}
            name = known["slug"] if known else slug(asset["name"], taken)
            try:
                path = download(asset, tmp)
                with Image.open(path) as original:
                    width, height = original.size
                    im = viewable(original)
                if max(im.size) > MAX_SIDE:
                    im.thumbnail((MAX_SIDE, MAX_SIDE), Image.LANCZOS)
                im.save(PREVIEWS / f"{name}.png", optimize=True)
                thumb = im.copy()
                thumb.thumbnail((THUMB_WIDTH, THUMB_WIDTH * 4), Image.LANCZOS)
                thumb.save(THUMBS / f"{name}.jpg", quality=88)
                path.unlink()
            except Exception as e:  # keep going; this file is retried on the next run
                print(f"::warning::Could not preview {asset['name']}: {e}")
                continue
            index[key] = {
                "name": asset["name"], "slug": name, "title": pathlib.Path(asset["name"]).stem,
                "updated": asset["updated_at"], "created": asset["created_at"], "width": width, "height": height,
            }
            print(f"previewed {asset['name']} ({width}×{height})")

    INDEX.write_text(json.dumps(index, indent=2, ensure_ascii=False) + "\n")
    write_readme(sorted(index.values(), key=lambda e: e["created"], reverse=True))


if __name__ == "__main__":
    main()
