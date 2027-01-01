# Inkscape Gallery Viewer, by David Burghoff
# Copyright (c) 2023 David Burghoff <burghoff@utexas.edu>
# Prints written to [temp]/si_gv_output.txt

# Settings are passed as a urlsafe-base64 pickle in argv[1]
import tempfile, os, pickle, sys, base64

# Force Inkscape's own mingw DLLs (libopenblas, etc.) to load before numpy so a
# conflicting copy on PATH can't cause a fatal 0xc0000139. See autoexporter_script.
if sys.platform == "win32":
    import ctypes
    _bindir = os.path.dirname(sys.executable)
    if os.path.isdir(_bindir):
        try:
            os.add_dll_directory(_bindir)
        except (OSError, AttributeError):
            pass
        for _dll in ("libwinpthread-1.dll", "libgcc_s_seh-1.dll",
                     "libquadmath-0.dll", "libgfortran-5.dll", "libopenblas.dll"):
            try:
                ctypes.WinDLL(os.path.join(_bindir, _dll))
            except OSError:
                pass

if len(sys.argv) < 2:
    sys.exit("This Gallery Viewer launcher is out of date. Re-run the Gallery "
             "Viewer from Inkscape (Extensions > Scientific) to regenerate the .bat.")
input_options = pickle.loads(base64.urlsafe_b64decode(sys.argv[1]))

SI_GV_READY = os.environ.get("SI_GV_READY")

def signal_gui_ready():
    """Touch the ready-flag file so the launcher bat can close its loading window
    once the GUI is visible. Returns False so GLib.idle_add fires it only once."""
    if SI_GV_READY:
        try:
            open(SI_GV_READY, "w").close()
        except OSError:
            pass
    return False

bfn = input_options.inkscape_bfn
sys.path.extend([p for p in input_options.syspath if p not in sys.path])
bfn_dir = os.path.dirname(bfn)
if bfn_dir not in sys.path:
    sys.path.append(bfn_dir)
PORTNUMBER = input_options.portnum
# si_tmp is dependency-free and importable this early.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import si_tmp
sys.stdout = open(si_tmp.path("si_gv_output.txt"), "w",
                  encoding="utf-8", errors="replace")
sys.stderr = sys.stdout

import sys, subprocess, threading, time, chardet, socket
import random
import webbrowser, pathlib
from urllib import parse
import warnings
import re, io
from threading import Thread
import zipfile
import shutil
import hashlib
import builtins

import dhelpers as dh
import inkex
from autoexporter import ORIG_KEY
from autoexporter import DUP_KEY
from autoexporter import hash_file
from autoexporter import Exporter

WHILESLEEP = 0.25
IMAGE_WIDTH = 175
IMAGE_HEIGHT = IMAGE_WIDTH * 0.7
MAXATTEMPTS = 1

original_print = print


def mprint(*args, **kwargs):
    original_print(*args, **kwargs, flush=True)


builtins.print = mprint

try:
    import gi

    try:
        gi.require_version("Gtk", "3.0")
    except ValueError:  # Inkscape 1.5 has GTK 4 only
        gi.require_version("Gtk", "4.0")
    from gi.repository import Gtk, GLib, Pango

    guitype = "gtk"
    GTK4 = Gtk.get_major_version() == 4
except:
    try:
        import tkinter as tk
        from tkinter import filedialog

        guitype = "tkinter"
    except:
        guitype = "terminal"

current_script_directory = os.path.dirname(os.path.abspath(__file__))
sys.path += [os.path.join(current_script_directory, "packages")]

def file_uri_to_path(file_uri, path_class=pathlib.PurePath):
    # https://stackoverflow.com/questions/5977576/is-there-a-convenient-way-to-map-a-file-uri-to-os-path
    """
    This function returns a pathlib.PurePath object for the supplied file URI.

    :param str file_uri: The file URI ...
    :param class path_class: The type of path in the file_uri. By default it uses
        the system specific path pathlib.PurePath, to force a specific type of path
        pass pathlib.PureWindowsPath or pathlib.PurePosixPath
    :returns: the pathlib.PurePath object
    :rtype: pathlib.PurePath
    """
    windows_path = isinstance(path_class(), pathlib.PureWindowsPath)
    file_uri_parsed = parse.urlparse(file_uri)
    file_uri_path_unquoted = parse.unquote(file_uri_parsed.path)
    if windows_path and file_uri_path_unquoted.startswith("/"):
        result = path_class(file_uri_path_unquoted[1:])
    else:
        result = path_class(file_uri_path_unquoted)
    if result.is_absolute() == False:
        raise ValueError(
            "Invalid file uri {} : resulting path {} not absolute".format(
                file_uri, result
            )
        )
    return result

refreshapp = False

def trigger_refresh():
    global refreshapp
    refreshapp = True
    
def open_in_default_app(path):
    """Open a file with the system's default application (double-click semantics)"""
    if sys.platform == "win32":
        os.startfile(path)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


def show_in_file_browser(path):
    if not os.path.exists(path):
        raise FileNotFoundError(f"The path {path} does not exist.")

    # Resolve the absolute path
    path = os.path.abspath(path)

    if sys.platform.startswith("win"):
        import ctypes
        from ctypes import wintypes

        # Define necessary Windows types and constants
        LPCTSTR = wintypes.LPCWSTR
        # HWND = wintypes.HWND
        UINT = wintypes.UINT
        LPVOID = ctypes.c_void_p

        # Define the functions
        SHOpenFolderAndSelectItems = ctypes.windll.shell32.SHOpenFolderAndSelectItems
        ILCreateFromPathW = ctypes.windll.shell32.ILCreateFromPathW
        ILFree = ctypes.windll.shell32.ILFree

        # Create an ITEMIDLIST for the path
        ILCreateFromPathW.restype = LPVOID
        ILCreateFromPathW.argtypes = [LPCTSTR]
        pidl = ILCreateFromPathW(path)

        if not pidl:
            raise FileNotFoundError(f"Unable to get PIDL for path: {path}")

        # Open the folder and select the item
        SHOpenFolderAndSelectItems.restype = ctypes.HRESULT
        SHOpenFolderAndSelectItems.argtypes = [LPVOID, UINT, LPVOID, UINT]
        res = SHOpenFolderAndSelectItems(pidl, 0, None, 0)

        # Free the ITEMIDLIST
        ILFree.argtypes = [LPVOID]
        ILFree(pidl)

        if res != 0:
            raise OSError(f"Failed to open folder and select item. HRESULT: {res}")

    elif sys.platform == "darwin":  # macOS
        # Use AppleScript to bring Finder to the front
        script = f'''
        tell application "Finder"
            activate
            reveal POSIX file "{path}"
        end tell
        '''
        subprocess.run(['osascript', '-e', script])

    elif sys.platform.startswith("linux"):
        directory, file = os.path.split(path)
        # Open the directory and select the file using Nautilus or default file manager
        subprocess.Popen(['xdg-open', directory])

    else:
        raise OSError(f"Unsupported OS: {sys.platform}")

truepath = dict()
truepath_lock = threading.Lock();

