#!/usr/bin/env python3
"""Builds viewable previews, the README gallery and the website (index.html) from the sketches attached to
this repo's releases.

The originals in the releases are never changed. Each one gets a PNG preview (flattened on white,
at most MAX_SIDE px on the long side) and a small JPEG thumbnail for the gallery. Only new or replaced
files are downloaded; previews of deleted files are removed.

order.txt sets the order on the website and in the README. It is rewritten on every run: deleted sketches
are dropped and new ones are added at the top.

Needs GITHUB_TOKEN and GITHUB_REPOSITORY (owner/name) in the environment.
"""
import html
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
SITE = ROOT / "index.html"
ORDER = ROOT / "order.txt"
EXTENSIONS = {".tif", ".tiff", ".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp", ".psd"}
MAX_SIDE = 6000
THUMB_SIDE = 960  # long side of gallery thumbnails; sharp enough for a full-width card on a phone
COLUMNS = 3

REPO = os.environ["GITHUB_REPOSITORY"]
TOKEN = os.environ["GITHUB_TOKEN"]
OWNER, NAME = REPO.split("/")
TITLE = NAME.replace("-", " ").title()
SITE_URL = f"https://{OWNER.lower()}.github.io/{NAME}/"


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
        f"# {TITLE}\n\n"
        f"Website: {SITE_URL}\n\n"
        f"Original files are in [Releases](https://github.com/{REPO}/releases) and stay exactly as uploaded.\n"
        "Tap a picture to open its full preview.\n\n"
        f"{gallery}\n\n"
        "## Adding sketches\n\n"
        "Open **Releases → Originals**, tap the pencil icon (Edit), attach the files and tap **Update release**.\n"
        "Previews, this gallery and the website update by themselves a minute or two after you tap **Update release**\n"
        "or commit a change. To update them by hand, open **Actions → Previews → Run workflow**\n"
        "(`tools/previews.py` does the work).\n\n"
        "## Changing the order\n\n"
        f"Open [order.txt](https://github.com/{REPO}/edit/main/order.txt), move the names up or down and tap\n"
        "**Commit changes**. The website and this gallery follow that order a minute or two later.\n"
        "New sketches are added at the top.\n"
    )


ORDER_HEADER = (
    "# Order of the sketches on the website, top to bottom.\n"
    "# Move names up or down, then commit. New sketches are added at the top.\n"
)


def order_entries(index, previous):
    """Sketches in the order given by order.txt; ones not listed there (new uploads) come first, newest first.

    A line may hold a sketch's old or new name (from `previous`, the index before this run), so renaming a
    file in the release keeps its place."""
    newest_first = sorted(index, key=lambda k: index[k]["created"], reverse=True)
    lines = []
    if ORDER.exists():
        lines = [line.strip() for line in ORDER.read_text(encoding="utf-8").lstrip("\ufeff").splitlines()]
    placed, ordered = set(), []
    for line in lines:
        if not line or line.startswith("#"):
            continue
        wanted, match = line.casefold(), None
        for field in ("slug", "title", "name"):  # the file uses titles, but accept slugs and file names too
            match = next((k for k in newest_first if k not in placed and any(
                e and e[field].casefold() == wanted for e in (index[k], previous.get(k)))), None)
            if match:
                break
        if match:
            placed.add(match)
            ordered.append(match)
        else:
            print(f"::warning::order.txt: no sketch called {line!r}")
    return [index[k] for k in newest_first if k not in placed] + [index[k] for k in ordered]


def write_order(entries):
    titles = [e["title"].casefold() for e in entries]
    names = [e["title"] if titles.count(e["title"].casefold()) == 1 else e["slug"] for e in entries]
    ORDER.write_text(ORDER_HEADER + "".join(f"{n}\n" for n in names), encoding="utf-8")


