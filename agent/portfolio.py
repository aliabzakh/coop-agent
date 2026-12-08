"""Your portfolio, sent after every cover letter, at the best quality each hiring system takes.

Everything comes from one file, cover_letter.portfolio in targets.yaml (~/Desktop/Resume/portfolio/portfolio.tex):

  full   the PDF your editor builds from that .tex (build/portfolio.pdf or portfolio.pdf, whichever is newer),
         or one compiled here when the .tex was saved after the last build: your images exactly as they are.
  q97 .. s28   copies of that PDF with each image's colour re-encoded as JPEG at falling resolution and
         quality, its transparency (the plates' shadows) kept as a lossless mask: same layout, smaller file.

The ladder is rebuilt whenever that PDF changes, and a .tex or image saved after the last build is compiled
here first (the server checks every minute), so an edit to portfolio.tex or images/ reaches every size by itself. A cover letter upload gets the letter,
then the largest variant that keeps the two under that hiring system's cap (cover_letter.portfolio_caps_mb);
when not even the smallest fits, the letter goes alone.
"""
import hashlib
import json
import pathlib
import re
import shutil
import subprocess
import threading
import time

from .config import DATA, targets

OUT = DATA / "portfolio"
# (label, image scale, JPEG quality), best first. The plates are 300 dpi, so 0.5 is about 150 dpi on the page.
LADDER = [("q97", 1.0, 97), ("q92", 1.0, 92), ("q85", 1.0, 85), ("s75", 0.75, 82), ("s55", 0.55, 78),
          ("s40", 0.40, 72), ("s28", 0.28, 65)]   # s28: small code text only just readable
# Upload caps in MB (10^6 bytes) for a cover letter file, from each system's documentation where it has
# one; a site can set its own lower limit, and "default" covers every system not listed.
CAPS = {"ashby": 50, "lever": 10, "greenhouse": 10, "workday": 10, "smartrecruiters": 10,
        "workable": 5, "successfactors": 5, "icims": 2, "oracle": 1, "taleo": 1, "default": 5}
HEADROOM = 0.95          # stay a little under: some systems count a "MB" as 1,048,576 bytes, some as 10^6
RASTER = re.compile(r"[\w./-]+\.(?:png|jpe?g)\b", re.I)
_lock = threading.Lock()


def _cfg():
    return targets().get("cover_letter") or {}


def source():
    """The portfolio .tex (or .pdf) from targets.yaml, or None when it isn't set up or can't be read."""
    src = _cfg().get("portfolio")
    if not src:
        return None
    p = pathlib.Path(str(src)).expanduser()
    try:
        return p if p.is_file() else None
    except OSError:
        return None


def cap_mb(ats):
    caps = {**CAPS, **{str(k).lower(): float(v) for k, v in (_cfg().get("portfolio_caps_mb") or {}).items()}}
    return float(caps.get((ats or "").lower(), caps["default"]))


def _tectonic(src, outdir):
    outdir.mkdir(parents=True, exist_ok=True)
    cmd = (["tectonic", "-o", str(outdir), src.name] if shutil.which("tectonic") else
           ["latexmk", "-pdf", "-interaction=nonstopmode", "-halt-on-error", f"-outdir={outdir}", src.name])
    r = subprocess.run(cmd, cwd=src.parent, capture_output=True, text=True, timeout=600)
    pdf = outdir / f"{src.stem}.pdf"
    if r.returncode != 0 or not pdf.exists():
        raise RuntimeError("LaTeX failed:\n" + (r.stdout + r.stderr)[-1500:])
    return pdf


def _live(tex):
    """The .tex without its comments (a % that isn't \\%)."""
    return "\n".join(re.sub(r"(?<!\\)%.*", "", line) for line in tex.splitlines())


def _inputs(src):
    """The .tex and every image it uses: what the portfolio is made of."""
    files = [src]
    for m in RASTER.finditer(_live(src.read_text())):
        f = src.parent / m.group(0)
        if f.is_file():
            files.append(f)
    return files