app = None
app_lock = threading.Lock();
app_started = None  # when the server was launched
# The gallery should show what Inkscape shows, so SVGs are adjusted on their
# way to the browser wherever the two are known to differ. A length without
# a unit is invalid in CSS: Inkscape (and Chrome) take it as px, but Firefox
# drops the declaration and falls back on an attribute or the default size.
# One pattern per property, each starting with the property's name: a plain
# text search for that is far faster than testing an alternation at every
# byte of a file that is mostly embedded images.
UNITLESS_LENGTHS = [
    (prop, re.compile(rb"(" + prop + rb"\s*:\s*-?(?:\d+\.?\d*|\.\d+)(?:e-?\d+)?)\s*(?=[;\"'}])"))
    for prop in (b"font-size", b"letter-spacing", b"word-spacing", b"baseline-shift", b"inline-size")
]
NAME_BYTES = frozenset(b"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")


def svg_for_browser(data):
    """Adjust an SVG's bytes so that browsers draw it as Inkscape does"""
    for prop, pattern in UNITLESS_LENGTHS:
        if prop in data:
            def add_px(match, data=data):
                # Not the tail of a longer name, like -inkscape-font-size
                start = match.start()
                if start and data[start - 1] in NAME_BYTES:
                    return match.group(0)
                return match.group(1) + b"px"
            data = pattern.sub(add_px, data)
    return data


def Make_App():
    warnings.simplefilter("ignore", DeprecationWarning)
    # prevent warning that process is open
    from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
    import json, mimetypes

    class Handler(BaseHTTPRequestHandler):
        """Answers the gallery page's requests with the functions routed below"""
        # HTTP/1.1 enables keep-alive; HTTP/1.0 closes the socket after every
        # response, so each thumbnail request pays a fresh TCP handshake.
        protocol_version = "HTTP/1.1"
        routes = dict()

        @classmethod
        def route(cls, path):
            def register(func):
                cls.routes[path] = func
                return func
            return register

        def do_GET(self):
            url = parse.urlsplit(self.path)
            path = parse.unquote(url.path)
            args = {k: v[0] for k, v in parse.parse_qs(url.query).items()}
            if path.startswith("/images/"):
                args["folder"], _, args["path"] = path[len("/images/"):].partition("/")
                path = "/images/"
            out = self.routes[path](**args) if path in self.routes else None
            if out is None:
                self.send_error(404)
                return
            headers = {"Content-Type": "text/html; charset=utf-8"}
            if isinstance(out, dict):
                out = json.dumps(out)
                headers["Content-Type"] = "application/json"
            elif isinstance(out, pathlib.Path):  # a file to send
                headers["Content-Type"] = mimetypes.guess_type(out.name)[0] or "application/octet-stream"
                headers["Cache-Control"] = "public, max-age=43200"
                issvg = out.suffix.lower() == ".svg"
                out = out.read_bytes()
                if issvg:
                    out = svg_for_browser(out)
            if isinstance(out, str):
                out = out.encode("utf-8")
            headers["Content-Length"] = str(len(out))
            self.send_response(200)
            for key, val in headers.items():
                self.send_header(key, val)
            self.end_headers()
            self.wfile.write(out)

    global app, app_started
    app = ThreadingHTTPServer(("127.0.0.1", int(PORTNUMBER)), Handler, bind_and_activate=False)

    @Handler.route("/images/")
    def send_image(folder, path):
        with truepath_lock:
            tp = truepath.get(folder)
        # Only files directly inside a served folder
        if tp is None or os.path.basename(path) != path or not os.path.isfile(os.path.join(tp, path)):
            return None  # Sends a 404 response
        return pathlib.Path(os.path.abspath(tp), path)

    @Handler.route("/")
    def index():
        # The gallery page (without data, which will be fetched via AJAX)
        with open(os.path.join(current_script_directory, "gallery_viewer_template.html"), encoding="utf-8") as f:
            page = f.read()
        for key, val in [("image_width", IMAGE_WIDTH), ("image_height", IMAGE_HEIGHT), ("port | tojson", json.dumps(PORTNUMBER))]:
            page = page.replace("{{ " + key + " }}", str(val))
        return page


    def get_folder_key(folder):
        with truepath_lock:
            temp_dir_name = os.path.split(temp_dir)[-1]
            if folder not in truepath.values():
                key = temp_dir_name + "-dir" + str(random.randint(1, 100000))
                while key in truepath:
                    key = temp_dir_name + "-dir" + str(random.randint(1, 100000))
                truepath[key] = folder
            else:
                key = next(key for key, value in truepath.items() if value == folder)
        return key
    
    
    from functools import lru_cache
    @lru_cache(maxsize=None)
    def cached_url(path):
        folder, filename = os.path.split(path)
        return "/images/{}/{}".format(get_folder_key(folder), parse.quote(filename))

    @Handler.route("/gallery_data")
    def gallery_data():
        # Collect the gallery data to be sent dynamically
        gallery_data = []
        tic = time.time()
        for fp in processors:
            files_data = []
            for ii, f in enumerate(fp.files):
                if fp.files[ii].slidename not in [None,"Document"]:
                    label = fp.files[ii].slidename
                else:
                    pn = (
                            " ({0})".format(fp.files[ii].pagenum)
                            if fp.files[ii].pagenum is not None
                            else ""
                        )
                    label = os.path.split(f.name)[-1] + pn
    
                # Determine currenttype accurately
                base, ext = os.path.splitext(f.name)
                ext = ext.upper().strip('.')
                if fp.isdir:
                    currenttype = "Current"
                elif fp.files[ii].islinked:
                    currenttype = f"Linked {ext}"
                else:
                    currenttype = f"Embedded {ext}"
                
                file_url = cached_url(f.name)
                thumbnail_url = cached_url(fp.files[ii].thumbnail)
    
                embed_val = f.original_uri if f.original_present else (None if f.original is None else 'Missing: '+f.original)
    
                # Add file data
                files_data.append({
                    "file_url": file_url,
                    "thumbnail_url": thumbnail_url,
                    "file_uri": f.name_uri,
                    "label": label,
                    "currenttype": currenttype,
                    "embed": embed_val,
                })
            processing = not fp.run_on_fof_done or any(not t.done for t in fp.cthreads)
            gallery_data.append({
                "header": fp.header,
                "header_uri": (None if fp.isdir else pathlib.Path(fp.fof).as_uri()),
                "files": files_data,
                "processing": processing
            })
    
        # Return gallery data as JSON
        print(f'Done jsonifying in {time.time()-tic}')
        return dict(gallery_data=gallery_data)



    @Handler.route("/process")
    def process(param=None):
        svg_file = file_uri_to_path(param)
        if svg_file is not None:
            print("Opening " + str(svg_file))
            warnings.simplefilter("ignore", ResourceWarning) # prevent process open warning
            if str(svg_file).lower().endswith((".png", ".gif", ".jpg", ".jpeg")):
                # Rasters: Inkscape can't usefully open these; use the system
                # default viewer (same double-click semantics per platform)
                open_in_default_app(str(svg_file))
            elif str(svg_file).endswith(".emf") or str(svg_file).endswith(".wmf"):
                im = (_emfplus_bitmap(str(svg_file))
                      if str(svg_file).endswith(".emf") else None)
                if im is not None:
                    # Inkscape cannot open EMF+-only files at all (its
                    # importer reads only classic GDI records), so wrap the
                    # embedded bitmap losslessly in a temp SVG (same
                    # location/naming as the deembeds flow below) and open
                    # that instead.
                    import io
                    deembedsmade = False
                    while not (deembedsmade):
                        deembeds = os.path.join(temp_dir, "deembeds")
                        deembedsmade = os.path.exists(deembeds)
                        if not (deembedsmade):
                            os.mkdir(deembeds)
                    tsvg = os.path.join(
                        deembeds, "tmp_" + str(len(os.listdir(deembeds))) + ".svg"
                    )
                    buf = io.BytesIO()
                    im.save(buf, format="PNG")
                    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
                    w, h = im.size
                    note = (os.path.basename(str(svg_file))
                            .replace("&", "&amp;").replace("<", "&lt;")
                            + " is a bitmap in an EMF wrapper. This is its "
                              "embedded image (extracted losslessly).")
                    with open(tsvg, "w", encoding="utf-8") as f:
                        # The note sits above the page (negative y, outside
                        # the viewBox) so it is visible on the Inkscape
                        # canvas but excluded from any page export.
                        f.write(
                            '<svg xmlns="http://www.w3.org/2000/svg" '
                            'xmlns:xlink="http://www.w3.org/1999/xlink" '
                            'width="{0}" height="{1}" viewBox="0 0 {0} {1}">'
                            '<text x="0" y="-12" font-family="sans-serif" '
                            'font-size="14" fill="#808080">{3}</text>'
                            '<image width="{0}" height="{1}" '
                            'xlink:href="data:image/png;base64,{2}"/>'
                            '</svg>'.format(w, h, b64, note))
                    subprocess.Popen([bfn, tsvg])
                else:
                    subprocess.Popen([bfn, svg_file])
                return f"The parameter received is: {param}"

            with OpenWithEncoding(svg_file) as f:
                file_content = f.read()
                
                if DUP_KEY in file_content:
                    deembedsmade = False
                    while not (deembedsmade):
                        deembeds = os.path.join(temp_dir, "deembeds")
                        deembedsmade = os.path.exists(deembeds)
                        if not (deembedsmade):
                            os.mkdir(deembeds)

                    tsvg = os.path.join(
                        deembeds, "tmp_" + str(len(os.listdir(deembeds))) + ".svg"
                    )
                    svg = dh.svg_from_file(svg_file)

                    for d in svg.descendants2():
                        if (
                            isinstance(d, inkex.TextElement)
                            and d.text is not None
                            and DUP_KEY in d.text
                        ):
                            dupid = d.text[len(DUP_KEY + ": ") :]
                            dup = svg.getElementById(dupid)
                            if dup is not None:
                                dup.delete()
                            g = d.getparent()
                            d.delete()
                            if g is not None and len(g)==1:
                                g.set("display", None)  # office converts to att
                                g.cstyle["display"] = None
                                list(g)[0].set_id(dupid)
                                dh.ungroup(g)

                    dh.overwrite_svg(svg, tsvg)
                    subprocess.Popen([bfn, tsvg])
                else:
                    subprocess.Popen([bfn, svg_file])

        return f"The parameter received is: {param}"
    
    @Handler.route("/open_default")
    def open_default(param=None):
        the_file = file_uri_to_path(param)
        if the_file is not None:
            print("Opening in default app: " + str(the_file))
            warnings.simplefilter("ignore", ResourceWarning)
            open_in_default_app(str(the_file))
        return f"The parameter received is: {param}"

    @Handler.route("/show_file")
    def show_file(param=None):
        svg_file = file_uri_to_path(param)
        if svg_file is not None:
            print("Showing in file browser: " + str(svg_file))
            show_in_file_browser(str(svg_file))
        return f"The parameter received is: {param}"

    @Handler.route("/check_for_refresh")
    def check_for_refresh():
        global refreshapp, lastupdate, openedgallery
        openedgallery = True
        if refreshapp:
            refreshapp = False
            lastupdate = time.time()
        return dict(lastupdate=lastupdate)

    def serve():
        app.server_bind()
        app.server_activate()
        app.serve_forever()

    app.thread = Thread(target=serve)
    app.thread.start()
    app_started = time.monotonic()

