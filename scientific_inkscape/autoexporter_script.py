# Inkscape Auto-Exporter, by David Burghoff
# Service that checks a folder for changes in svg files, and then exports them
# automatically to another folder in multiple formats.

DEBUG = False

WINDOW_WIDTH = 450
MARGIN = 10
LABEL_WIDTH = 16

import sys, platform, os, threading, copy, pickle, re, tempfile, time
import base64

# numpy's C-extension links mingw runtime DLLs that ship in Inkscape's bin. When
# this script is launched from a shell whose PATH has a conflicting copy (conda,
# MSYS2, Strawberry Perl, ...), Windows can load the wrong one and numpy import
# dies with a fatal error 0xc0000139. Force Inkscape's own copies to load first.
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

SI_AE_BATCH = os.environ.get("SI_AE_BATCH")
SI_AE_READY = os.environ.get("SI_AE_READY")

def signal_gui_ready():
    """Touch the ready-flag file so the launcher bat can close its loading window
    once the GUI is visible. Returns False so GLib.idle_add fires it only once."""
    if SI_AE_READY:
        try:
            open(SI_AE_READY, "w").close()
        except OSError:
            pass
    return False

# Settings are passed as a urlsafe-base64 pickle in argv[1]
if len(sys.argv) < 2:
    sys.exit("This Autoexporter launcher is out of date. Re-run the Autoexporter "
             "from Inkscape (Extensions > Scientific) to regenerate the .bat file.")
input_options = pickle.loads(base64.urlsafe_b64decode(sys.argv[1]))
bfn = input_options.inkscape_bfn
sys.path.extend([p for p in input_options.syspath if p not in sys.path])
bfn_dir = os.path.dirname(bfn)
if bfn_dir not in sys.path:
    sys.path.append(bfn_dir)
guitype = input_options.guitype
if sys.stderr is None:
    # si_tmp is dependency-free and importable before the heavy dhelpers/inkex imports.
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import si_tmp
    sys.stdout = open(si_tmp.path("si_ae_output.txt"), "w",
                      encoding="utf-8", buffering=1)
    sys.stderr = sys.stdout

import dhelpers as dh  # noqa
import inkex
import inkex.text.parser  # noqa # needed to prevent GTK crashing

import autoexporter
from autoexporter import Exporter, write_autoexporter_bat

global mprint
def mprint(*args, **kwargs):
    print(*args, **kwargs)

def ln_is_file(ln):
    excludes = ["Scientific Inkscape Autoexporter",
                "Python interpreter","Inkscape binary","Python"]
    if any(ln.startswith(v) for v in excludes) or  ": " not in ln:
        return False
    return True

# Get svg files in directory
def get_files(dirin):
    try:
        result = []
        for root, _, files in os.walk(dirin):
            for name in files:
                if is_target_file(name):
                    result.append(os.path.join(os.path.abspath(root), name))
            if not watch_subdirs():
                break  # top level only
        return result
    except: # (FileNotFoundError, OSError):
        return None


LINK_ICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}"'
    ' viewBox="0 0 12 28"><g fill="none" stroke="{color}" stroke-width="2.4"'
    ' stroke-linecap="round" stroke-linejoin="round">'
    '<rect x="3.05" y="1.2" width="5.9" height="10.8" rx="2.95"/>'
    '<rect x="3.05" y="16" width="5.9" height="10.8" rx="2.95"/>'
    '</g></svg>'
)


def link_icon_pixbuf(height=28, color='#000000'):
    """
    Render the vertical chain-link icon (two stacked links) `height` px tall.
    Built in memory so no icon file has to ship with the extension; returns
    None if the SVG pixbuf loader is unavailable, so callers can fall back.
    """
    try:
        from gi.repository import GdkPixbuf
        svg = LINK_ICON_SVG.format(w=int(round(height * 3 / 7.0)), h=height,
                                   color=color)
        loader = GdkPixbuf.PixbufLoader.new_with_type('svg')
        loader.write(svg.encode('utf-8'))
        loader.close()
        return loader.get_pixbuf()
    except Exception:
        return None


def watch_subdirs():
    """Whether the watch directory's subfolders are watched too; blobs
    written before this option existed default to the old behavior"""
    return getattr(input_options, "watchsubdirs", True)


def subdirs_icon_pixbuf(base, stacked):
    """Glyph for the subfolder toggle from the theme's 16 px folder icon:
    stacked when on, single and dimmed when off, on a 20 px square so the
    two states share a center"""
    from gi.repository import GdkPixbuf

    out = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, True, 8, 20, 20)
    out.fill(0)
    interp = GdkPixbuf.InterpType.NEAREST
    if stacked:
        base.composite(out, 4, 0, 16, 16, 4, 0, 1, 1, interp, 165)
        base.composite(out, 0, 4, 16, 16, 0, 4, 1, 1, interp, 255)
    else:
        base.composite(out, 2, 2, 16, 16, 2, 2, 1, 1, interp, 110)
    return out


def dir_display_name(folder):
    """
    The folder's own name, which is all the buttons show; the full path goes
    in their tooltip. Drive roots have no basename, so they show as-is.
    """
    if not folder:
        return ""
    return os.path.basename(os.path.normpath(folder)) or folder


def dirs_initially_linked():
    """
    The watch/write chain link starts on when the two directories agree,
    or when the blob does not specify them, and off when they differ.
    """
    watchdir = getattr(input_options, "watchdir", None)
    writedir = getattr(input_options, "writedir", None)
    if not watchdir or not writedir:
        return True
    try:
        return (os.path.normcase(os.path.abspath(watchdir))
                == os.path.normcase(os.path.abspath(writedir)))
    except (TypeError, ValueError):
        return True


def update_batch_from_options():
    """
    Re-encode the current input_options and regenerate Autoexporter.bat so a later
    double-click relaunches with the updated settings (Windows only).
    """
    if not sys.platform.startswith("win"):
        return
    opts_blob = base64.urlsafe_b64encode(pickle.dumps(input_options)).decode()
    aepy = os.path.abspath(__file__)
    guitype_local = getattr(input_options, "guitype", "terminal")
    write_autoexporter_bat(opts_blob, aepy, guitype_local, batch_path=SI_AE_BATCH)

def is_target_file(file_name):
    flower = os.path.split(file_name)[1].lower()
    excludes = ["_portable.svg", "_plain.svg"," finalized.pptx"," finalized.docx"]
    if (
        any(
            flower.endswith(ex) or
            re.search(
                re.escape(ex).replace(r'\.', r'(?: \(\d+\))?\.' ) + r'$',
                flower
            )
            for ex in excludes
        )
        or flower.startswith('~$')
    ):
        return False
    if input_options.finalizermode>1 and (flower.endswith(".pptx")
            or flower.endswith(".docx")):
        return True
    # .one can only become a PDF (via OneNote+Word), so it is a target only
    # for the Microsoft Office PDF mode -- not the embed-only modes (2-4) or
    # LibreOffice (6, which cannot open .one).
    if input_options.finalizermode==5 and flower.endswith(".one"):
        return True
    pattern = r"\.(\d{4}_\d{2}_\d{2}_\d{2}_\d{2}_\d{2}\.\d{1,6})\.svg$"
    if re.search(pattern, file_name):
        return False
    return flower.endswith(".svg")

def get_expected_exports(src_path, watchdir, writedir):
    """
    Return a set of absolute paths that AutoExporter is expected to create
    for the given source file, based on current input_options, watchdir,
    and writedir.
    """
    src_abs = os.path.abspath(src_path)
    watch_abs = os.path.abspath(watchdir)
    writedir_abs = os.path.abspath(writedir)

    try:
        rel_in_tree = os.path.relpath(src_abs, start=watch_abs)
        outside = rel_in_tree.startswith("..") or os.path.isabs(rel_in_tree)
    except ValueError:
        # Different drive or otherwise unrelated paths
        outside = True
        rel_in_tree = None

    if outside:
        # Matches FileCheckerThread.queue_thread: export alongside the file
        outtemplate = src_abs
    else:
        rel_subdir = os.path.dirname(rel_in_tree)
        base_name = os.path.basename(rel_in_tree)
        outdir = autoexporter.joinmod(writedir_abs, rel_subdir) if rel_subdir else writedir_abs
        outtemplate = autoexporter.joinmod(outdir, base_name)

    outputs = set()
    base, ext = os.path.splitext(outtemplate)
    lower_ext = ext.lower()

    # SVG sources: mirror Exporter.export_file naming logic
    if lower_ext == ".svg":
        formats = [
            fmt
            for fmt, use in zip(
                ["pdf", "png", "emf", "psvg"],
                [
                    input_options.usepdf,
                    input_options.usepng,
                    input_options.useemf,
                    input_options.usepsvg,
                ],
            )
            if use
        ]
        for fmt in formats:
            if fmt == "psvg":
                # foo.svg -> foo_plain.svg
                outputs.add(base + "_plain.svg")
            else:
                # foo.svg -> foo.pdf / foo.png / etc.
                outputs.add(base + "." + fmt)

    # DOCX / PPTX sources: mirror Exporter.finalize outputs
    elif lower_ext in (".docx", ".pptx"):
        fm = getattr(input_options, "finalizermode", 1)
        if fm in (5, 6):
            # Finalization to PDF (Word/LibreOffice)
            outputs.add(base + ".pdf")
        elif fm in (2, 3, 4):
            # Finalized Office doc: "base finalized.ext"
            outputs.add(f"{base} finalized{ext}")

    # OneNote sections: mirror Exporter.finalize_onenote (PDF, mode 5 only)
    elif lower_ext == ".one":
        if getattr(input_options, "finalizermode", 1) == 5:
            outputs.add(base + ".pdf")

    return outputs