def full_pdf():
    """The portfolio as your editor built it (the résumé's rule): the newer of build/<name>.pdf and
    <name>.pdf when it's at least as new as the .tex and its images; else compiled here; if that fails,
    the last build."""
    src = source()
    if not src:
        return None
    if src.suffix.lower() == ".pdf":
        return src
    newest = max(f.stat().st_mtime for f in _inputs(src))
    built = [x for x in (src.parent / "build" / f"{src.stem}.pdf", src.with_suffix(".pdf")) if x.is_file()]
    built = max(built, key=lambda x: x.stat().st_mtime) if built else None
    if built and built.stat().st_mtime >= newest:
        return built
    pdf = OUT / "full" / f"{src.stem}.pdf"
    if pdf.exists() and pdf.stat().st_mtime >= newest:
        return pdf
    try:
        return _tectonic(src, OUT / "full")
    except Exception as e:
        print("portfolio:", repr(e)[:300])
        return built


def _state():
    try:
        return json.loads((OUT / "variants.json").read_text())
    except Exception:
        return {}


def _image_refs(page):
    """(name, indirect ref) of each image on a page, named the way pypdf's page.images names them."""
    out = []

    def walk(res, prefix):
        xo = (res or {}).get("/XObject")
        for k, v in (xo.get_object().items() if xo else []):
            ob = v.get_object()
            if ob.get("/Subtype") == "/Image" and hasattr(v, "idnum"):
                out.append((prefix + k[1:], v))
            elif ob.get("/Subtype") == "/Form":
                walk(ob.get("/Resources"), prefix + k[1:] + "/")
    walk(page.get("/Resources"), "")
    return out


def _decode(full):
    """Every image in the PDF, decoded once (PNG-style streams are slow to unpack): {(page, name): PIL image}."""
    from pypdf import PdfReader
    out, by_ref = {}, {}
    for i, page in enumerate(PdfReader(str(full)).pages):
        for im in page.images:
            ref = im.indirect_reference
            k = (ref.idnum, ref.generation) if ref else None
            if k not in by_ref or k is None:
                by_ref[k] = im.image
                by_ref[k].load()
            out[(i, im.name.rsplit(".", 1)[0])] = by_ref[k]
    return out


def _shrink_pdf(full, dest, scale, quality, decoded):
    """A copy of the built PDF with each image's colour re-encoded as JPEG at this scale and quality.
    Its transparency (the plates' soft shadows) stays a separate lossless mask, so the page looks the
    same, just softer: layout, text and vector parts aren't touched."""
    import io
    import zlib
    from PIL import Image, ImageFile
    from pypdf import PdfWriter
    from pypdf.generic import NameObject, NumberObject
    w = PdfWriter(clone_from=str(full))
    done = set()
    for i, page in enumerate(w.pages):
        for name, ref in _image_refs(page):
            key = (ref.idnum, ref.generation)
            if key in done or (i, name) not in decoded:
                continue
            done.add(key)
            ob = ref.get_object()
            img = decoded[(i, name)]
            alpha = img.getchannel("A") if img.mode in ("RGBA", "LA") else None
            rgb = img.convert("RGB")
            if scale < 1:
                size = (max(1, round(img.width * scale)), max(1, round(img.height * scale)))
                rgb = rgb.resize(size, Image.LANCZOS)
                alpha = alpha.resize(size, Image.LANCZOS) if alpha is not None else None
            buf = io.BytesIO()
            ImageFile.MAXBLOCK = max(ImageFile.MAXBLOCK, rgb.width * rgb.height * 4)   # optimize=True on busy images
            rgb.save(buf, "JPEG", quality=quality, optimize=True, subsampling=0 if quality >= 85 else 2)
            ob._data = buf.getvalue()
            for k in ("/DecodeParms", "/Decode", "/Mask"):
                ob.pop(NameObject(k), None)
            ob[NameObject("/Filter")] = NameObject("/DCTDecode")
            ob[NameObject("/ColorSpace")] = NameObject("/DeviceRGB")
            ob[NameObject("/BitsPerComponent")] = NumberObject(8)
            ob[NameObject("/Width")], ob[NameObject("/Height")] = NumberObject(rgb.width), NumberObject(rgb.height)
            if "/SMask" in ob:
                sm = ob["/SMask"].get_object()
                if alpha is None:
                    del ob["/SMask"]
                else:
                    sm._data = zlib.compress(alpha.tobytes(), 9)
                    sm.pop(NameObject("/DecodeParms"), None)
                    sm[NameObject("/Filter")] = NameObject("/FlateDecode")
                    sm[NameObject("/ColorSpace")] = NameObject("/DeviceGray")
                    sm[NameObject("/BitsPerComponent")] = NumberObject(8)
                    sm[NameObject("/Width")], sm[NameObject("/Height")] = NumberObject(alpha.width), NumberObject(alpha.height)
    tmp = dest.with_suffix(".tmp")
    with open(tmp, "wb") as f:
        w.write(f)
    tmp.replace(dest)
    return dest