def start_server():
    """Builds the app and starts serving, once; safe to call from any thread"""
    with app_lock:
        if app is None:
            Make_App()

temp_dir, temp_head = dh.shared_temp("gv")
temp_base = os.path.join(temp_dir,temp_head)

# Opens a file with unknown encoding, trying utf-8 first
# chardet can be slow
class OpenWithEncoding:
    def __init__(self, filename, mode="r"):
        self.filename = filename
        self.mode = mode
        self.file = None

    def __enter__(self):
        try:
            self.file = open(self.filename, self.mode, encoding="utf-8")
        except UnicodeDecodeError:
            with open(self.filename, "rb") as f:
                raw_data = f.read()
                result = chardet.detect(raw_data)
                encoding = result["encoding"]

            self.file = open(self.filename, self.mode, encoding=encoding)

        return self.file

    def __exit__(self, exc_type, exc_value, traceback):
        if self.file is not None:
            self.file.close()
        return False  # Don't suppress exceptions

def _emfplus_bitmap(fname):
    """If fname is an EMF+-only metafile (all content in GDI+ comment
    records, no classic GDI drawing records) whose content is embedded
    bitmap(s), return the largest bitmap as a PIL image; else None.

    PowerPoint produces such files when pasting GDI+ content as an
    Enhanced Metafile. Nothing else can thumbnail them: Inkscape's EMF
    importer fails to open them outright (it reads only GDI records),
    and PIL's GDI playback "succeeds" but draws nothing (all-white),
    because GDI skips the comment records. The original pixels are
    sitting in EmfPlusObject records, so just pull them out.

    Also returns the image when fname is not a metafile at all but a plain
    raster stored under an .emf name (some documents declare a PNG/JPEG part
    as image/x-emf). Inkscape picks its importer by extension, so it fails on
    those too; the caller wraps whatever comes back the same way."""
    import struct, io
    from PIL import Image

    try:
        with open(fname, "rb") as fh:
            data = fh.read()
        if len(data) < 88 or data[40:44] != b" EMF":
            # Not an EMF. If it's a raster that PIL recognizes, hand it back.
            try:
                img = Image.open(io.BytesIO(data))
                img.load()
                if img.mode not in ("RGB", "RGBA", "L", "LA", "P"):
                    img = img.convert("RGB")  # e.g. CMYK: not PNG-encodable
                return img
            except Exception:
                return None

        # Pass 1 over EMF records: bail if any classic GDI drawing record
        # exists (GDI renders those files fine already); collect the EMF+
        # payload carried in comment records (ident "EMF+").
        NONDRAWING = {1, 14, 70}  # HEADER, EOF, COMMENT
        payload = b""
        off = 0
        while off + 8 <= len(data):
            itype, size = struct.unpack_from("<II", data, off)
            if size < 8 or off + size > len(data):
                return None
            if itype not in NONDRAWING:
                return None
            if itype == 70 and size >= 16:
                datasize, ident = struct.unpack_from("<II", data, off + 8)
                if ident == 0x2B464D45:  # "EMF+"
                    payload += data[off + 16: off + 12 + datasize]
            if itype == 14:
                break
            off += size
        if not payload:
            return None

        # Pass 2 over EMF+ records: reassemble EmfPlusObject (0x4008)
        # image objects. Objects too big for one record are split across
        # records with the continue flag (0x8000); object id is the low
        # byte of flags, and continued chains start with a 4-byte
        # TotalObjectSize prefix that the plain form lacks (try both).
        objects, order = {}, []
        off = 0
        while off + 12 <= len(payload):
            rtype, flags, size = struct.unpack_from("<HHI", payload, off)
            if size < 12 or off + size > len(payload):
                break
            if rtype == 0x4008:
                objid = flags & 0xFF
                dat = payload[off + 12: off + size]
                if (flags & 0x8000) and objid in objects:
                    objects[objid] += dat
                else:
                    objects[objid] = dat
                    order.append(objid)
            off += size

        best = None
        for objid in order:
            dat = objects[objid]
            for skip in (0, 4):
                d = dat[skip:]
                if len(d) < 28:
                    continue
                version, imgtype = struct.unpack_from("<II", d, 0)
                if (version & 0xFFFF0000) != 0xDBC00000 or imgtype != 1:
                    continue  # not an EmfPlusImage bitmap
                w, h, stride, pixfmt, btype = struct.unpack_from(
                    "<iiiII", d, 8)
                bits = d[28:]
                try:
                    if btype == 1:  # compressed: a PNG/JPEG stream
                        im = Image.open(io.BytesIO(bits))
                        im.load()
                    else:  # raw pixels, GDI+ stores them BGR(A)-ordered
                        h = abs(h)
                        mode, rawmode = {
                            0x00021808: ("RGB", "BGR"),    # 24bppRGB
                            0x00022009: ("RGB", "BGRX"),   # 32bppRGB
                        }.get(pixfmt, ("RGBA", "BGRA"))    # 32bpp(P)ARGB
                        if w <= 0 or h <= 0 or len(bits) < stride * h:
                            break
                        im = Image.frombytes(mode, (w, h), bits[:stride * h],
                                             "raw", rawmode, stride)
                        if pixfmt == 0x000E200B:  # 32bppPARGB
                            # Alpha-premultiplied: un-premultiply (the
                            # exact inverse, rounding to nearest) so the
                            # PNG representation is straight-alpha.
                            try:
                                import numpy as np
                                arr = np.array(im, dtype=np.uint16)
                                a = arr[..., 3]
                                nz = a > 0
                                for c in range(3):
                                    ch = arr[..., c]
                                    ch[nz] = np.minimum(
                                        (ch[nz] * 255 + a[nz] // 2) // a[nz],
                                        255)
                                im = Image.fromarray(
                                    arr.astype("uint8"), "RGBA")
                            except ImportError:
                                pass
                    if best is None or im.size[0] * im.size[1] > \
                            best.size[0] * best.size[1]:
                        best = im
                except Exception:
                    pass
                break
        return best
    except Exception:
        return None


def _emfplus_png(fname):
    """_emfplus_bitmap saved losslessly to a temp PNG; its path, or None."""
    im = _emfplus_bitmap(fname)
    if im is None:
        return None
    try:
        pfile = os.path.join(temp_dir, "{}_emfplus_{}.png".format(
            temp_head,
            hashlib.sha1(os.path.abspath(fname).encode("utf-8")).hexdigest()[:12]))
        im.save(pfile)
        return pfile
    except Exception:
        return None


cthread_no = 0
cthread_lock = threading.Lock()
class ConversionThread(threading.Thread):
    # Converts an EMF/WMF to PNG to be used as a thumbnail
    def __init__(self, filein, parent_watcher, fileout):
        super().__init__()
        self.file = filein
        self.parent = parent_watcher  # Reference to the parent class instance
        self.done = False
        self.fileout = fileout
        
        global cthread_no
        with cthread_lock:
            self.no = cthread_no
            cthread_no += 1

    def run(self):
        fname = self.file.name

        # Read and hash the input file to check for duplicates
        with open(fname, "rb") as file:
            file_content = file.read()
            hashed = hashlib.sha256(file_content).hexdigest()


        # Check if the file has already been converted
        if hashed not in converted_files:
            print("Starting export of "+fname)

            # Generate a unique conversion path
            conv_path = os.path.join(temp_dir, f"{temp_head}_conv{self.no}.png")

            # Remove existing output file if it exists
            if os.path.exists(self.fileout):
                os.remove(self.fileout)
                
            try:
                from PIL import Image
                # EMF+-only metafiles must be special-cased: GDI playback
                # (what PIL's open below does) draws them as all-white
                # rather than failing, so thumbnail their embedded bitmap
                # (extracted losslessly to a temp PNG) instead.
                pfile = _emfplus_png(fname) if fname.endswith('.emf') else None
                with open(pfile or fname, "rb") as file:
                    with Image.open(file) as im:
                        width, height = im.size
                        new_width = 400
                        
                        if fname.endswith('.wmf'):
                            DEFAULT_DPI = 72
                            new_dpi = max(10,int(new_width / width * DEFAULT_DPI))
                            im.load(dpi=new_dpi)
                            width, height = im.size
                        
                        new_height = int((new_width / width) * height)
                        if 'info' in im.__dict__ and "dpi" in im.info and isinstance(im.info["dpi"],tuple) and len(im.info["dpi"]) == 2:
                            # print(im.info['dpi'])
                            new_height = int((new_width / width * im.info["dpi"][0]/im.info["dpi"][1]) * height)
                        resized_image = im.resize((new_width, new_height), Image.LANCZOS)
                        resized_image.save(conv_path)
                        print('PIL export of '+fname + ' originally '+str(width)+' x '+str(height))
            except Exception as e:
                print(f"Failed export: {e}")
                args = [
                    bfn,
                    "--export-area-drawing",
                    "--export-background",
                    "#ffffff",
                    "--export-background-opacity",
                    "1.0",
                    "--export-width",
                    "400",
                    "--export-filename",
                    conv_path,
                    fname,
                ]
                # Execute the conversion command. inkscape_cli uses the shell
                # pool when it can (EMF conversion is otherwise all startup);
                # a metafile that crashes Inkscape still ends in CalledProcessError
                print('Inkscape export of '+fname)
                try:
                    dh.inkscape_cli(args)
                except subprocess.CalledProcessError:
                    ws = os.path.join(dh.si_dir,'pngs','cannot_display.png')
                    shutil.copy(ws, conv_path)
                    
                if not os.path.exists(conv_path):
                    # Still no png, probably a blank file
                    ws = os.path.join(dh.si_dir,'pngs','white_square.png')
                    shutil.copy(ws, conv_path)

            # Move the converted file to the final destination
            shutil.move(conv_path, self.fileout)
            print("Finished export...")

            # Trigger a refresh and update the converted files dictionary
            converted_files[hashed] = self.fileout
        else:
            # If already converted, copy the existing file
            shutil.copy2(converted_files[hashed], self.fileout)
        if os.path.exists(self.fileout):
            self.file.thumbnail = self.fileout
            trigger_refresh()
        self.done = True

class DisplayedFile():
    """ Represents a single file we are displaying """
    def __init__(self,val):
        self.name = str(val); # actual file
        if self.name.endswith(".emf"):
            self.thumbnail = os.path.join(dh.si_dir,'pngs','converting_emf.svg')
        elif self.name.endswith(".wmf"):
            self.thumbnail = os.path.join(dh.si_dir,'pngs','converting_wmf.svg')
        else:
            self.thumbnail = self.name
        self.name_uri = pathlib.Path(self.name).as_uri()
        self.slidename = None
        self.islinked = False
        self.original = None
        self.original_uri = None
        self.original_present = False
        self.pagenum = None
        
    def __str__(self):
        return self.name
    
    def __lt__(self, other):
        if isinstance(other, DisplayedFile):
            return self.name < other.name
        return self.name < other  # Fallback for comparing with strings

# Embedded images are most of a typical file and take most of the time to
# parse, but have no say in where its pages are
EMBEDDED_DATA = re.compile(r"""(data:[^"')<,]*;base64,)[^"')<]*""")
ROOT_TAG = re.compile(r"""<(?:svg:)?svg\b(?:[^>"']|"[^"]*"|'[^']*')*>""")


def with_root_size(contents, svg):
    """ An SVG's text with the width, height and viewBox of svg, a parsed
    copy of it: all that differs between the pages of a document """
    def resize(match):
        tag = match.group(0)
        for name in ("width", "height", "viewBox"):
            tag = re.sub(r"""(?<![\w:.-])%s\s*=\s*("[^"]*"|'[^']*')""" % name, "", tag, count=1)
        end = re.match(r"<[\w:]+", tag).end()
        return (tag[:end] + ' width="%s" height="%s" viewBox="%s"'
                % (svg.get("width"), svg.get("height"), svg.get("viewBox")) + tag[end:])
    return ROOT_TAG.sub(resize, contents, count=1)


wthread_no = 0
wthread_lock = threading.Lock()
class Processor(threading.Thread):
    """ Creates a gallery for a single selection, either a file or folder """
    def __init__(self, file_or_folder, opened=True):
        threading.Thread.__init__(self)
        self.fof = file_or_folder
        self.isdir = not os.path.isfile(self.fof)
        
        self.open_at_load = opened
        self.run_on_fof_done = False
        
        self.files = []
        self.header = self.fof
        self.cthreads = []  # conversion threads
        self.rerun_lock = threading.Lock()
        self.rerun_pending = False
        
        global wthread_no
        with wthread_lock:
            self.no = wthread_no
            wthread_no += 1
        
    def rerun(self):
        """Rebuild after a file change. The watcher calls this once per
        changed file, each from its own timer thread, and rebuilds share
        self.files: run one at a time, folding a burst into one more."""
        self.rerun_pending = True
        while self.rerun_pending and self.rerun_lock.acquire(blocking=False):
            try:
                self.rerun_pending = False
                self.run_on_fof()
            finally:
                self.rerun_lock.release()

    def create_fcn(self,path):
        print(f"Created: {path}")
        self.rerun()
    def mod_fcn(self,path):
        print(f"Modified: {path}")
        self.rerun()
    def delete_fcn(self,path):
        print(f"Deleted: {path}")
        if self.isdir:  # a deleted document keeps its last gallery
            self.rerun()

    def run_on_file(self, contents):
        # Unzip the ppt file to the temp directory, allowing for multiple
        # attempts in case the file was not originally found (which can 
        # happen in cloud drives)
        if self.fof.endswith(".pptx") or self.fof.endswith(".pptm"):
            ftype = "ppt"
        elif self.fof.endswith(".one"):
            ftype = "onenote"
        else:
            ftype = "word"

        print(f'Unzipping {self.fof}')
        if ftype == "onenote":
            media_dir = os.path.join(contents, ftype)
            os.mkdir(media_dir)
            from office import get_images_onenote
            get_images_onenote(self.fof,media_dir)
        else:
            from office import Unzipped_Office
            media_dir = os.path.join(contents, ftype, "media")
            attempts = 0
            max_attempts = 3
            while attempts < max_attempts:
                try:
                    uzo = Unzipped_Office(self.fof,contents)
                    break  # Exit the loop if successful
                except zipfile.BadZipFile:
                    attempts += 1
                    if attempts == max_attempts:
                        self.run_on_fof_done = True
                        print(f'Could not unzip {self.fof} after {max_attempts} attempts.')
                        return
                    else:
                        print(f'Attempt {attempts} to unzip {self.fof} failed. Retrying...')
        self.files = []
        if os.path.exists(media_dir):
            self.files += Processor.get_svgs(media_dir)
        trigger_refresh()
            
        if ftype in ['ppt','word']:
            tidx = uzo.get_target_index()
            
            # Flatten and sort
            sorted_items = sorted(
                [(abs_path, slide_name, mode) for abs_path, slides in tidx.items() for slide_name, mode in slides],
                key=lambda x: (
                    re.match(r'^(.*?)[\s_]?(\d+)?$', x[1]).group(1).strip().lower(),  # word portion
                    int(re.match(r'^(.*?)[\s_]?(\d+)?$', x[1]).group(2)) if re.match(r'^(.*?)[\s_]?(\d+)?$', x[1]).group(2) else float('inf'),  # numeric portion, inf if absent
                    os.path.basename(x[0]).lower(),  # filename
                    x[2] == "embed"  # embed comes after link
                )
            )
            
            self.files = []
            for abs_path, slide_name, mode in sorted_items:
                if should_display(abs_path):
                    f = DisplayedFile(abs_path)
                    f.slidename = slide_name
                    f.islinked = (mode == "link")
                    self.files.append(f)
        trigger_refresh()

        subfiles = None
        for ii, fv in enumerate(self.files):
            ev = False
            orig_file = None
            if fv.name.endswith(".svg") and os.path.exists(fv.name):
                with OpenWithEncoding(fv.name) as f:
                    file_content = f.read()
                    if ORIG_KEY in file_content:
                        key = ORIG_KEY + r":\s*(.+?)<"
                        match = re.search(key, file_content)
                        if match:
                            orig_file = match.group(1)
                            orig_hash = None
                            if (
                                ", hash: " in orig_file
                            ):  # introduced hashing later than ORIG_KEY
                                orig_file, orig_hash = orig_file.split(
                                    ", hash: "
                                )
                                
                            found = dh.si_config.find_missing_links(orig_file)
                            if found:
                                ev = found
                            
                            # else:
                            #     # Check subdirectories of the file's location in case it was moved

                            #     def list_all_files(directory):
                            #         for dirpath, dirs, files in os.walk(
                            #             directory
                            #         ):
                            #             for filename in files:
                            #                 yield os.path.join(
                            #                     dirpath, filename
                            #                 )

                            #     fndir = os.path.split(self.fof)[0]
                            #     subfiles = (
                            #         list(list_all_files(fndir))
                            #         if subfiles is None
                            #         else subfiles
                            #     )

                            #     for tryfile in subfiles:
                            #         if os.path.split(orig_file)[
                            #             -1
                            #         ] == os.path.split(tryfile)[-1] and (
                            #             orig_hash is None
                            #             or hash_file(tryfile) == orig_hash
                            #         ):
                            #             ev = os.path.abspath(tryfile)
                            #             break

            if ev and orig_file is not None:
                self.files[ii].original=ev
                self.files[ii].original_uri = pathlib.Path(ev).as_uri()
                self.files[ii].original_present = True
            elif orig_file is not None:
                self.files[ii].original=orig_file
        
    def run_on_folder(self):
        self.files = Processor.get_svgs(self.fof)
        trigger_refresh()

        ii = 0
        while ii < len(self.files):
            fn = self.files[ii].name
            svg_pgs = []
        
            # Check if the file is an SVG file
            if fn.endswith(".svg"):
                with OpenWithEncoding(fn) as f:
                    try:
                        contents = f.read()
                    except OSError:
                        raise(f'Could not open {fn}')
                    if re.search(r"<\s*(inkscape:page|view|svg:view)\b[\s\S]*?>", contents):
                        svg = inkex.load_svg(io.BytesIO(
                            EMBEDDED_DATA.sub(r"\1", contents).encode(f.encoding))).getroot()
                        if Exporter.add_viewbox_page(svg, False):  # a viewbox no page matches becomes page 0
                            # ...unless nothing is drawn in it (control-point
                            # boxes are an upper bound, so this never hides content)
                            vbb = dh.bbox(svg.cdocsize.effvb)
                            if not any(
                                dh.bbox(bb).intersect(vbb)
                                for eid, bb in dh.BB2(svg, roughpath=True).items()
                                if dh.isdrawn(svg.getElementById(eid))
                            ):
                                svg.cdocsize.pgs[-1].delete()
                                svg.cdocsize = None
                        pgs = svg.cdocsize.pgs
                        pnames = [pg.get("inkscape:label") or str(i + 1) for i, pg in enumerate(pgs)]  # as the Autoexporter names them
                        order = sorted(range(len(pgs)), key=lambda i: pnames[i] != "0")  # the viewbox page first
                        pgs, pnames = [pgs[i] for i in order], [pnames[i] for i in order]
                        haspgs = inkex.installed_haspages
                        # If the file has multiple pages, split it
                        if haspgs and len(pgs) > 0:
                            vbs = [svg.cdocsize.pxtouu(pg.bbpx) for pg in pgs]
                            for vb in vbs:
                                svg.set_viewbox(vb)
                                tnsvg = os.path.join(self.tndir, str(self.numtns) + ".svg")
                                self.numtns += 1
                                with open(tnsvg, "w", encoding=f.encoding, newline="") as tn:
                                    tn.write(with_root_size(contents, svg))
                                svg_pgs.append(tnsvg)
        
            # If thumbnails were created (multiple pages), update files and thumbnails lists
            if len(svg_pgs) > 0:
                nfiles = [DisplayedFile(fn) for t in svg_pgs]
                for i, n in enumerate(nfiles):
                    n.thumbnail = svg_pgs[i]
                    n.pagenum = pnames[i]
                self.files[ii:ii + 1] = nfiles
                trigger_refresh()
                ii += len(nfiles)
            else:
                ii += 1

    @staticmethod
    def get_svgs(dirin):
        svg_filenames = []
        listing = os.listdir(dirin)
        names = {file.lower() for file in listing}
        for file in listing:
            if should_display(file) and not plain_beside_original(file, names):
                svg_filenames.append(DisplayedFile(os.path.join(dirin, file)))
        svg_filenames.sort()
        return svg_filenames

    def run_on_fof(self):
        print("Running on file: " + self.fof)
        
        # Bump container number each rerun, because browsers can improperly 
        # cache old images
        old_no = self.no
        global wthread_no
        with wthread_lock:
            self.no = wthread_no
            wthread_no += 1
        old_contents = os.path.join(temp_dir, f"{temp_head}_cont{old_no}")
        if os.path.isdir(old_contents):
            for name in os.listdir(old_contents):
                if name == "thumbnails":
                    continue  # keep cached converted thumbnails
                p = os.path.join(old_contents, name)
                try:
                    if os.path.isdir(p):
                        shutil.rmtree(p)
                    else:
                        os.remove(p)
                except (PermissionError, FileNotFoundError):
                    # Could be in use by a still-running ConversionThread
                    pass
        self.cthreads = []

        contents = os.path.join(
            temp_dir, f"{temp_head}_cont{self.no}"
        )
        if not (os.path.exists(contents)):
            os.mkdir(contents)

        self.tndir = os.path.join(contents, "thumbnails")
        if not os.path.exists(self.tndir):
            os.makedirs(self.tndir)
        self.numtns = len(os.listdir(self.tndir))

        if not self.isdir:
            self.run_on_file(contents)
        else:
            self.run_on_folder()
        
        for ii, f in enumerate(self.files):
            if f.islinked and f.thumbnail.endswith(".svg") and not os.path.exists(self.files[ii].name):
                mfile = dh.si_config.find_missing_links(f.thumbnail)
                if mfile:
                    f.thumbnail = mfile
                else:
                    f.thumbnail = os.path.join(dh.si_dir,'pngs','missing_svg.svg')
                
        self.convert_emfs() # start ConversionThreads
        self.run_on_fof_done = True
        trigger_refresh()

    def convert_emfs(self):
        for ii, f in enumerate(self.files):
            if f.name.endswith(".emf") or f.name.endswith(".wmf"):
                tnpng = os.path.join(self.tndir, str(self.numtns) + ".png")
                self.numtns += 1
                thread = ConversionThread(f, self, tnpng)
                self.cthreads.append(thread)
                thread.start()                

    def run(self):
        start_server()  # already running if the GUI started it early
        global openedgallery
        with app_lock:
            if not (openedgallery):
                # Wait until the server answers, and until a gallery page
                # from an earlier run has had a second to check in
                for _ in range(100):
                    try:
                        socket.create_connection(("127.0.0.1", PORTNUMBER), timeout=0.05).close()
                        break
                    except OSError:
                        time.sleep(0.05)
                time.sleep(max(0.0, 1 - (time.monotonic() - app_started)))
                if not (openedgallery):
                    webbrowser.open("http://localhost:{}".format(str(PORTNUMBER)))
                    openedgallery = True
        self.run_on_fof()
        watcher.add_watch(self)

def should_display(file):
    """ Criteron for whether a file should be displayed in the gallery """
    valid_exts = ['svg','emf','wmf','png','gif','jpg','jpeg']
    return any(file.lower().endswith('.'+ext) for ext in valid_exts)


def plain_beside_original(file, names):
    """ Whether a file is an Autoexporter plain SVG (X_plain.svg, or
    X_page_N_plain.svg for a page) whose source X.svg is among names, the
    lowercased contents of its folder: the source is displayed instead """
    plain = re.fullmatch(r"(.*)_plain(?: \(\d+\))?\.svg", file, re.IGNORECASE)
    if not plain:
        return False
    parts = plain.group(1).lower().split("_page_")
    return any("_page_".join(parts[:i]) + ".svg" in names
               for i in range(1, len(parts) + 1))


warnings.filterwarnings(
    "ignore", message="Failed to import fsevents. Fall back to kqueue"
)
mydir = os.path.dirname(os.path.abspath(__file__))
packages = os.path.join(mydir, "packages")
if packages not in sys.path:
    sys.path.append(packages)
from watchdog.observers.polling import PollingObserver
from watchdog.events import FileSystemEventHandler
from collections import defaultdict
class Watcher(FileSystemEventHandler):
    def __init__(self):
        super().__init__()
        self.observer = PollingObserver(timeout=0.5)
        self.dir_processors = defaultdict(list)  # dirpath -> list of Processor
        self.dir_refs = defaultdict(int)       # dirpath -> number of watchers
        self.dir_watches = {}                  # dirpath -> Watch object
        self.debounce_timers = {}              # (watcher, path) -> timer
        self.file_mod_times = {}               # full file path -> last mtime
        self.observer.start()

    def add_watch(self, fp):
        path = os.path.abspath(fp.fof)
        dir_path = path if fp.isdir else os.path.dirname(path)

        # Initialize mod times since watchdog sometimes does modifier events
        # that don't seem to be real
        if fp.isdir:
            cfiles = [os.path.join(fp.fof, f) for f in os.listdir(fp.fof)]
        else:
            cfiles = [fp.fof]
        for f in cfiles:
            if os.path.isfile(f) and self.is_target_file(f,fp):
                mtime = self.get_mod_time(f)
                if mtime:
                    self.file_mod_times[os.path.abspath(f)] = mtime

        if self.dir_refs[dir_path] == 0:
            watch = self.observer.schedule(self, dir_path, recursive=False)
            self.dir_watches[dir_path] = watch
            print(f"Scheduled observer for {dir_path}")

        self.dir_processors[dir_path].append(fp)
        self.dir_refs[dir_path] += 1

    def remove_watch(self, fp):
        path = os.path.abspath(fp.fof)
        dir_path = path if fp.isdir else os.path.dirname(path)

        if fp in self.dir_processors[dir_path]:
            self.dir_processors[dir_path].remove(fp)
            self.dir_refs[dir_path] -= 1

        if self.dir_refs[dir_path] <= 0:
            print(f"Unscheduling observer for {dir_path}")
            watch = self.dir_watches.pop(dir_path, None)
            if watch:
                self.observer.unschedule(watch)
            self.dir_processors.pop(dir_path, None)
            self.dir_refs.pop(dir_path, None)

    def stop(self):
        self.observer.stop()
        self.observer.join()

    @staticmethod
    def get_mod_time(path):
        try:
            return os.path.getmtime(path)
        except FileNotFoundError:
            return None

    def is_target_file(self, file_path, watcher):
        file_name = os.path.basename(file_path)
        if not watcher.isdir:
            return os.path.abspath(file_path) == os.path.abspath(watcher.fof)
        return should_display(file_name)

    def handle_event(self, event):
        if event.is_directory:
            return
        file_path = os.path.abspath(event.src_path)
        dir_path = os.path.dirname(file_path)
        for watcher in self.dir_processors.get(dir_path, []):
            if not self.is_target_file(file_path, watcher):
                continue
            key = (watcher, file_path)
            if key in self.debounce_timers:
                self.debounce_timers[key].cancel()
    
            # Debounce based on observed mtime, not event_type
            self.debounce_timers[key] = threading.Timer(
                1.0, self.debounce, [watcher, file_path]
            )
            self.debounce_timers[key].start()
    
    def debounce(self, watcher, file_path):
        file_path = os.path.abspath(file_path)
        old_mod_time = self.file_mod_times.get(file_path)
        new_mod_time = self.get_mod_time(file_path)
    
        # Deleted: was tracked before, now missing
        if new_mod_time is None:
            if old_mod_time is not None:
                if watcher.delete_fcn:
                    watcher.delete_fcn(file_path)
                self.file_mod_times.pop(file_path, None)
            return
    
        # From here, new_mod_time is numeric
        if old_mod_time is None:
            # Created: not seen before, now exists
            if watcher.create_fcn:
                watcher.create_fcn(file_path)
            self.file_mod_times[file_path] = new_mod_time
        elif new_mod_time != old_mod_time:
            # Modified: existed and mtime changed
            if watcher.mod_fcn:
                watcher.mod_fcn(file_path)
            self.file_mod_times[file_path] = new_mod_time
        else:
            # No change in mtime, do nothing
            return

    def on_created(self, event):
        self.handle_event(event)

    def on_deleted(self, event):
        self.handle_event(event)

    def on_modified(self, event):
        self.handle_event(event)
        
    def on_moved(self, event):
        class _E:  # Local event wrapper (same as AE)
            def __init__(self, p, etype):
                self.is_directory = False
                self.src_path = p
                self.event_type = etype  # kept for debugging, not used in debounce
    
        # Logical delete of old path + create of new path, both through debounce
        self.handle_event(_E(event.src_path,  "deleted"))
        self.handle_event(_E(event.dest_path, "created"))

        
watcher = Watcher()

converted_files = dict()
lastupdate = time.time()
processors = []
openedgallery = False

def process_selection(file, opened=True):
    if os.path.isdir(file) and os.path.isfile(os.path.join(file, "Gallery.cfg")):
        with open(os.path.join(file, "Gallery.cfg"), "r") as f:
            lines = f.readlines()
            lines = [line.strip() for line in lines]
            for ii, ln in enumerate(lines):
                process_selection(os.path.join(file, ln), True)
            return

    for fp in processors:
        if file == fp.fof:
            processors.remove(fp)
            watcher.remove_watch(fp)
    print("About to start")
    fp = Processor(file, opened=opened)
    fp.win = win
    processors.append(fp)
    fp.start()

def remove_selection(file):
    """Undo process_selection for one location"""
    if os.path.isdir(file) and os.path.isfile(os.path.join(file, "Gallery.cfg")):
        with open(os.path.join(file, "Gallery.cfg"), "r") as f:
            for ln in f.readlines():
                remove_selection(os.path.join(file, ln.strip()))
        return
    for fp in [fp for fp in processors if fp.fof == file]:
        processors.remove(fp)
        watcher.remove_watch(fp)
    trigger_refresh()  # so the gallery page drops the removed group

def quitnow():
    if app is not None and app.thread.is_alive():
        app.shutdown()  # stop serving


    # remove temp files
    tmps = []
    for t in os.listdir(temp_dir):
        tmp = os.path.join(temp_dir, t)
        try:
            one_day_ago = time.time() - 24 * 60 * 60
            if os.path.getmtime(tmp) < one_day_ago:
                tmps.append(tmp)
        except FileNotFoundError:  # already deleted
            pass
        if tmp.startswith(temp_base):
            tmps.append(tmp)
    
    for tmp in tmps:
        if os.path.exists(tmp):
            deleted = False
            nattempts = 0
            while not deleted and nattempts < MAXATTEMPTS:
                try:
                    if os.path.isdir(tmp):
                        shutil.rmtree(tmp)
                    else:
                        os.remove(tmp)
                    deleted = True
                except PermissionError:
                    time.sleep(1)
                    nattempts += 1

    for fp in processors:
        watcher.remove_watch(fp)
        
    watcher.stop()

    pid = os.getpid()
    import signal

    os.kill(pid, signal.SIGINT)  # or signal.SIGTERM

if guitype == "gtk":
    class GalleryViewerServer(Gtk.Window):
        def __init__(self):
            Gtk.Window.__init__(self, title="Gallery Viewer")
            self.set_default_size(
                400, -1
            )  # set width to 400 pixels, height can be automatic
            if not GTK4:
                self.set_position(Gtk.WindowPosition.CENTER)

            self.containing_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            self.containing_box.set_valign(Gtk.Align.CENTER)
            self.containing_box.set_margin_top(20)
            self.containing_box.set_margin_bottom(20)

            self.file_button = Gtk.Button(label="View contents of files (.pptx, .docx, .one)")
            self.file_button.connect("clicked", self.on_file_button_clicked)
            self.folder_button = Gtk.Button(label="View contents of folders")
            self.folder_button.connect("clicked", self.on_folder_button_clicked)
            self.clear_button = Gtk.Button(label="Clear selections")
            self.clear_button.connect("clicked", self.clear_clicked)
            self.gallery_button = Gtk.Button(label="Display gallery")
            self.gallery_button.connect("clicked", self.gallery_button_clicked)
            self.exit_button = Gtk.Button(label="Exit")
            self.exit_button.connect("clicked", self.on_button_clicked)

            # Create a list store to hold the file information
            self.liststore = Gtk.ListStore(str, str)
            self.treeview = Gtk.TreeView(model=self.liststore)
            renderer_text = Gtk.CellRendererText()
            column_text = Gtk.TreeViewColumn("Name", renderer_text, text=0)
            self.treeview.append_column(column_text)
            renderer_text = Gtk.CellRendererText()
            if GTK4:
                renderer_text.set_property("ypad", 3)  # GTK 3's row height
            # Shorten long paths so the remove button stays in view
            renderer_text.set_property("ellipsize", Pango.EllipsizeMode.MIDDLE)
            column_text = Gtk.TreeViewColumn("Location", renderer_text, text=1)
            column_text.set_expand(True)
            self.treeview.append_column(column_text)
            # A remove button for each row
            renderer_remove = Gtk.CellRendererPixbuf()
            renderer_remove.set_property("icon-name", "window-close-symbolic")
            self.remove_column = Gtk.TreeViewColumn("", renderer_remove)
            self.treeview.append_column(self.remove_column)
            if GTK4:
                # Capture phase: the tree's own click gestures claim the press
                click = Gtk.GestureClick()
                click.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
                click.connect("pressed", lambda g, n, x, y: self.remove_row_at(
                    *self.treeview.convert_widget_to_bin_window_coords(int(x), int(y))))
                self.treeview.add_controller(click)
                self.remove_click = click
            else:
                self.treeview.connect("button-release-event", lambda w, ev:
                                      self.remove_row_at(int(ev.x), int(ev.y)))
            self.scrolled_window_files = Gtk.ScrolledWindow()
            self.scrolled_window_files.set_policy(
                Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC
            )
            self.scrolled_window_files.set_size_request(600, 200)
            self.scrolled_window_files.set_vexpand(True)
            if GTK4:
                self.scrolled_window_files.set_child(self.treeview)
            else:
                self.scrolled_window_files.add(self.treeview)

            self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
            if GTK4:
                for wdg in [self.scrolled_window_files, self.file_button,
                            self.folder_button, self.clear_button,
                            self.gallery_button, self.exit_button]:
                    self.box.append(wdg)
                self.set_child(self.box)
                return
            # self.box.pack_start(self.containing_box, True, True, 0)
            self.box.pack_start(self.scrolled_window_files, True, True, 0)
            self.box.pack_start(self.file_button, False, False, 0)
            self.box.pack_start(self.folder_button, False, False, 0)
            self.box.pack_start(self.clear_button, False, False, 0)
            self.box.pack_start(self.gallery_button, False, False, 0)
            self.box.pack_start(self.exit_button, False, False, 0)
            self.add(self.box)

        def print_text(self, text):
            buffer = self.selected_file_label.get_buffer()
            start, end = buffer.get_bounds()
            if buffer.get_text(start, end, False) == "No file selected.":
                buffer.set_text("")
            buffer.insert(buffer.get_end_iter(), text + "\n")
            end_iter = buffer.get_end_iter()
            buffer.move_mark(buffer.get_insert(), end_iter)
            self.selected_file_label.scroll_to_mark(
                buffer.get_insert(), 0, True, 0, 0
            )

        def on_button_clicked(self, widget):
            self.close()

        def run_chooser(self, native):
            """Shows a file chooser and returns the chosen paths"""
            if not GTK4:
                if native.run() == Gtk.ResponseType.ACCEPT:
                    return native.get_filenames()
                return []
            # GTK 4 has no run(), so wait for the response in a loop of our own
            chosen = []
            loop = GLib.MainLoop()

            def responded(_, response):
                if response == Gtk.ResponseType.ACCEPT:
                    files = native.get_files()
                    for ii in range(files.get_n_items()):
                        chosen.append(files.get_item(ii).get_path())
                loop.quit()

            native.set_modal(True)
            native.connect("response", responded)
            native.show()
            loop.run()
            return chosen

        def on_file_button_clicked(self, widget):
            native = Gtk.FileChooserNative.new(
                "Please choose one or more files", self, Gtk.FileChooserAction.OPEN, None, None
            )
            native.set_select_multiple(True)
            filter_ppt = Gtk.FileFilter()
            filter_ppt.set_name("Office files")
            filter_ppt.add_pattern("*.docx")
            filter_ppt.add_pattern("*.pptx")
            filter_ppt.add_pattern("*.pptm")
            filter_ppt.add_pattern("*.one")
            native.add_filter(filter_ppt)
            selected_files = self.run_chooser(native)
            if selected_files:
                for selected_file in selected_files:
                    file_name = os.path.basename(selected_file)
                    file_dir = os.path.dirname(selected_file)
                    self.liststore.append([file_name, file_dir])
                    process_selection(selected_file)
            native.destroy()

        def on_folder_button_clicked(self, widget):
            native = Gtk.FileChooserNative.new(
                "Please choose one or more directories",
                self,
                Gtk.FileChooserAction.SELECT_FOLDER,
                None,
                None,
            )
            native.set_select_multiple(True)
            selected_files = self.run_chooser(native)
            if selected_files:
                for selected_file in selected_files:
                    file_name = os.path.basename(selected_file)
                    file_dir = os.path.dirname(selected_file)
                    self.liststore.append([file_name, file_dir])
                    process_selection(selected_file)
                    
                    if os.path.exists(selected_file):
                        for fnm in sorted(os.listdir(selected_file), key=str.lower):
                            if fnm.endswith('.docx') or fnm.endswith('.pptx') or fnm.endswith('.one'):
                                if not fnm.startswith('~$'): # temp files
                                    file_name = fnm
                                    file_dir = selected_file
                                    self.liststore.append([file_name, file_dir])
                                    process_selection(os.path.join(file_dir,file_name))
            native.destroy()

        def gallery_button_clicked(self, widget):
            webbrowser.open("http://localhost:{}".format(str(PORTNUMBER)))

        def remove_row_at(self, x, y):
            """Remove the row whose remove button is at (x, y), if any"""
            hit = self.treeview.get_path_at_pos(x, y)
            if hit and hit[1] is self.remove_column:
                row = self.liststore.get_iter(hit[0])
                remove_selection(os.path.join(self.liststore[row][1], self.liststore[row][0]))
                self.liststore.remove(row)

        def clear_clicked(self, widget):
            for fp in reversed(processors):
                processors.remove(fp)
                watcher.remove_watch(fp)
            self.liststore.clear()
            trigger_refresh()  # so the gallery page drops the cleared groups

    win = GalleryViewerServer()
    mainloop = GLib.MainLoop()  # GTK 4 has no Gtk.main

    # win.connect("destroy", quitnow)
    def quit_and_close(self):
        mainloop.quit()
        quitnow()

    # GTK 4 does not emit destroy while the window is still referenced
    win.connect("close-request" if GTK4 else "destroy", quit_and_close)
    if GTK4:
        # Windows' own title bar, as with GTK 3. GTK reads the variable when the
        # window is first shown; it is removed so Inkscape does not inherit it.
        os.environ["GTK_CSD"] = "0"
        win.present()
        del os.environ["GTK_CSD"]
    else:
        win.set_keep_above(True)
        win.show_all()
        win.set_keep_above(False)
    GLib.idle_add(signal_gui_ready)  # closes the launcher's loading window
    Thread(target=start_server).start()  # so the gallery opens at once when something is added
    mainloop.run()
elif guitype == "tkinter":
    root = tk.Tk()
    root.title("Gallery Viewer")
    root.attributes("-topmost", True)
    root.wm_minsize(width=350, height=-1)

    def open_file():
        file = filedialog.askopenfilename()
        file_label.config(text=file)
        process_selection(file)

    def end_program():
        print("Quitting")
        root.destroy()
        quitnow()

    file_label = tk.Label(root, text="No file selected.")
    file_label.pack()
    select_button = tk.Button(root, text="Select File", command=open_file)
    select_button.pack()
    end_button = tk.Button(root, text="End Program", command=end_program)
    end_button.pack()
    root.protocol("WM_DELETE_WINDOW", end_program)
    Thread(target=start_server).start()  # so the gallery opens at once when something is added
    root.mainloop()

print("Finishing")