import warnings
from threading import Timer
warnings.filterwarnings(
    "ignore", message="Failed to import fsevents. Fall back to kqueue"
)
mydir = os.path.dirname(os.path.abspath(__file__))
packages = os.path.join(mydir, "packages")
if packages not in sys.path:
    sys.path.append(packages)
import os
from watchdog.observers.polling import PollingObserver
from watchdog.events import FileSystemEventHandler

class Watcher(FileSystemEventHandler):
    """Class that watches a folder for changes to SVGs"""

    def __init__(self, directory_to_watch, createfcn=None, modfcn=None, deletefcn=None,
                 filterfcn=None, recursive=True):
        super().__init__()

        self.directory_to_watch = directory_to_watch
        self.createfcn = createfcn
        self.modfcn = modfcn
        self.deletefcn = deletefcn
        self.filterfcn = filterfcn if filterfcn is not None else is_target_file
        self.recursive = recursive
        self.debounce_timers = {}
        self.file_mod_times = {}
        self.observer = PollingObserver(timeout=0.5)
        self.start()

    def start(self):
        self.initialize_mod_times(self.directory_to_watch)
        self.observer.schedule(self, self.directory_to_watch, recursive=self.recursive)
        self.observer.start()

    def stop(self):
        self.observer.stop()
        self.observer.join()

    @staticmethod
    def get_mod_time(file_path):
        try:
            return os.path.getmtime(file_path)
        except FileNotFoundError:
            return None

    def initialize_mod_times(self, directory):
        if self.recursive:
            listing = (
                os.path.join(root, file)
                for root, dirs, files in os.walk(directory)
                for file in files
            )
        else:
            try:
                listing = (os.path.join(directory, f) for f in os.listdir(directory))
            except (FileNotFoundError, PermissionError):
                listing = ()
        for file_path in listing:
            if os.path.isfile(file_path) and self.filterfcn(file_path):
                mod_time = self.get_mod_time(file_path)
                if mod_time is not None:
                    self.file_mod_times[file_path] = mod_time

    def debounce(self, file_path):
        # mprint('Debounce '+file_path)
        old_mod_time = self.file_mod_times.get(file_path)
        new_mod_time = self.get_mod_time(file_path)

        # Deleted: was tracked before, now missing
        if new_mod_time is None:
            if old_mod_time is not None:
                if self.deletefcn:
                    self.deletefcn(file_path)
                # Remove from tracking
                del self.file_mod_times[file_path]
            return

        # From here, new_mod_time is numeric
        # If it changed but is still locked (open elsewhere / held by a cloud-sync
        # client), retry later without recording the mtime, so it isn't lost.
        if old_mod_time != new_mod_time:
            try:
                with open(file_path, "rb") as _f:
                    _f.read(1)
            except OSError:
                # Plain reads are denied for as long as a document is open in
                # Word from OneDrive (AutoSave holds a deny-read lock), but
                # the export pipeline ingests files via shutil's kernel-level
                # copy, which that lock permits. Only keep waiting if even a
                # copy is impossible.
                try:
                    import si_tmp, uuid, shutil
                    probe = si_tmp.path("ae_probe_" + uuid.uuid4().hex)
                    shutil.copy2(file_path, probe)
                    si_tmp.remove(probe)
                except OSError:
                    self.debounce_timers[file_path] = Timer(1.0, self.debounce, [file_path])
                    self.debounce_timers[file_path].start()
                    return
        if old_mod_time is None:
            # Created: not seen before, now exists
            if self.createfcn:
                self.createfcn(file_path)
            self.file_mod_times[file_path] = new_mod_time
        elif new_mod_time != old_mod_time:
            # Modified: existed and mtime changed
            if self.modfcn:
                self.modfcn(file_path)
            self.file_mod_times[file_path] = new_mod_time
        else:
            # No change in mtime, do nothing
            return

    def handle_event(self, event):
        if event.is_directory:
            return
        file_path = event.src_path
        if not self.filterfcn(file_path):
            return

        if file_path in self.debounce_timers:
            self.debounce_timers[file_path].cancel()
        self.debounce_timers[file_path] = Timer(1.0, self.debounce, [file_path])
        self.debounce_timers[file_path].start()

    def on_created(self, event):
        # mprint('Created ' + event.src_path)
        self.handle_event(event)

    def on_modified(self, event):
        # mprint('Modified ' + event.src_path)
        self.handle_event(event)

    def on_deleted(self, event):
        # mprint('Deleted ' + event.src_path)
        self.handle_event(event)

    def on_moved(self, event):
        # mprint('Moved ' + event.src_path + ' to ' + event.dest_path)
        
        class _E: # Local event wrapper
            def __init__(self, p, etype):
                self.is_directory = False
                self.src_path = p
                self.event_type = etype  # kept for debugging, not used in debounce

        # General move: logical delete of old path + create of new path,
        # but both go through the same debounce logic
        self.handle_event(_E(event.src_path,  "deleted"))
        self.handle_event(_E(event.dest_path, "created"))