def build(force=False):
    """(Re)build every variant from the full portfolio when it changed (a new build of portfolio.tex, or
    the .tex or an image saved since). Returns {"sig", "full", "variants": [{"label", "path", "bytes"}]},
    best first. Cheap when nothing changed: safe to call often."""
    with _lock:
        full = full_pdf()
        if not full:
            return {}
        sig = hashlib.sha256(f"{full}:{full.stat().st_size}:{full.stat().st_mtime_ns}:{json.dumps(LADDER)}".encode()).hexdigest()[:16]
        st = _state()
        if not force and st.get("sig") == sig and all(pathlib.Path(v["path"]).exists() for v in st.get("variants", [])):
            return st
        final = OUT / "variants"
        shutil.rmtree(final, ignore_errors=True)
        final.mkdir(parents=True)
        variants = []
        decoded = _decode(full)
        for label, scale, quality in LADDER:
            dest = final / f"{full.stem}_{label}.pdf"
            try:
                _shrink_pdf(full, dest, scale, quality, decoded)
            except Exception as e:
                print(f"portfolio {label}:", repr(e)[:300])
                continue
            variants.append({"label": label, "path": str(dest), "bytes": dest.stat().st_size})
        st = {"sig": sig, "full": str(full), "built": int(time.time()), "variants": variants}
        OUT.mkdir(parents=True, exist_ok=True)
        (OUT / "variants.json").write_text(json.dumps(st, indent=1))
        return st


def variants():
    """Every size available now, best first: the full build, then the re-encoded ladder."""
    out = []
    full = full_pdf()
    if full:
        out.append({"label": "full", "path": str(full), "bytes": full.stat().st_size})
    try:
        out += [v for v in build().get("variants", []) if pathlib.Path(v["path"]).exists() and v["bytes"] < (out[0]["bytes"] if out else 1e18)]
    except Exception as e:
        print("portfolio variants:", repr(e)[:300])
    return out


def best(budget_bytes):
    """The best variant no bigger than budget_bytes, or None."""
    return next((v for v in variants() if v["bytes"] <= budget_bytes), None)


def watch(every=60):
    """Server thread: keep the ladder in step with portfolio.tex, so edits reach every size by themselves."""
    while True:
        try:
            build()
        except Exception as e:
            print("portfolio watch:", repr(e)[:300])
        time.sleep(every)


def with_letter(letter_pdf, ats=None):
    """What a cover letter upload sends on this hiring system: the letter, then the best portfolio that
    keeps the file under its cap, as one PDF (cover/with_portfolio_<label>.pdf, rebuilt when either side
    changes). The letter alone when there's no portfolio, nothing fits, or merging fails."""
    letter_pdf = pathlib.Path(letter_pdf)
    if not letter_pdf.exists() or not source():
        return letter_pdf
    limit = cap_mb(ats) * 1e6 * HEADROOM
    for v in variants():
        if letter_pdf.stat().st_size + v["bytes"] > limit:
            continue
        folio = pathlib.Path(v["path"])
        out = letter_pdf.parent / f"with_portfolio_{v['label']}.pdf"
        if not (out.exists() and out.stat().st_mtime >= max(letter_pdf.stat().st_mtime, folio.stat().st_mtime)):
            try:
                from pypdf import PdfWriter
                w = PdfWriter()
                w.append(str(letter_pdf))
                w.append(str(folio))
                tmp = out.with_suffix(".tmp")
                with open(tmp, "wb") as f:
                    w.write(f)
                tmp.replace(out)
            except Exception as e:
                print("portfolio merge:", repr(e)[:300])
                return letter_pdf
        if out.stat().st_size <= limit:
            return out
    return letter_pdf