SITE_TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#0b0b0f">
<link rel="icon" href="data:,">
<title>__TITLE__</title>
<style>
*{box-sizing:border-box}
html,body{margin:0;background:#0b0b0f;color:#eee;font-family:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
header{padding:28px 16px 8px;text-align:center}
h1{margin:0;font-size:28px;letter-spacing:1px}
header p{margin:6px 0 0;color:#999;font-size:14px}
/* Justified rows: each card keeps its picture's shape (--r = width/height) and grows in proportion to it,
   so every picture in a row has the same height and the row fills the width. */
main{--h:clamp(200px,28vw,320px);display:flex;flex-wrap:wrap;gap:6px;padding:10px;max-width:1400px;margin:0 auto}
.card{position:relative;display:block;min-width:0;flex-shrink:1;flex-basis:calc(var(--r) * var(--h));max-width:calc(var(--r) * var(--h) * 2);color:#fff;text-decoration:none;border-radius:10px;overflow:hidden;background:#16161d}
.card img{display:block;width:100%;height:auto;background:#fff}
.card span{position:absolute;left:0;right:0;bottom:0;padding:20px 10px 7px;font-size:13px;background:linear-gradient(transparent,rgba(0,0,0,.7));text-shadow:0 1px 2px #000;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.empty{width:100%;text-align:center;color:#999}
#viewer{position:fixed;inset:0;background:#000;display:none;flex-direction:column;z-index:1}
#viewer.open{display:flex}
#viewer figure{flex:1;margin:0;min-height:0;display:flex;align-items:center;justify-content:center;touch-action:pan-y pinch-zoom}
#viewer figure img{max-width:100%;max-height:100%;object-fit:contain;background:#fff}
#bar{display:flex;align-items:center;gap:10px;padding:10px 14px calc(10px + env(safe-area-inset-bottom))}
#name{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#name small{color:#999;margin-left:6px}
#bar a{color:#000;background:#fff;border-radius:20px;padding:8px 16px;text-decoration:none;font-weight:600;font-size:14px}
#bar a.close{background:#333;color:#fff}
</style>
</head>
<body>
<header><h1>__TITLE__</h1><p>Tap a picture to view it. Use Download to save it as a wallpaper.</p></header>
<main>
__CARDS__
</main>
<div id="viewer" aria-modal="true" role="dialog">
<figure><img id="big" alt=""></figure>
<div id="bar"><div id="name"></div><a id="save" download>Download</a><a class="close" href="#" id="close">Close</a></div>
</div>
<script>
var items = __ITEMS__;
var viewer = document.getElementById("viewer"), big = document.getElementById("big");
var nameEl = document.getElementById("name"), save = document.getElementById("save");
var current = -1;
function find(slug) { for (var i = 0; i < items.length; i++) if (items[i].slug === slug) return i; return -1; }
function show() {
  var i = find(decodeURIComponent(location.hash.slice(1)));
  current = i;
  if (i < 0) { viewer.classList.remove("open"); big.removeAttribute("src"); document.body.style.overflow = ""; return; }
  var it = items[i];
  big.src = it.thumb;
  var full = new Image();
  full.onload = function () { if (current === i) big.src = it.full; };
  full.src = it.full;
  big.alt = it.title;
  nameEl.textContent = it.title;
  var size = document.createElement("small");
  size.textContent = it.width + "\\u00d7" + it.height;
  nameEl.appendChild(size);
  save.href = it.full;
  save.setAttribute("download", it.title + ".png");
  viewer.classList.add("open");
  document.body.style.overflow = "hidden";
}
document.getElementById("close").addEventListener("click", function (e) {
  e.preventDefault();
  if (history.state && history.state.viewer) history.back();
  else { history.replaceState(null, "", location.pathname); show(); }
});
document.querySelectorAll(".card").forEach(function (a) {
  a.addEventListener("click", function (e) {
    e.preventDefault();
    history.pushState({ viewer: true }, "", a.getAttribute("href"));
    show();
  });
});
var startX = null, startY = 0;
viewer.addEventListener("touchstart", function (e) {
  startX = e.touches.length === 1 ? e.touches[0].clientX : null;
  startY = startX === null ? 0 : e.touches[0].clientY;
}, { passive: true });
viewer.addEventListener("touchend", function (e) {
  if (startX === null || current < 0 || (window.visualViewport && visualViewport.scale > 1.01)) return;
  var dx = e.changedTouches[0].clientX - startX, dy = e.changedTouches[0].clientY - startY;
  startX = null;
  if (Math.abs(dx) < 60 || Math.abs(dx) < Math.abs(dy) * 1.5) return;
  var next = current + (dx < 0 ? 1 : -1);
  if (next < 0 || next >= items.length) return;
  history.replaceState(history.state, "", "#" + encodeURIComponent(items[next].slug));
  show();
});
window.addEventListener("popstate", show);
show();
</script>
</body>
</html>
"""


def thumb_url(e):
    return f"thumbs/{e['slug']}.jpg?v={e['updated']}-{THUMB_SIDE}"


def write_site(entries):
    cards = []
    for e in entries:
        ratio = e["width"] / e["height"]
        # flex-grow is scaled up so a lone card still takes all the free space (grow factors under 1 don't).
        cards.append(
            f'<a class="card" href="#{e["slug"]}" style="--r:{ratio:.4f};flex-grow:{ratio * 100:.2f}">'
            f'<img src="{html.escape(thumb_url(e))}" width="{e["width"]}" height="{e["height"]}" loading="lazy" '
            f'alt="{html.escape(e["title"])}"><span>{html.escape(e["title"])}</span></a>'
        )
    items = [
        {
            "slug": e["slug"], "title": e["title"], "width": e["width"], "height": e["height"],
            "thumb": thumb_url(e), "full": f"previews/{e['slug']}.png?v={e['updated']}",
        }
        for e in entries
    ]
    SITE.write_text(
        SITE_TEMPLATE.replace("__TITLE__", html.escape(TITLE))
        .replace("__CARDS__", "\n".join(cards) or '<p class="empty">No sketches yet.</p>')
        .replace("__ITEMS__", json.dumps(items, ensure_ascii=False).replace("</", "<\\/"))
    )


def save_thumb(im, slug_):
    thumb = im.copy()
    thumb.thumbnail((THUMB_SIDE, THUMB_SIDE), Image.LANCZOS)
    thumb.save(THUMBS / f"{slug_}.jpg", quality=85)


def main():
    PREVIEWS.mkdir(exist_ok=True)
    THUMBS.mkdir(exist_ok=True)
    index = json.loads(INDEX.read_text()) if INDEX.exists() else {}
    previous = json.loads(json.dumps(index))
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
                save_thumb(im, name)
                path.unlink()
            except Exception as e:  # keep going; this file is retried on the next run
                print(f"::warning::Could not preview {asset['name']}: {e}")
                continue
            index[key] = {
                "name": asset["name"], "slug": name, "title": pathlib.Path(asset["name"]).stem,
                "updated": asset["updated_at"], "created": asset["created_at"], "width": width, "height": height,
            }
            print(f"previewed {asset['name']} ({width}×{height})")

    for e in index.values():  # remake thumbnails left over from an older THUMB_SIDE, using the stored preview
        preview, thumb = PREVIEWS / f"{e['slug']}.png", THUMBS / f"{e['slug']}.jpg"
        if not preview.exists():
            continue
        with Image.open(preview) as im:
            expected = min(THUMB_SIDE, max(im.size))
            if thumb.exists():
                with Image.open(thumb) as t:
                    if max(t.size) == expected:
                        continue
            save_thumb(im.convert("RGB"), e["slug"])
            print(f"remade thumbnail for {e['name']}")

    INDEX.write_text(json.dumps(index, indent=2, ensure_ascii=False) + "\n")
    entries = order_entries(index, previous)
    write_order(entries)
    write_readme(entries)
    write_site(entries)


if __name__ == "__main__":
    main()