# Threading class
class FileCheckerThread(threading.Thread):
    def __init__(self):
        threading.Thread.__init__(self)
        self.stopped = False
        self.nf = True  # new folder
        self.ea = False  # export all
        self.es = False  # export selected
        self.dm = False  # debug mode
        self.promptpending = True
        self.watcher = None
        self.watchdir = input_options.watchdir
        self.writedir = input_options.writedir
        self.thread_queue = []
        self.running_threads = []
        self.finished_threads = []
        # Linked-image finalization triggers: docs with linked images get
        # re-finalized when a linked image changes.
        self.doc_links = {}        # norm doc key -> (doc path, linked paths)
        self.linked_to_docs = {}   # norm linked path -> set of doc paths
        self.linked_watchers = {}  # dir -> non-recursive Watcher
        self._linked_lock = threading.Lock()
        self._linked_checked = 0.0
        self._linked_fm = getattr(input_options, "finalizermode", 1)

    def queue_thread(self, f):
        if self._is_office_doc(f):
            # The doc changed (or is about to be re-finalized): its linked
            # images may have changed too, so refresh its map entry.
            self.update_doc_links(f)
        # Supersede any pending conversion of this file. Slice-assign so the
        # run loop's reference to the list stays valid.
        self.thread_queue[:] = [t for t in self.thread_queue if t.file != f]
        for t in self.running_threads:
            if t.file == f:
                t.stopped = True
        fthr = AutoExporterThread()
        fthr.file = f
        
        # Compute output directory, making them if necessary
        f_abs       = os.path.abspath(f)
        watch_abs   = os.path.abspath(self.watchdir)
        try:
            rel_in_tree = os.path.relpath(f_abs, start=watch_abs)
            outside = rel_in_tree.startswith("..") or os.path.isabs(rel_in_tree)
        except ValueError:
            # Different drive (C: vs H: etc.), definitely outside watchdir
            outside = True
            rel_in_tree = None
        if outside:
            # f is not inside watchdir, just match f itself
            fthr.outtemplate = f_abs
        else:
            rel_subdir  = os.path.dirname(rel_in_tree)
            base_name   = os.path.basename(rel_in_tree)
            outdir      = autoexporter.joinmod(self.writedir, rel_subdir) if rel_subdir else self.writedir
            os.makedirs(outdir, exist_ok=True)
            fthr.outtemplate = autoexporter.joinmod(outdir, base_name)
        
        self.thread_queue.append(fthr)
        
    def delete_exports_for(self, f):
        """
        Delete any exports that correspond to the given source file path,
        including per-page variants, LaTeX sidecars, and " (N)" copies.
        """
        for out in get_expected_exports(f, self.watchdir, self.writedir):
            for _, path in autoexporter.output_cognates(out):
                try:
                    os.remove(path)
                except OSError:
                    pass

    # --- Linked-image watching ------------------------------------------
    # Office docs that link images (typically the AE's own *_plain.svg
    # exports) are re-finalized when a linked image changes. Each directory
    # containing linked images gets its own non-recursive Watcher — linked
    # SVGs usually share a common directory, so the pool stays small. The
    # pool watchers filter on exact membership in the linked set, so files
    # the main watcher excludes (like *_plain.svg) are seen here without
    # loosening the main watcher's exclusions.

    @staticmethod
    def _norm_key(p):
        return os.path.normcase(os.path.normpath(os.path.abspath(p)))

    @staticmethod
    def _is_office_doc(f):
        return f.lower().endswith((".docx", ".pptx"))

    def refresh_all_links(self):
        """Rebuild the linked-image map from every office doc in the watch
        directory and sync the watcher pool."""
        docs = []
        if getattr(input_options, "finalizermode", 1) > 1:
            docs = [
                f for f in (get_files(self.watchdir) or [])
                if self._is_office_doc(f)
            ]
        from office import get_linked_images
        with self._linked_lock:
            self.doc_links = {
                self._norm_key(doc): (os.path.abspath(doc), get_linked_images(doc))
                for doc in docs
            }
            self._sync_linked_watchers()

    def update_doc_links(self, doc, removed=False):
        """Refresh (or drop) the linked-image map entry for one office doc."""
        if getattr(input_options, "finalizermode", 1) <= 1:
            return
        with self._linked_lock:
            if removed:
                self.doc_links.pop(self._norm_key(doc), None)
            else:
                from office import get_linked_images
                self.doc_links[self._norm_key(doc)] = (
                    os.path.abspath(doc),
                    get_linked_images(doc),
                )
            self._sync_linked_watchers()

    def _sync_linked_watchers(self):
        """Recompute linked_to_docs from doc_links, then start/stop pool
        watchers to match (also replacing dead ones). Caller must hold
        _linked_lock."""
        self.linked_to_docs = {}
        for doc, links in self.doc_links.values():
            for lnk in links:
                self.linked_to_docs.setdefault(self._norm_key(lnk), set()).add(doc)
        needed = {
            os.path.dirname(lnk)
            for lnk in self.linked_to_docs
            if os.path.isdir(os.path.dirname(lnk))
        }
        for d in list(self.linked_watchers):
            if d not in needed:
                self.linked_watchers.pop(d).stop()
        lfcn = lambda x: self.linked_changed(os.path.abspath(x))
        for d in needed:
            existing = self.linked_watchers.get(d)
            if existing is not None:
                if existing.observer.is_alive():
                    continue
                self.linked_watchers.pop(d).stop()
            self.linked_watchers[d] = Watcher(
                d,
                createfcn=lfcn,
                modfcn=lfcn,
                filterfcn=self._linked_filter,
                recursive=False,
            )

    def _linked_filter(self, file_path):
        return self._norm_key(file_path) in self.linked_to_docs

    def linked_changed(self, file_path):
        for doc in sorted(self.linked_to_docs.get(self._norm_key(file_path), ())):
            if os.path.exists(doc):
                self.queue_thread(doc)

    def stop_linked_watchers(self):
        with self._linked_lock:
            for d in list(self.linked_watchers):
                self.linked_watchers.pop(d).stop()

    def file_deleted(self, f):
        self.delete_exports_for(f)
        if self._is_office_doc(f):
            self.update_doc_links(f, removed=True)

    def start_watcher(self):
        if self.watcher is not None:  # Stop existing watcher
            self.watcher.stop()
            self.watcher = None
        # Only watch a directory that actually exists, and never let a
        # watcher failure (invalid/unmounted/cloud-crashed watchdir) escape:
        # it would kill run() before the loop -- which already tolerates a
        # missing watchdir -- ever executes, leaving the whole UI inert
        # (Export File/All included, since those just set flags this thread
        # consumes). The run loop retries once the directory reappears.
        if os.path.exists(self.watchdir):
            mfcn = lambda x: self.queue_thread(os.path.abspath(x))
            dfcn = lambda x: self.file_deleted(os.path.abspath(x))
            try:
                self.watcher = Watcher(
                    self.watchdir, createfcn=mfcn, modfcn=mfcn, deletefcn=dfcn,
                    recursive=watch_subdirs(),
                )
            except Exception:
                self.watcher = None
        self.refresh_all_links()

    def run(self):
        self.start_watcher()
        while not self.stopped:
            self.checkongoing = True
            if self.nf:
                if guitype == "terminal":
                    mprint(
                        "Export formats: "
                        + ", ".join([v.upper() for v in input_options.formats])
                    )
                    mprint("Rasterization DPI: " + str(input_options.dpi))
                    mprint("Watch directory: " + self.watchdir)
                    mprint("Write directory: " + self.writedir)
                self.nf = False
                
            if not os.path.exists(self.watchdir) and self.watcher is not None:
                # Deleted, cloud drive crash, etc.
                self.watcher.stop()
                self.watcher = None
            restart_needed = (self.watcher is None) or (not self.watcher.observer.is_alive()) or (self.watcher.directory_to_watch != self.watchdir) or (self.watcher.recursive != watch_subdirs())
            if restart_needed and os.path.exists(self.watchdir):
                self.start_watcher()

            # Periodic health check on the linked-image watcher pool: revive
            # dead watchers, pick up dirs that (re)appeared, and rebuild the
            # map if the finalizer mode was toggled in the GUI.
            if time.time() - self._linked_checked > 5:
                self._linked_checked = time.time()
                try:
                    fm = getattr(input_options, "finalizermode", 1)
                    if fm != self._linked_fm:
                        self._linked_fm = fm
                        self.refresh_all_links()
                    else:
                        with self._linked_lock:
                            self._sync_linked_watchers()
                except Exception:
                    pass

            if self.ea:  # export all
                self.ea = False
                updatefiles = get_files(self.watchdir)
                if updatefiles is None:
                    mprint("Cannot access watch directory.")
                    updatefiles = []
            elif self.es:
                self.es = False
                updatefiles = [self.selectedfile]
            else:
                updatefiles = []

            loopme = True
            while loopme:
                for f in sorted(updatefiles):
                    self.queue_thread(f)

                # Start queued threads, but never run on the same file twice
                for fthr in list(self.thread_queue):
                    if self.stopped:
                        break
                    if any(r.file == fthr.file and r.is_alive()
                           for r in self.running_threads):
                        continue
                    # Claim the queue slot before starting: a superseding
                    # event may have already removed this entry, in which
                    # case its replacement is queued and this one is moot.
                    try:
                        self.thread_queue.remove(fthr)
                    except ValueError:
                        continue
                    fthr.start()
                    self.running_threads.append(fthr)

                for thr in reversed(self.running_threads):
                    if not thr.is_alive():
                        self.running_threads.remove(thr)
                        self.finished_threads.append(thr)
                        self.promptpending = True
                        # The source vanished while the conversion ran
                        if not os.path.exists(thr.file):
                            self.delete_exports_for(thr.file)
                        # If cancelled and there is no output, redo it
                        elif getattr(thr, "stopped", False) and not any(
                                t.file == thr.file for t in
                                self.thread_queue + self.running_threads):
                            self.queue_thread(thr.file)
                loopme = self.dm

            if self.promptpending and len(self.running_threads) + len(self.thread_queue) == 0:
                if guitype == "terminal":
                    mprint(promptstring)
                self.promptpending = False

            time.sleep(0.05)  # sleep, not spin, so other threads aren't starved

        if self.watcher is not None:
            self.watcher.stop()
        self.stop_linked_watchers()
        for t in self.running_threads:
            t.stopped = True
        for thr in reversed(self.running_threads):
            self.running_threads.remove(thr)
            self.finished_threads.append(thr)

class PromptThread(threading.Thread):
    def __init__(self):
        threading.Thread.__init__(self)
        self.ui = None  # user input

    def run(self):
        self.ui = input("")


class AutoExporterThread(threading.Thread):
    def __init__(self):
        threading.Thread.__init__(self)
        self.file = None
        self.outtemplate = None
        self.stopped = False

    def run(self):
        opts = copy.copy(input_options)
        opts.formats = [
            fmt
            for fmt, use in zip(
                ["pdf", "png", "emf", "psvg"],
                [opts.usepdf, opts.usepng, opts.useemf, opts.usepsvg],
            )
            if use
        ]
        fname = os.path.split(self.file)[1]
        try:
            offset = round(os.get_terminal_size().columns / 2)
        except:
            offset = 40
        fname = fname + " " * max(0, offset - len(fname))
        if self.file.lower().endswith(".svg"):
            if not opts.formats: # finalization only
                return
            mprint(fname + ": Beginning export")
        else:
            mprint(fname + ": Beginning finalization")
        
        opts.debug = DEBUG
        opts.prints = mprint
        opts.aeThread = self
        opts.outtemplate = self.outtemplate
        opts.bfn = bfn
        try:
            if self.file.lower().endswith(".svg"):
                Exporter(self.file, opts).export_all()
            else: # non-svg: finalizing
                Exporter(self.file, opts).finalize()
        except SystemExit:
            mprint(fname + ": Conversion canceled")
        except FileNotFoundError:
            import traceback
            error_message = f"Exception in {fname}\n"
            error_message += "File probably deleted mid-execution\n"
            error_message += traceback.format_exc()
            print(error_message)
        except:
            import traceback
            error_message = f"Exception in {fname}\n"
            error_message += traceback.format_exc()
            mprint(error_message)
            
init_prints = ["Scientific Inkscape Autoexporter"]
init_prints.append("\nPython interpreter: " + sys.executable)
init_prints.append("Inkscape binary: " + bfn + "")
import image_helpers as ih
init_prints.append("Python does not have PIL, images will not be cropped"
       " or converted to JPG\n" if not ih.hasPIL else "Python has PIL\n")

fc = FileCheckerThread()

if guitype == 'gtk3.0':  
    with warnings.catch_warnings():
        # Ignore ImportWarning for Gtk
        warnings.simplefilter("ignore")
        import gi

        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk, GLib, Gdk, Pango

    class AutoexporterWindow(Gtk.Window):
        def __init__(self, ct):
            Gtk.Window.__init__(self, title="Autoexporter")
            self.set_position(Gtk.WindowPosition.CENTER)
            
            # Pick a starting height based on monitor size
            display = self.get_display()
            monitor = display.get_primary_monitor() or display.get_monitor(0)
            geo = monitor.get_geometry()
            target_height = min(800, int(0.85 * geo.height))   # 85% of screen, capped at 800px
            self.set_default_size(-1, target_height)
        
            self.notebook = Gtk.Notebook()
            self.notebook.set_margin_start(MARGIN)
            self.notebook.set_margin_end(MARGIN)
            self.notebook.set_margin_top(MARGIN)
            self.notebook.set_margin_bottom(MARGIN)
            
            outer_scroll = Gtk.ScrolledWindow()
            outer_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            outer_scroll.add(self.notebook)
            self.add(outer_scroll)


            # Tab 1: Controls
            tab1_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            self.notebook.append_page(tab1_box, Gtk.Label(label="Controls"))
        
            # Top message window
            self.selected_file_label = Gtk.TextView()
            self.selected_file_label.set_editable(False)
            self.selected_file_label.set_wrap_mode(Gtk.WrapMode.CHAR)
            self.selected_file_label.get_buffer().set_text("No file selected.")
            self.message_scrolled_window = Gtk.ScrolledWindow()  # Renamed for clarity
            self.message_scrolled_window.set_size_request(WINDOW_WIDTH-2*MARGIN, 150)
            self.message_scrolled_window.set_hexpand(True)
            self.message_scrolled_window.set_vexpand(True)
            self.message_scrolled_window.add(self.selected_file_label)
            tab1_box.pack_start(self.message_scrolled_window, True, True, 0)
        
            # Bottom file log window
            self.filelogstore = Gtk.ListStore(str, str)
            self.treeview = Gtk.TreeView(model=self.filelogstore)
            renderer_text = Gtk.CellRendererText()
            column_text = Gtk.TreeViewColumn("Filename", renderer_text, text=0)
            column_text.set_fixed_width((WINDOW_WIDTH-2*MARGIN)*0.49)
            self.treeview.append_column(column_text)
            renderer_text = Gtk.CellRendererText()
            column_text = Gtk.TreeViewColumn("Message", renderer_text, text=1)
            self.treeview.append_column(column_text)
            self.file_log_scrolled_window = Gtk.ScrolledWindow()  # Renamed for clarity
            self.file_log_scrolled_window.set_policy(
                Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC
            )
            self.file_log_scrolled_window.set_size_request(WINDOW_WIDTH-2*MARGIN, 350)
            self.file_log_scrolled_window.set_vexpand(True)
            self.file_log_scrolled_window.add(self.treeview)
            self.filelogstore.connect("row-inserted", self.on_row_inserted)
            self.maxlsrows = 100
            self.treeview.connect("size-allocate", self.on_treeview_size_allocate)
            tab1_box.pack_start(self.file_log_scrolled_window, True, True, 0)
        
            # Separator
            separator = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
            tab1_box.pack_start(separator, False, True, 0)
        
            # Watch/write directories, in a grid so the chain-link button
            # can sit between their labels and span both rows
            dir_grid = Gtk.Grid(column_spacing=6, row_spacing=10)
            watch_file_chooser_label = Gtk.Label(label="Watch directory", xalign=0.5)  # Center text
            watch_file_chooser_label.set_width_chars(LABEL_WIDTH)  # Set fixed width
            watch_file_chooser_label.set_margin_end(4)
            self.watch_dir_button = Gtk.Button()
            self.watch_dir_button.set_hexpand(True)
            self.watch_dir_button.set_halign(Gtk.Align.FILL)
            self.watch_dir_button.get_style_context().add_class("path-button")
            self._watch_dir_lbl = Gtk.Label(xalign=0.0)
            self._watch_dir_lbl.set_single_line_mode(True)
            self._watch_dir_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            watch_dir_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            watch_dir_box.pack_start(
                Gtk.Image.new_from_icon_name("folder", Gtk.IconSize.BUTTON),
                False, False, 0)
            watch_dir_box.pack_start(self._watch_dir_lbl, True, True, 0)
            self.watch_dir_button.add(watch_dir_box)
            self.watch_dir_path = input_options.watchdir
            self._watch_dir_lbl.set_text(dir_display_name(self.watch_dir_path)
                                       or "Choose watch directory")
            self.watch_dir_button.set_tooltip_text(self.watch_dir_path or "")
            self.watch_dir_button.connect("clicked", self.watch_dir_clicked)
            dir_grid.attach(watch_file_chooser_label, 0, 0, 1, 1)
            # Fused toggle for watching the directory's subfolders too
            watch_row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
            watch_row_box.get_style_context().add_class("linked")
            watch_row_box.set_hexpand(True)
            watch_row_box.pack_start(self.watch_dir_button, True, True, 0)
            self.subdirs_button = Gtk.ToggleButton()
            self.subdirs_button.set_tooltip_text("Also watch subfolders")
            self.subdirs_button.set_active(watch_subdirs())
            self.set_subdirs_icon()
            self.subdirs_button.connect("toggled", self.subdirs_toggled)
            watch_row_box.pack_start(self.subdirs_button, False, False, 0)
            dir_grid.attach(watch_row_box, 1, 0, 1, 1)

            # Write directory
            write_file_chooser_label = Gtk.Label(label="Write directory", xalign=0.5)  # Center text
            write_file_chooser_label.set_width_chars(LABEL_WIDTH)  # Set fixed width
            write_file_chooser_label.set_margin_end(4)
            self.write_dir_button = Gtk.Button()
            self.write_dir_button.set_hexpand(True)
            self.write_dir_button.set_halign(Gtk.Align.FILL)
            self.write_dir_button.get_style_context().add_class("path-button")
            self._write_dir_lbl = Gtk.Label(xalign=0.0)
            self._write_dir_lbl.set_single_line_mode(True)
            self._write_dir_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            write_dir_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            write_dir_box.pack_start(
                Gtk.Image.new_from_icon_name("folder", Gtk.IconSize.BUTTON),
                False, False, 0)
            write_dir_box.pack_start(self._write_dir_lbl, True, True, 0)
            self.write_dir_button.add(write_dir_box)
            self.write_dir_path = input_options.writedir
            self._write_dir_lbl.set_text(dir_display_name(self.write_dir_path)
                                       or "Choose write directory")
            self.write_dir_button.set_tooltip_text(self.write_dir_path or "")
            self.write_dir_button.connect("clicked", self.write_dir_clicked)
            dir_grid.attach(write_file_chooser_label, 0, 1, 1, 1)
            dir_grid.attach(self.write_dir_button, 1, 1, 1, 1)

            # Chain link: while active, changing either directory changes both
            self.link_dirs_button = Gtk.ToggleButton()
            _linkpb = link_icon_pixbuf(28)
            if _linkpb is not None:
                self.link_dirs_button.set_image(Gtk.Image.new_from_pixbuf(_linkpb))
            else:
                self.link_dirs_button.set_image(Gtk.Image.new_from_icon_name("insert-link-symbolic", Gtk.IconSize.BUTTON))
            self.link_dirs_button.set_tooltip_text("Keep the watch and write directories the same")
            self.link_dirs_button.set_relief(Gtk.ReliefStyle.NONE)
            self.link_dirs_button.set_valign(Gtk.Align.CENTER)
            self.link_dirs_button.set_active(dirs_initially_linked())
            self.link_dirs_button.connect("toggled", self.link_dirs_toggled)
            self.link_dirs_button.get_style_context().add_class("link-button")
            self.link_dirs_button.set_margin_end(6)
            dir_grid.attach(self.link_dirs_button, 2, 0, 1, 2)
            tab1_box.pack_start(dir_grid, False, False, 0)
        
            # Export all button
            self.ea_button = Gtk.Button(label="Export all")
            self.ea_button.connect("clicked", self.export_all_clicked)
            tab1_box.pack_start(self.ea_button, False, False, 0)
        
            # Export file button
            self.ef_button = Gtk.Button(label="Export file")
            self.ef_button.connect("clicked", self.export_file_clicked)
            tab1_box.pack_start(self.ef_button, False, False, 0)
        
            # Exit button
            self.exit_button = Gtk.Button(label="Exit")
            self.exit_button.connect("clicked", self.exit_clicked)
            tab1_box.pack_start(self.exit_button, False, False, 0)
            


            # Tab 2: Options
            tab2_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            tab2_box.set_margin_start(10)
            tab2_box.set_margin_end(10)
            tab2_box.set_margin_top(10)
            tab2_box.set_margin_bottom(10)
            self.notebook.append_page(tab2_box, Gtk.Label(label="Options"))
        
            css_provider = Gtk.CssProvider()
            css_provider.load_from_data(b".label-bold { font-weight: bold; } "
                                        b".link-button { padding: 3px; min-width: 0px; min-height: 0px; } "
                                        b".path-button { min-width: 0px; }")
            Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        
            # Formats to export
            export_label = Gtk.Label(label="Formats to export", xalign=0)
            export_label.get_style_context().add_class("label-bold")
            tab2_box.pack_start(export_label, False, False, 5)
            export_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            tab2_box.pack_start(export_box, False, False, 10)
            vbox_formats = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            export_box.pack_start(vbox_formats, True, True, 0)
            self.pdf_check = Gtk.CheckButton(label="PDF")
            self.png_check = Gtk.CheckButton(label="PNG")
            self.emf_check = Gtk.CheckButton(label="EMF")
            self.svg_check = Gtk.CheckButton(label="Plain SVG")
            vbox_formats.pack_start(self.pdf_check, False, False, 0)
            vbox_formats.pack_start(self.png_check, False, False, 0)
            vbox_formats.pack_start(self.emf_check, False, False, 0)
            vbox_formats.pack_start(self.svg_check, False, False, 0)
        
            # Rasterization DPI
            dpi_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            export_box.pack_start(dpi_box, False, False, 0)
            dpi_label = Gtk.Label(label="Rasterization DPI")
            adj = Gtk.Adjustment(value=1.0, lower=1, upper=10000, step_increment=1,
                                 page_increment=10, page_size=0)
            self.dpi_spin = Gtk.SpinButton(adjustment=adj, digits=0)
            dpi_box.pack_start(dpi_label, False, False, 0)
            dpi_box.pack_start(self.dpi_spin, False, False, 0)
        
            # Embedded image handling options
            image_handling_label = Gtk.Label(label="Embedded image handling", xalign=0)
            image_handling_label.get_style_context().add_class("label-bold")
            tab2_box.pack_start(image_handling_label, False, False, 5)
            self.crop_check = Gtk.CheckButton(label="Crop and resample images?")
            tab2_box.pack_start(self.crop_check, False, False, 5)
        
            # Other options
            other_options_label = Gtk.Label(label="Other options", xalign=0)
            other_options_label.get_style_context().add_class("label-bold")
            tab2_box.pack_start(other_options_label, False, False, 5)
            other_options_box = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL, spacing=10
            )
            tab2_box.pack_start(other_options_box, False, False, 10)
            vbox_other_options = Gtk.Box(
                orientation=Gtk.Orientation.VERTICAL, spacing=5
            )
            other_options_box.pack_start(vbox_other_options, True, True, 0)
            self.convert_text_check = Gtk.CheckButton(label="Convert text to paths")
            self.prevent_thin_lines_check = Gtk.CheckButton(
                label="Prevent thin line enhancement"
            )
            self.convert_strokes_check = Gtk.CheckButton(
                label="Convert all strokes to paths"
            )
            self.transparent_back_check = Gtk.CheckButton(
                label="Add transparent backing rectangle"
            )
            self.darkmode_check = Gtk.CheckButton(
                label="Convert to dark mode"
            )
            vbox_other_options.pack_start(self.convert_text_check, False, False, 0)
            vbox_other_options.pack_start(
                self.prevent_thin_lines_check, False, False, 0
            )
            vbox_other_options.pack_start(self.convert_strokes_check, False, False, 0)
            vbox_other_options.pack_start(self.transparent_back_check, False, False, 0)
            vbox_other_options.pack_start(self.darkmode_check, False, False, 0)
            extra_margin_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            other_options_box.pack_start(extra_margin_box, False, False, 0)
            self.extra_margin_label = Gtk.Label(label="Extra margin (mm)")
            adj = Gtk.Adjustment(value=1.0, lower=0, upper=10, step_increment=0.1, page_increment=1, page_size=0)
            self.extra_margin_spin = Gtk.SpinButton(adjustment=adj, digits=1)
            extra_margin_box.pack_start(self.extra_margin_label, False, False, 0)
            extra_margin_box.pack_start(self.extra_margin_spin, False, False, 0)
        
            # PDF options
            pdf_options_label = Gtk.Label(label="PDF options", xalign=0)
            pdf_options_label.get_style_context().add_class("label-bold")
            tab2_box.pack_start(pdf_options_label, False, False, 5)
            self.omit_text_check = Gtk.CheckButton(
                label="Omit text in PDF and create LaTeX file"
            )
            tab2_box.pack_start(self.omit_text_check, False, False, 5)
            
            # Finalizer options
            finalizer_label = Gtk.Label(label="Office document finalizer", xalign=0)
            finalizer_label.get_style_context().add_class("label-bold")
            tab2_box.pack_start(finalizer_label, False, False, 0)
            self.finalizer_combo = Gtk.ComboBoxText()
            self.finalizer_combo.append("1", "Do not finalize")
            self.finalizer_combo.append("2", "Embed linked images")
            self.finalizer_combo.append("3", "Embed and convert SVGs to PNGs")
            self.finalizer_combo.append("4", "Embed and delete backup PNGs")
            self.finalizer_combo.append("5", "Convert to PDF using Microsoft Office")
            self.finalizer_combo.append("6", "Convert to PDF using LibreOffice")
            tab2_box.pack_start(self.finalizer_combo, False, False, 1)

        
            # --- Generic binders (GTK3) ---
            def _bind_check(btn, attr: str, *, default=False):
                btn.set_active(bool(getattr(input_options, attr, default)))
                def _on_toggle(b):
                    setattr(input_options, attr, b.get_active())
                    update_batch_from_options()
                btn.connect("toggled", _on_toggle)
            
            def _bind_spin(spin, attr: str, *, as_int: bool = False, default=0):
                spin.set_value(float(getattr(input_options, attr, default)))
                def _on_change(s):
                    v = s.get_value_as_int() if as_int else s.get_value()
                    setattr(input_options, attr, v)
                    update_batch_from_options()
                spin.connect("value-changed", _on_change)
            
            def _bind_combo_active_id(combo, attr: str, *, default=1, to_int: bool = True):
                cur = getattr(input_options, attr, default)
                try:
                    combo.set_active_id(str(int(cur)))
                except Exception:
                    combo.set_active_id(str(default))
                def _on_change(c):
                    val = c.get_active_id()
                    if val is None:
                        return
                    setattr(input_options, attr, int(val) if to_int else val)
                    update_batch_from_options()
                combo.connect("changed", _on_change)
            
            # --- Replace per-widget init/connect with declarative bindings ---
            for w, attr, dflt in (
                (self.pdf_check,   "usepdf",   False),
                (self.png_check,   "usepng",   False),
                (self.emf_check,   "useemf",   False),
                (self.svg_check,   "usepsvg",  False),
                (self.crop_check,  "imagemode2", False),
                (self.convert_text_check, "texttopath", False),
                (self.prevent_thin_lines_check, "thinline", False),
                (self.convert_strokes_check, "stroketopath", False),
                (self.transparent_back_check, "backingrect", False),
                (self.darkmode_check, "darkmode", False),
                (self.omit_text_check, "latexpdf", False),
            ):
                _bind_check(w, attr, default=dflt)
            
            _bind_spin(self.dpi_spin, "dpi", as_int=True, default=300)
            _bind_spin(self.extra_margin_spin, "margin", as_int=False, default=0)
            _bind_combo_active_id(self.finalizer_combo, "finalizermode", default=1, to_int=True)

        
            self.ct = ct
            self.connect("destroy", self.quit_and_close)
                            
            def print_fn(*args, **kwargs):
                GLib.idle_add(self.print_text, args[0])
                print(*args, **kwargs)
            global mprint
            mprint = print_fn
            for p in init_prints:
                mprint(p)


        def on_treeview_size_allocate(self, widget, allocation):
            ''' 
            Scroll to end after file inserted to File Log window
            Seems to sometimes cause GTK to crash
            '''
            if len(self.filelogstore)>0:
                path = Gtk.TreePath.new_from_string(str(len(self.filelogstore)-1))
                column = None
                self.treeview.scroll_to_cell(path, column, False, 0.0, 1.0)

        # def on_text_buffer_insert_text(self, buffer, iter, text, length):
        #     # Scroll to end after text printed
        #     mark = buffer.get_insert()
        #     self.selected_file_label.scroll_to_mark(mark, 0.0, True, 0.0, 1.0)

        def on_row_inserted(self, store, path, iter):
            # Count the number of rows currently in the store
            num_rows = len(self.filelogstore)

            # If the number of rows exceeds 100, remove the oldest rows
            if num_rows > self.maxlsrows:
                for i in range(num_rows - self.maxlsrows):
                    self.filelogstore.remove(self.filelogstore.get_iter_first())

        def print_text(self, text):
            lns = text.split("\n")
            tor = []
            for ln in lns:
                if text.startswith("Exception") or not ln_is_file(ln):
                    continue
                ln2 = [v.strip(" ") for v in ln.split(":")]
                self.filelogstore.append(ln2)
                tor.append(ln)
            lns = [item for item in lns if item not in tor]
            text = "\n".join(lns)

            if len(text) > 0:
                buffer = self.selected_file_label.get_buffer()
                self.selected_file_label.get_buffer()
                start, end = buffer.get_bounds()
                if buffer.get_text(start, end, False) == "No file selected.":
                    buffer.set_text("")
                buffer.insert(buffer.get_end_iter(), text + "\n")

        def exit_clicked(self, widget):
            self.destroy()
            
        def set_subdirs_icon(self):
            on = self.subdirs_button.get_active()
            try:
                base = Gtk.IconTheme.get_default().load_icon("folder", 16, 0)
                img = Gtk.Image.new_from_pixbuf(subdirs_icon_pixbuf(base, on))
            except Exception:
                img = Gtk.Image.new_from_icon_name("folder", Gtk.IconSize.BUTTON)
            self.subdirs_button.set_image(img)

        def subdirs_toggled(self, widget):
            # The watcher thread restarts itself when this changes
            input_options.watchsubdirs = widget.get_active()
            self.set_subdirs_icon()
            update_batch_from_options()

        def set_watch_dir(self, folder):
            self.watch_dir_path = folder
            if getattr(self, "_watch_dir_lbl", None):
                self._watch_dir_lbl.set_text(dir_display_name(folder)
                                           or "Choose watch directory")
                self.watch_dir_button.set_tooltip_text(folder or "")
            self.ct.watchdir = folder
            input_options.watchdir = folder

        def set_write_dir(self, folder):
            self.write_dir_path = folder
            if getattr(self, "_write_dir_lbl", None):
                self._write_dir_lbl.set_text(dir_display_name(folder)
                                           or "Choose write directory")
                self.write_dir_button.set_tooltip_text(folder or "")
            self.ct.writedir = folder
            input_options.writedir = folder

        def link_dirs_toggled(self, widget):
            """Turning the link on makes the write directory adopt the watch one."""
            if not widget.get_active():
                return
            if self.watch_dir_path and self.watch_dir_path != self.write_dir_path:
                self.set_write_dir(self.watch_dir_path)
                self.ct.nf = True
                update_batch_from_options()

        def choose_dir(self, title, current):
            """Browse for a folder in one click, using the platform dialog."""
            native = Gtk.FileChooserNative.new(
                title, self, Gtk.FileChooserAction.SELECT_FOLDER, None, None
            )
            if current:
                native.set_current_folder(current)
            accepted = native.run() == Gtk.ResponseType.ACCEPT
            folder = native.get_filename() if accepted else None
            native.destroy()
            return folder

        def watch_dir_clicked(self, _btn):
            folder = self.choose_dir("Choose watch directory", self.watch_dir_path)
            if folder is None:
                return
            self.set_watch_dir(folder)
            self.ct.nf = True
            if self.link_dirs_button.get_active():
                self.set_write_dir(folder)
            update_batch_from_options()

        def write_dir_clicked(self, _btn):
            folder = self.choose_dir("Choose write directory", self.write_dir_path)
            if folder is None:
                return
            self.set_write_dir(folder)
            self.ct.nf = True
            if self.link_dirs_button.get_active():
                self.set_watch_dir(folder)
            update_batch_from_options()

        def export_all_clicked(self, widget):
            self.ct.ea = True
            # self.ct.dm = True

        def export_file_clicked(self, widget):
            native = Gtk.FileChooserNative.new(
                "Please choose a file", self, Gtk.FileChooserAction.OPEN, None, None
            )
            filter_ppt = Gtk.FileFilter()
            filter_ppt.set_name("SVG files")
            filter_ppt.add_pattern("*.svg")
            filter_ppt.add_pattern("*.docx")
            filter_ppt.add_pattern("*.pptx")
            filter_ppt.add_pattern("*.one")
            native.add_filter(filter_ppt)
            response = native.run()
            if response == Gtk.ResponseType.ACCEPT:
                selected_file = native.get_filename()
                self.ct.selectedfile = selected_file
                self.ct.es = True
            native.destroy()

        def quit_and_close(self, *args):   # or (self, widget)
            self.ct.stopped = True
            Gtk.main_quit()

    win = AutoexporterWindow(fc)
    win.set_keep_above(True)
    fc.start()
    win.show_all()
    win.set_keep_above(False)
    GLib.idle_add(signal_gui_ready)  # closes the launcher's loading window
    Gtk.main()

elif guitype=='gtk4.0':
    import gi
    gi.require_version("Gtk", "4.0") # Lock to GTK 4
    from gi.repository import Gtk, GLib, Gdk, Gio, GObject, Pango
    
    class AutoExporterApp(Gtk.Application):
        def __init__(self,ct):
            super().__init__(application_id="org.scientific_inkscape.AutoExporter")
            self._win = None
            self.ct = ct
            self.watch_dir_path = None
            self.write_dir_path = None

        def do_activate(self):
            if not self._win:
                self.make_win()
                GLib.idle_add(signal_gui_ready)  # closes the launcher's loading window
                # Windows' own title bar, as with GTK 3. GTK reads the variable when
                # the window is first shown; it is removed so nothing inherits it.
                os.environ["GTK_CSD"] = "0"
                self._win.present()
                del os.environ["GTK_CSD"]
            self._win.present()
            
        def make_win(self):
            self._win = Gtk.ApplicationWindow(application=self)
            self._win.set_title("Autoexporter (GTK 4.0)")
            display = Gdk.Display.get_default()
            monitors = display.get_monitors()
            if monitors.get_n_items() > 0:
                primary = monitors.get_item(0)  # first monitor as "primary"
                geo = primary.get_geometry()
                target_height = min(800, int(0.85 * geo.height))
            else:
                target_height = 800
            self._win.set_default_size(WINDOW_WIDTH, target_height)
            
            self.notebook = Gtk.Notebook()
            self.notebook.set_margin_start(MARGIN)
            self.notebook.set_margin_end(MARGIN)
            self.notebook.set_margin_top(MARGIN)
            self.notebook.set_margin_bottom(MARGIN)
            
            outer_scroll = Gtk.ScrolledWindow()
            outer_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            outer_scroll.set_hexpand(True)
            outer_scroll.set_vexpand(True)
            outer_scroll.set_child(self.notebook)
            self._win.set_child(outer_scroll)
            
            # Tab 1: Controls
            tab1_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            self.notebook.append_page(tab1_box, Gtk.Label(label="Controls"))
            
            # Top message window
            self.selected_file_label = Gtk.TextView()
            self.selected_file_label.set_editable(False)
            self.selected_file_label.set_wrap_mode(Gtk.WrapMode.CHAR)
            self.selected_file_label.get_buffer().set_text("No file selected.")
            self.selected_file_label.set_hexpand(True)
            self.selected_file_label.set_vexpand(True)  # so it can grow inside the scroller
            self.message_scrolled_window = Gtk.ScrolledWindow()
            self.message_scrolled_window.set_size_request(WINDOW_WIDTH-2*MARGIN, 150)
            self.message_scrolled_window.set_hexpand(True)
            self.message_scrolled_window.set_vexpand(True)
            self.message_scrolled_window.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
            self.message_scrolled_window.set_child(self.selected_file_label)  # (no .add in GTK4)
            tab1_box.append(self.message_scrolled_window)
            
            # Bottom file log window (GTK4 ColumnView)
            class LogEntry(GObject.GObject):
                filename = GObject.Property(type=str, default="")
                message  = GObject.Property(type=str, default="")
                def __init__(self, filename="", message=""):
                    super().__init__(); self.filename, self.message = filename, message
            def _text_col(title, getter, *, fixed_width=None, wrap=False):
                fac = Gtk.SignalListItemFactory()
                fac.connect("setup", lambda f, li: li.set_child(Gtk.Label(xalign=0)))
                def bind(f, li):
                    lbl = li.get_child(); it = li.get_item()
                    txt = "" if it is None else getter(it)
                    lbl.set_text(txt)
                    if wrap:
                        lbl.set_wrap(True); lbl.set_wrap_mode(Pango.WrapMode.WORD_CHAR); lbl.set_ellipsize(Pango.EllipsizeMode.NONE); lbl.set_hexpand(True)
                    else:
                        lbl.set_wrap(False); lbl.set_ellipsize(Pango.EllipsizeMode.END)
                fac.connect("bind", bind)
                col = Gtk.ColumnViewColumn(title=title, factory=fac); col.set_resizable(True)
                if fixed_width is not None: col.set_fixed_width(int(fixed_width))
                return col
            self.LogEntry = LogEntry
            self.filelogstore = Gio.ListStore(item_type=LogEntry)
            selection = Gtk.SingleSelection(model=self.filelogstore)
            self.treeview = Gtk.ColumnView(model=selection)
            fn_col = _text_col("Filename", lambda it: it.filename, wrap=False,
                               fixed_width=(WINDOW_WIDTH-2*MARGIN)*0.49)
            msg_col = _text_col("Message",  lambda it: it.message,  wrap=True)
            self.treeview.append_column(fn_col)
            self.treeview.append_column(msg_col)
            msg_col.set_expand(True)
            self.file_log_scrolled_window = Gtk.ScrolledWindow()
            self.file_log_scrolled_window.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
            self.file_log_scrolled_window.set_size_request(WINDOW_WIDTH-2*MARGIN, 350)
            self.file_log_scrolled_window.set_hexpand(True); self.file_log_scrolled_window.set_vexpand(True)
            self.file_log_scrolled_window.set_child(self.treeview)
            self.maxlsrows = 100
            def _on_items_changed(model, pos, removed, added):
                n = model.get_n_items()
                if n > self.maxlsrows:
                    for _ in range(n - self.maxlsrows): model.remove(0)
                vadj = self.file_log_scrolled_window.get_vadjustment()
                if vadj: vadj.set_value(vadj.get_upper() - vadj.get_page_size())
            self.filelogstore.connect("items-changed", _on_items_changed)
            tab1_box.append(self.file_log_scrolled_window)

            # Separator
            separator = Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL)
            tab1_box.append(separator)
            
            # Watch/write directories, in a grid so the chain-link button
            # can sit between their labels and span both rows
            dir_grid = Gtk.Grid(column_spacing=6, row_spacing=10)
            watch_file_chooser_label = Gtk.Label(label="Watch directory", xalign=0.5)
            watch_file_chooser_label.set_width_chars(LABEL_WIDTH)
            watch_file_chooser_label.set_margin_end(4)
            self.watch_dir_button = Gtk.Button()
            self.watch_dir_button.set_hexpand(True)
            self.watch_dir_button.set_halign(Gtk.Align.FILL)
            self.watch_dir_button.add_css_class("path-button")  # CSS class for min-width override
            self._watch_dir_lbl = Gtk.Label(xalign=0.0)
            self._watch_dir_lbl.set_single_line_mode(True)
            self._watch_dir_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            self._watch_dir_lbl.set_hexpand(True)
            watch_dir_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            watch_dir_box.append(Gtk.Image.new_from_icon_name("folder"))
            watch_dir_box.append(self._watch_dir_lbl)
            self.watch_dir_button.set_child(watch_dir_box)
            self.watch_dir_path = input_options.watchdir
            self._watch_dir_lbl.set_text(dir_display_name(self.watch_dir_path)
                                       or "Choose watch directory")
            self.watch_dir_button.set_tooltip_text(self.watch_dir_path or "")
            self.watch_dir_button.connect("clicked", self.watch_dir_clicked)
            dir_grid.attach(watch_file_chooser_label, 0, 0, 1, 1)
            # Fused toggle for watching the directory's subfolders too
            watch_row_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
            watch_row_box.add_css_class("linked")
            watch_row_box.set_hexpand(True)
            watch_row_box.append(self.watch_dir_button)
            self.subdirs_button = Gtk.ToggleButton()
            self.subdirs_button.set_tooltip_text("Also watch subfolders")
            self.subdirs_button.set_active(watch_subdirs())
            self.set_subdirs_icon()
            self.subdirs_button.connect("toggled", self.subdirs_toggled)
            watch_row_box.append(self.subdirs_button)
            dir_grid.attach(watch_row_box, 1, 0, 1, 1)

            # Write directory
            write_file_chooser_label = Gtk.Label(label="Write directory", xalign=0.5)
            write_file_chooser_label.set_width_chars(LABEL_WIDTH)
            write_file_chooser_label.set_margin_end(4)
            self.write_dir_button = Gtk.Button()               # no 'label=' here
            self.write_dir_button.set_hexpand(True)
            self.write_dir_button.set_halign(Gtk.Align.FILL)
            self.write_dir_button.add_css_class("path-button") # we will use CSS below
            self._write_dir_lbl = Gtk.Label(xalign=0.0)
            self._write_dir_lbl.set_single_line_mode(True)
            self._write_dir_lbl.set_ellipsize(Pango.EllipsizeMode.END)
            self._write_dir_lbl.set_hexpand(True)
            write_dir_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            write_dir_box.append(Gtk.Image.new_from_icon_name("folder"))
            write_dir_box.append(self._write_dir_lbl)
            self.write_dir_button.set_child(write_dir_box)
            self.write_dir_path = input_options.writedir
            self._write_dir_lbl.set_text(dir_display_name(self.write_dir_path)
                                       or "Choose write directory")
            self.write_dir_button.set_tooltip_text(self.write_dir_path or "")
            self.write_dir_button.connect("clicked", self.write_dir_clicked)
            dir_grid.attach(write_file_chooser_label, 0, 1, 1, 1)
            dir_grid.attach(self.write_dir_button, 1, 1, 1, 1)

            # Chain link: while active, changing either directory changes both
            self.link_dirs_button = Gtk.ToggleButton()
            _linkpb = link_icon_pixbuf(28)
            if _linkpb is not None:
                _linkimg = Gtk.Picture.new_for_paintable(Gdk.Texture.new_for_pixbuf(_linkpb))
                self.link_dirs_button.set_child(_linkimg)
            else:
                self.link_dirs_button.set_icon_name("insert-link-symbolic")
            self.link_dirs_button.set_tooltip_text("Keep the watch and write directories the same")
            self.link_dirs_button.set_has_frame(False)
            self.link_dirs_button.set_valign(Gtk.Align.CENTER)
            self.link_dirs_button.set_active(dirs_initially_linked())
            self.link_dirs_button.connect("toggled", self.link_dirs_toggled)
            self.link_dirs_button.add_css_class("link-button")
            self.link_dirs_button.set_margin_end(6)
            dir_grid.attach(self.link_dirs_button, 2, 0, 1, 2)
            tab1_box.append(dir_grid)
            
            # Export all button
            self.ea_button = Gtk.Button(label="Export all")
            self.ea_button.connect("clicked", self.export_all_clicked)
            tab1_box.append(self.ea_button)
            
            # Export file button
            self.ef_button = Gtk.Button(label="Export file")
            self.ef_button.connect("clicked", self.export_file_clicked)
            tab1_box.append(self.ef_button)
            
            # Exit button
            self.exit_button = Gtk.Button(label="Exit")
            self.exit_button.connect("clicked", self.exit_clicked)
            tab1_box.append(self.exit_button)
            self._win.connect("close-request", self.close_requested)
            
            # Tab 2: Options (GTK 4)
            tab2_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            tab2_box.set_margin_start(10)
            tab2_box.set_margin_end(10)
            tab2_box.set_margin_top(10)
            tab2_box.set_margin_bottom(10)
            self.notebook.append_page(tab2_box, Gtk.Label(label="Options"))
            self._build_options_tab(tab2_box)
            
            def print_fn(*args, **kwargs):
                self.print_text(args[0])
                print(*args, **kwargs)
            global mprint
            mprint = print_fn
            for p in init_prints:
                mprint(p)

        def exit_clicked(self, *_args):
            self.close_requested()
            self._win.close()             # closes the window
        
        def close_requested(self, *args):
            self.ct.stopped = True
            return False

        def set_subdirs_icon(self):
            on = self.subdirs_button.get_active()
            try:
                from gi.repository import GdkPixbuf
                theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
                ipath = theme.lookup_icon("folder", None, 16, 1,
                                          Gtk.TextDirection.NONE, 0).get_file().get_path()
                base = GdkPixbuf.Pixbuf.new_from_file_at_size(ipath, 16, 16)
                img = Gtk.Image.new_from_paintable(
                    Gdk.Texture.new_for_pixbuf(subdirs_icon_pixbuf(base, on)))
                img.set_pixel_size(20)
                self.subdirs_button.set_child(img)
            except Exception:
                self.subdirs_button.set_icon_name("folder")

        def subdirs_toggled(self, widget):
            # The watcher thread restarts itself when this changes
            input_options.watchsubdirs = widget.get_active()
            self.set_subdirs_icon()
            update_batch_from_options()

        def set_watch_dir(self, folder):
            self.watch_dir_path = folder
            if getattr(self, "_watch_dir_lbl", None):
                self._watch_dir_lbl.set_text(dir_display_name(folder)
                                           or "Choose watch directory")
                self.watch_dir_button.set_tooltip_text(folder or "")
            self.ct.watchdir = folder
            input_options.watchdir = folder

        def set_write_dir(self, folder):
            self.write_dir_path = folder
            if getattr(self, "_write_dir_lbl", None):
                self._write_dir_lbl.set_text(dir_display_name(folder)
                                           or "Choose write directory")
                self.write_dir_button.set_tooltip_text(folder or "")
            self.ct.writedir = folder
            input_options.writedir = folder

        def link_dirs_toggled(self, widget):
            """Turning the link on makes the write directory adopt the watch one."""
            if not widget.get_active():
                return
            if self.watch_dir_path and self.watch_dir_path != self.write_dir_path:
                self.set_write_dir(self.watch_dir_path)
                self.ct.nf = True
                update_batch_from_options()

        def watch_dir_clicked(self, _btn):
            dlg = Gtk.FileDialog(title="Choose watch directory")
            if self.watch_dir_path:
                try:
                    dlg.set_initial_folder(Gio.File.new_for_path(self.watch_dir_path))
                except Exception:
                    pass
            def _done(dialog, result):
                try:
                    folder = dialog.select_folder_finish(result)
                except GLib.Error:
                    return
                if not folder:
                    return
                self.set_watch_dir(folder.get_path())
                self.ct.nf = True
                if self.link_dirs_button.get_active():
                    self.set_write_dir(self.watch_dir_path)
                update_batch_from_options()
            dlg.select_folder(self._win, None, _done)
    
        def write_dir_clicked(self, _btn):
            dlg = Gtk.FileDialog(title="Choose write directory")
            if self.write_dir_path:
                try:
                    dlg.set_initial_folder(Gio.File.new_for_path(self.write_dir_path))
                except Exception:
                    pass
            def _done(dialog, result):
                try:
                    folder = dialog.select_folder_finish(result)
                except GLib.Error:
                    return
                if not folder:
                    return
                self.set_write_dir(folder.get_path())
                self.ct.nf = True
                if self.link_dirs_button.get_active():
                    self.set_watch_dir(self.write_dir_path)
                update_batch_from_options()
            dlg.select_folder(self._win, None, _done)
        
        def export_all_clicked(self, _btn):
            self.ct.ea = True
        
        def export_file_clicked(self, _btn):
            # GTK 4: use FileDialog (async) instead of FileChooserNative
            dlg = Gtk.FileDialog(title="Please choose a file")
            start_dir = getattr(self, "watch_dir_path", None)
            if start_dir:
                try:
                    dlg.set_initial_folder(Gio.File.new_for_path(start_dir))
                except Exception:
                    pass
            def _on_done(dialog, result):
                try:
                    gfile = dialog.open_finish(result)
                except GLib.Error:
                    return  # cancelled or error
                if not gfile:
                    return
                path = gfile.get_path()
                if not path:
                    return
                if path.lower().endswith((".svg", ".docx", ".pptx", ".one")):
                    self.ct.selectedfile = path
                    self.ct.es = True
                else:
                    # Optional: show a simple info dialog/toast if non-SVG selected
                    pass
            dlg.open(self._win, None, _on_done)
            
        def print_text(self, text):
            def _do():
                lns = text.splitlines()
                tor = [] 
                for ln in lns:
                    if text.startswith("Exception") or not ln_is_file(ln):
                        continue
                    key, val = [v.strip() for v in ln.split(":", 1)]
                    if key or val:
                        # Append to GTK4 model (Gio.ListStore of LogEntry)
                        self.filelogstore.append(self.LogEntry(filename=key, message=val))
                        tor.append(ln)
                # Remaining text goes to the top TextView
                rem = [item for item in lns if item not in tor]
                txt = "\n".join(rem)
                if txt:
                    buf = self.selected_file_label.get_buffer()
                    start, end = buf.get_bounds()
                    if buf.get_text(start, end, False) == "No file selected.":
                        buf.set_text("")
                    buf.insert(buf.get_end_iter(), txt + "\n")
                return False  # stop idle
            GLib.idle_add(_do)
            
        def _build_options_tab(self, parent: Gtk.Box):
            css = Gtk.CssProvider()
            css.load_from_data(b".label-bold { font-weight: bold; } "
                               b".link-button { padding: 3px; min-width: 0px; min-height: 0px; } "
                               b".path-button { min-width: 0px; } "
                               # GTK 3's sizes for list rows, check buttons and spin buttons
                               b"columnview > listview > row > cell { padding: 3px 6px 3px 4px; } "
                               b"checkbutton { padding-top: 2px; padding-bottom: 2px; } "
                               b"spinbutton > text { min-width: 30px; padding-left: 8px; padding-right: 8px; }")
            Gtk.StyleContext.add_provider_for_display(
                Gdk.Display.get_default(), css, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )
        
            def _hdr(text):
                lbl = Gtk.Label(label=text, xalign=0.0)
                lbl.add_css_class("label-bold")
                return lbl

            def _add(widget, pad):
                # Like GTK 3's pack_start, which pads above and below
                widget.set_margin_top(pad)
                widget.set_margin_bottom(pad)
                parent.append(widget)
        
            # Generic binders to consolidate callbacks
            def _bind_check(btn: Gtk.CheckButton, attr: str):
                btn.set_active(bool(getattr(input_options, attr)))
                def _on_toggle(b):
                    setattr(input_options, attr, b.get_active())
                    update_batch_from_options()
                btn.connect("toggled", _on_toggle)
        
            def _bind_spin(spin: Gtk.SpinButton, attr: str, *, as_int: bool = False):
                # initialize from model
                val = getattr(input_options, attr)
                spin.set_value(float(val))
                def _on_change(s):
                    v = s.get_value_as_int() if as_int else s.get_value()
                    setattr(input_options, attr, v)
                    update_batch_from_options()
                spin.connect("value-changed", _on_change)
        
            def _bind_combo_active_id(combo: Gtk.ComboBoxText, attr: str, *, to_int: bool = True):
                # assumes IDs are strings like "1", "2", ...
                cur = getattr(input_options, attr, 1)
                try:
                    combo.set_active_id(str(int(cur)))
                except Exception:
                    combo.set_active(0)
                def _on_change(c):
                    val = c.get_active_id()
                    if val is None:
                        return
                    setattr(input_options, attr, int(val) if to_int else val)
                    update_batch_from_options()
                combo.connect("changed", _on_change)
        
            # --- Formats to export ---
            _add(_hdr("Formats to export"), 5)
            export_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            _add(export_row, 10)
        
            # left column: format checkboxes
            fmt_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            fmt_col.set_hexpand(True)
            export_row.append(fmt_col)
        
            self.pdf_check = Gtk.CheckButton(label="PDF")
            self.png_check = Gtk.CheckButton(label="PNG")
            self.emf_check = Gtk.CheckButton(label="EMF")
            self.svg_check = Gtk.CheckButton(label="Plain SVG")
        
            for w in (self.pdf_check, self.png_check, self.emf_check, self.svg_check):
                fmt_col.append(w)
        
            _bind_check(self.pdf_check, "usepdf")
            _bind_check(self.png_check, "usepng")
            _bind_check(self.emf_check, "useemf")
            _bind_check(self.svg_check, "usepsvg")
        
            # right column: DPI
            dpi_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            export_row.append(dpi_col)
            dpi_col.append(Gtk.Label(label="Rasterization DPI"))
        
            dpi_adj = Gtk.Adjustment(
                value=float(getattr(input_options, "dpi", 300)),
                lower=1, upper=10000, step_increment=1, page_increment=10, page_size=0
            )
            self.dpi_spin = Gtk.SpinButton(adjustment=dpi_adj, digits=0)
            dpi_col.append(self.dpi_spin)
            _bind_spin(self.dpi_spin, "dpi", as_int=True)
        
            # --- Embedded image handling ---
            _add(_hdr("Embedded image handling"), 5)
            self.crop_check = Gtk.CheckButton(label="Crop and resample images?")
            _add(self.crop_check, 5)
            _bind_check(self.crop_check, "imagemode2")
        
            # --- Other options ---
            _add(_hdr("Other options"), 5)
            other_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            _add(other_row, 10)
        
            left_other = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            left_other.set_hexpand(True)
            other_row.append(left_other)
        
            self.convert_text_check = Gtk.CheckButton(label="Convert text to paths")
            self.prevent_thin_lines_check = Gtk.CheckButton(label="Prevent thin line enhancement")
            self.convert_strokes_check = Gtk.CheckButton(label="Convert all strokes to paths")
            self.transparent_back_check = Gtk.CheckButton(label="Add transparent backing rectangle")
            self.darkmode_check = Gtk.CheckButton(label="Convert to dark mode")
        
            for w in (
                self.convert_text_check,
                self.prevent_thin_lines_check,
                self.convert_strokes_check,
                self.transparent_back_check,
                self.darkmode_check,
            ):
                left_other.append(w)
        
            _bind_check(self.convert_text_check, "texttopath")
            _bind_check(self.prevent_thin_lines_check, "thinline")
            _bind_check(self.convert_strokes_check, "stroketopath")
            _bind_check(self.transparent_back_check, "backingrect")
            _bind_check(self.darkmode_check, "darkmode")
        
            right_other = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            other_row.append(right_other)
            right_other.append(Gtk.Label(label="Extra margin (mm)"))
        
            margin_adj = Gtk.Adjustment(
                value=float(getattr(input_options, "margin", 0.0)),
                lower=0.0, upper=10.0, step_increment=0.1, page_increment=1.0, page_size=0
            )
            self.extra_margin_spin = Gtk.SpinButton(adjustment=margin_adj, digits=1)
            right_other.append(self.extra_margin_spin)
            _bind_spin(self.extra_margin_spin, "margin", as_int=False)
        
            # --- PDF options ---
            _add(_hdr("PDF options"), 5)
            self.omit_text_check = Gtk.CheckButton(label="Omit text in PDF and create LaTeX file")
            _add(self.omit_text_check, 5)
            _bind_check(self.omit_text_check, "latexpdf")
        
            # --- Finalizer options ---
            _add(_hdr("Office document finalizer"), 0)
            self.finalizer_combo = Gtk.ComboBoxText()
            # IDs match stored int values for simple binding
            self.finalizer_combo.append("1", "Do not finalize")
            self.finalizer_combo.append("2", "Embed linked images")
            self.finalizer_combo.append("3", "Embed and convert SVGs to PNGs")
            self.finalizer_combo.append("4", "Embed and delete backup PNGs")
            self.finalizer_combo.append("5", "Convert to PDF using Microsoft Office")
            self.finalizer_combo.append("6", "Convert to PDF using LibreOffice")
            _bind_combo_active_id(self.finalizer_combo, "finalizermode", to_int=True)
            _add(self.finalizer_combo, 1)

    app = AutoExporterApp(fc)
    fc.start()
    app.run()

else:
    try:
        import tkinter
        import tkinter.filedialog  # submodule isn't pulled in by 'import tkinter'

        promptstring = ("\nEnter D to change directories, R to change DPI, F to"
        " export a file, A to export all now, and Q to quit: ")
        hastkinter = True
    except:
        promptstring = "\nEnter A to export all now, R to change DPI, and Q to quit: "
        hastkinter = False

    if platform.system().lower() == "darwin":
        mprint(" ")
    elif platform.system().lower() == "windows":
        # Disable QuickEdit, which I think causes the occasional freezes
        # From https://stackoverflow.com/questions/37500076/
        #      how-to-enable-windows-console-quickedit-mode-from-python
        def quickedit(enabled=1):
            import ctypes

            """
            Enable or disable quick edit mode to prevent system hangs,
            sometimes when using remote desktop
            Param (Enabled)
            enabled = 1(default), enable quick edit mode in python console
            enabled = 0, disable quick edit mode in python console
            """
            # -10 is input handle => STD_INPUT_HANDLE (DWORD) -10 | 
            # https://docs.microsoft.com/en-us/windows/console/getstdhandle
            # default = (0x4|0x80|0x20|0x2|0x10|0x1|0x40|0x200)
            # 0x40 is quick edit, #0x20 is insert mode
            # 0x8 is disabled by default
            # https://docs.microsoft.com/en-us/windows/console/setconsolemode
            kernel32 = ctypes.windll.kernel32
            if enabled:
                kernel32.SetConsoleMode(
                    kernel32.GetStdHandle(-10),
                    (0x4 | 0x80 | 0x20 | 0x2 | 0x10 | 0x1 | 0x40 | 0x100),
                )
                # mprint("Console Quick Edit Enabled")
            else:
                kernel32.SetConsoleMode(
                    kernel32.GetStdHandle(-10),
                    (0x4 | 0x80 | 0x20 | 0x2 | 0x10 | 0x1 | 0x00 | 0x100),
                )
                # mprint("Console Quick Edit Disabled")

        quickedit(0)  # Disable quick edit in terminal
   
    for p in init_prints:
        mprint(p)

    def Get_Directories():
        root = tkinter.Tk()
        root.geometry("1x1")
        root.lift()
        root.overrideredirect(1)
        mprint("Select a directory to watch")
        watchdir = tkinter.filedialog.askdirectory(title="Select a directory to watch")
        root.destroy()
        if watchdir == "":
            raise
        root = tkinter.Tk()
        root.geometry("1x1")
        root.lift()
        root.overrideredirect(1)
        mprint("Select a directory to write to")
        writedir = tkinter.filedialog.askdirectory(
            title="Select a directory to write to"
        )
        root.destroy()
        if writedir == "":
            raise
        return watchdir, writedir

    def Get_File(initdir):
        root = tkinter.Tk()
        root.geometry("1x1")
        root.lift()
        root.overrideredirect(1)
        mprint("Select a file to export")
        selectedfile = tkinter.filedialog.askopenfile(title="Select a file")
        root.destroy()
        selectedfile.close()
        return selectedfile.name


    if fc.watchdir is None or fc.writedir is None:
        fc.watchdir, fc.writedir = Get_Directories()
    fc.start()
    while fc.nf:  # wait until it's done initializing
        time.sleep(0.05)  # sleep, not spin: a busy-wait starves fc's thread
    t2 = PromptThread()
    t2.start()
    keeprunning = True
    while keeprunning:
        if not (t2.is_alive()):
            if t2.ui in ["Q", "q"]:
                fc.stopped = True
                keeprunning = False
            elif t2.ui in ["D", "d"]:
                if hastkinter:
                    try:
                        fc.watchdir, fc.writedir = Get_Directories()
                        fc.nf = True
                    except:
                        pass
            elif t2.ui in ["R", "r"]:
                input_options.dpi = int(input("Enter new rasterization DPI: "))
            elif t2.ui in ["A", "a"]:
                fc.ea = True
            elif t2.ui in ["F", "f"]:
                if hastkinter:
                    try:
                        fc.selectedfile = Get_File(fc.watchdir)
                        fc.es = True
                    except:
                        pass
            elif t2.ui in ["#"]:
                fc.dm = True
                # entering # starts an infinite export loop in the current dir
                fc.ea = True
            else:
                mprint("Invalid input!")
            if keeprunning:
                t2 = PromptThread()
                t2.start()
                fc.promptpending = True
        time.sleep(0.05)  # sleep, not spin, so the input() thread can run

    # On macOS close the terminal we opened
    # https://superuser.com/questions/158375/
    # how-do-i-close-the-terminal-in-osx-from-the-command-line
    if platform.system().lower() == "darwin":
        os.system(
            "osascript -e 'tell application \"Terminal\" to close first window' & exit"
        )