#!/usr/bin/env python
# coding=utf-8
#
# Copyright (c) 2023 David Burghoff <burghoff@utexas.edu>
#
# Functions modified from Inkex were made by
#                    Martin Owens <doctormo@gmail.com>
#                    Sergei Izmailov <sergei.a.izmailov@gmail.com>
#                    Thomas Holder <thomas.holder@schrodinger.com>
#                    Jonathan Neuhauser <jonathan.neuhauser@outlook.com>
# Functions modified from Deep_Ungroup made by Nikita Kitaev
#
# This program is free software; you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation; either version 2 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program; if not, write to the Free Software
# Foundation, Inc., 51 Franklin Street, Fifth Floor, Boston, MA  02110-1301, USA.

# Locate the installed Inkex so we can assess the version. Do not import!
# (Last entry on sys.path wins, same as pkgutil.iter_importers would give.)
import sys, os

installed_inkex = None
for p in sys.path:
    cand = os.path.join(p or os.getcwd(), "inkex", "__init__.py")
    if os.path.isfile(cand):
        installed_inkex = cand

# Import the packaged version of Inkex (currently v1.3.0)
inkex_to_use = "inkex1_3_0"
si_dir = os.path.dirname(os.path.realpath(__file__))  # my install location
sys.path.insert(0, os.path.join(si_dir, inkex_to_use))
sys.path.insert(1, os.path.join(si_dir, inkex_to_use, "site-packages"))

# Serve everything below from a bytecode cache and defer numpy, cssselect and
# traceback until first use (see fastimport)
import fastimport

fastimport.install(si_dir)
import inkex

# For SI we override Inkex's Style with a modified version, Style0
# To do this we import Style0, then replace inkex.Style with it
import styles0

inkex.Style = styles0.Style0
# Next we make sure we have the text submodule
sys.path.append(
    os.path.join(si_dir, inkex_to_use, "site-packages", "python_fontconfig")
)
import inkex.text  # noqa
import speedups  # noqa

from inkex import Style
from inkex.text.cache import BaseElementCache

from inkex.text.utils import (
    composed_width,
    unique,
    isrectangle,
    tags,
    bbox,
    ipx,
)

from inkex import Tspan, Transform, Path, PathElement, BaseElement
from applytransform_mod import fuseTransform
import lxml, math, re, os, random, sys
from functools import lru_cache

# Parsed Inkex version, with extension back to v0.92.4
if not hasattr(inkex, "__version__"):
    try:
        tmp = BaseElement.unittouu  # introduced in 1.1
        inkex.__version__ = "1.1.0"
    except:
        try:
            from inkex.paths import Path, CubicSuperPath  # noqa

            inkex.__version__ = "1.0.0"
        except:
            inkex.__version__ = "0.92.4"
inkex.vparse = lambda x: [int(v) for v in x.split(".")]  # type: ignore
inkex.ivp = inkex.vparse(inkex.__version__)  # type: ignore


# Returns non-comment children
def list2(el):
    return [k for k in list(el) if not (k.tag == ctag)]


EBget = lxml.etree.ElementBase.get
EBset = lxml.etree.ElementBase.set

def count_callers():
    import inspect

    caller_frame = inspect.stack()[2]
    filename = caller_frame.filename
    line_number = caller_frame.lineno
    lstr = f"{filename} at line {line_number}"
    global callinfo
    try:
        callinfo
    except:
        callinfo = dict()
    if lstr in callinfo:
        callinfo[lstr] += 1
    else:
        callinfo[lstr] = 1

# Discover the version of Inkex installed, NOT the version packaged with SI
if installed_inkex is not None:
    with open(installed_inkex, "r") as file:
        content = file.read()
    match = re.search(r'__version__\s*=\s*"(.*?)"', content)
    vstr = match.group(1) if match else "1.0.0"
    if vstr == "1.2.0":  # includes 1.2.0, 1.2.1, 1.2.2
        extpy = os.path.join(os.path.dirname(installed_inkex), "extensions.py")
        with open(extpy, "r") as file:
            content = file.read()
        match = re.search(r"Pattern", content)  # appeared in 1.2.2
        if match:
            vstr = "1.2.2"
else:
    # No installed Inkex, probably not called by Inkscape
    vstr = inkex.__version__

inkex.installed_ivp = inkex.vparse(vstr)  # type: ignore
inkex.installed_haspages = inkex.installed_ivp[0] >= 1 and inkex.installed_ivp[1] >= 2

# On v1.1-1.2.1 gi produces an error for some reason that is actually fine
if (
    sys.platform == "win32"
    and inkex.installed_ivp[0:2] == [1, 1]
    or (inkex.installed_ivp[0:2] == [1, 2] and inkex.installed_ivp[2] < 2)
):
    from inkex.text.font_properties import PangoRenderer
    if PangoRenderer().HASPANGOFT2:
        from gi.repository import GLib

        def custom_log_writer(log_domain, log_level, message, user_data):
            return GLib.LogWriterOutput.UNHANDLED

        GLib.log_set_writer_func(custom_log_writer, None)


# Patch macOS bug on Inkscape 1.4.3 and 1.4.4
# https://gitlab.com/inkscape/inkscape/-/work_items/6250
if sys.platform == "darwin":
    import importlib.machinery

    class _PatchedSourceLoader:
        def __init__(self, src, origin):
            self.src, self.origin = src, origin

        def create_module(self, spec):
            return None  # default module creation

        def exec_module(self, module):
            exec(compile(self.src, self.origin, "exec"), module.__dict__)

    class _GioUnixOverrideFinder:
        NAME = "gi.overrides.GioUnix"
        OLD = "< (2, 86):"
        NEW = '< (2, 86) and hasattr(GioUnix, "DesktopAppInfo"):'

        def find_spec(self, fullname, path, target=None):
            if fullname != self.NAME:
                return None
            real = importlib.machinery.PathFinder.find_spec(fullname, path)
            try:
                with open(real.origin, encoding="utf-8") as f:
                    src = f.read()
            except (AttributeError, TypeError, OSError):
                return None  # not found or unreadable: leave it to the normal import
            if self.OLD not in src:
                return None  # already fixed upstream: use the real file as-is
            loader = _PatchedSourceLoader(src.replace(self.OLD, self.NEW, 1), real.origin)
            return importlib.machinery.ModuleSpec(fullname, loader, origin=real.origin)

    sys.meta_path.insert(0, _GioUnixOverrideFinder())

# Replace an element with another one
# Puts it in the same location, update the cache dicts
def replace_element(el1, el2):
    # replace el1 with el2
    myp = el1.getparent()
    myi = list(myp).index(el1)
    myp.insert(myi + 1, el2)

    newid = el1.get_id()
    oldid = el2.get_id()

    el1.delete()
    el2.set_id(newid)
    el2.croot.iddict.add(el2)
    el2.croot.cssdict.dupe_entry(oldid, newid)


# For style components that are a list (stroke-dasharray), calculate
# the true size reported by Inkscape, inheriting any styles/transforms
def listsplit(x):
    # split list on commas or spaces
    return [ipx(v) for v in re.split("[ ,]", x) if v]


def composed_list(el, comp):
    cs = el.cspecified_style
    ct = el.ccomposed_transform
    sc = cs.get(comp)
    if sc == "none":
        return "none", None
    elif sc is not None:
        sv = listsplit(sc)
        sf = math.sqrt(abs(ct.a * ct.d - ct.b * ct.c))
        sv = [x * sf for x in sv]
        return sv, sf
    else:
        return None, None


# Unit parser and renderer
def uparse(str):
    if str is not None:
        uv = inkex.units.parse_unit(str, default_unit=None)
        return uv[0], uv[1]
    else:
        return None, None


def urender(v, u):
    if v is not None:
        if u is not None:
            return inkex.units.render_unit(v, u)
        else:
            return str(v)
    else:
        return None


# Get points of a path, element, or rectangle in the global coordinate system
def get_points(el, irange=None):
    pth = el.cpath.to_absolute()
    if irange is not None:
        pnew = Path()
        for ii in range(irange[0], irange[1]):
            pnew.append(pth[ii])
        pth = pnew
    pts = list(pth.end_points)

    ct = el.ccomposed_transform

    xs = []
    ys = []
    for p in pts:
        p = ct.apply_to_point(p)
        xs.append(p.x)
        ys.append(p.y)
    return xs, ys


# Unlinks clones and composes transform/clips/etc, along with descendants
def unlink2(el):
    if el.tag == usetag:
        useel = el.get_link("xlink:href")
        if useel is not None:
            d = useel.duplicate()

            # xy translation treated as a transform (applied first, then clip/mask, then full xform)
            tx = EBget(el, "x")
            ty = EBget(el, "y")
            if tx is None:
                tx = 0
            if ty is None:
                ty = 0
            # order: x,y translation, then clip/mask, then transform
            compose_all(
                d,
                None,
                None,
                Transform("translate(" + str(tx) + "," + str(ty) + ")"),
                None,
            )
            compose_all(
                d,
                el.get_link("clip-path", llget=True),
                el.get_link("mask", llget=True),
                el.ctransform,
                el.ccascaded_style,
            )
            replace_element(el, d)
            d.set("unlinked_clone", True)
            for k in d.iterdescendants('*'):  # iterdescendants skips self
                unlink2(k)

            # To match Unlink Clone behavior, convert Symbol to Group
            if isinstance(d, (inkex.Symbol)):
                g = group(list(d))
                ungroup(d)
                d = g
            return d
        else:
            # Clone of missing object, delete
            el.delete()
            return None
    else:
        return el


# unungroupable = (NamedView, Defs, Metadata, ForeignObject, lxml.etree._Comment)
unungroupable = tags((inkex.NamedView, inkex.Defs, inkex.Metadata, inkex.ForeignObject))
ctag = lxml.etree.Comment("").tag
unungroupable.add(ctag)

xmlspace = inkex.addNS("space", "xml")

def ungroup(g, removetextclip=False):
    # Ungroup a group, preserving style, clipping, and masking
    # Remove any comments
    if g.croot is not None:
        # The group's properties
        gtransform = g.ctransform
        gclip = g.get_link("clip-path", llget=True)
        gmask = g.get_link("mask", llget=True)
        gstyle = g.ccascaded_style
        gxmlspace = EBget(g,xmlspace)
        for el in reversed(list(g)):
            if el.tag == ctag:  # remove comments
                g.remove(el)
            if el.tag not in unungroupable:
                clippedout = compose_all(
                    el, gclip, gmask, gtransform, gstyle, removetextclip=removetextclip
                )
                if gxmlspace is not None and EBget(el,xmlspace) is None:
                    el.set('xml:space',gxmlspace)
                if clippedout:
                    el.delete()
                else:
                    g.addnext(el)
        if len(g) == 0:
            g.delete()


# Group a list of elements, placing the group in the location of the first element
def group(el_list, moveTCM=False):
    g = inkex.Group()
    if not el_list:
        return g
    myi = el_list[0].getparent().index(el_list[0])
    el_list[0].getparent().insert(myi + 1, g)
    for el in el_list:
        g.append(el)

    # If moveTCM is set and are grouping one element, move transform/clip/mask to group
    # Handy for adding and properly composing transforms/clips/masks
    if moveTCM and len(el_list) == 1:
        g.ctransform = el.ctransform
        el.ctransform = None
        g.set_link("clip-path", el.get("clip-path"))
        el.set_link("clip-path", None)
        g.set_link("mask", el.get("mask"))
        el.set_link("mask", None)
        # A clip/mask the element gets from a CSS class would still apply;
        # override it with an id rule (see fix_css_clipmask)
        fix_css_clipmask(el)
        fix_css_clipmask(el, mask=True)
    return g


def deswitch(el):
    """Removes language switching"""
    lang = inkex.inkscape_system_info.language
    for k in reversed(list(el)):
        if k.get("systemLanguage", lang) != lang and len(el) > 1:
            # leave at least first element
            k.delete()
    for k in el[1:]:
        k.delete()
    if len(el) > 0:
        el[0].set("systemLanguage", None)
    ungroup(el)


# For composing a group's properties onto its children (also group-like objects like Uses)
Itmat = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0))


def compose_all(el, clip, mask, transform, style, removetextclip=False):
    if style is not None:  # style must go first since we may change it with CSS
        mysty = el.ccascaded_style
        compsty = style + mysty
        compsty["opacity"] = str(
            float(mysty.get("opacity", "1")) * float(style.get("opacity", "1"))
        )  # opacity accumulates at each layer
        el.cstyle = compsty

    if removetextclip and el.tag in ttags:
        el.set_link("clip-path", None)
        el.set_link("mask", None)
        cout = False
    else:
        if clip is not None:
            cout = merge_clipmask(el, clip)  # clip applied before transform, fix first
        if mask is not None:
            merge_clipmask(el, mask, mask=True)
        if clip is not None:
            fix_css_clipmask(el)
        if mask is not None:
            fix_css_clipmask(el, mask=True)

    if transform is not None and transform.matrix != Itmat:
        if el.ctransform is None or el.ctransform.matrix == Itmat:
            el.ctransform = transform
        else:
            el.ctransform = transform @ el.ctransform

    if clip is None:
        return False
    else:
        return cout


# If an element has clipping/masking specified in a stylesheet, this will override any attributes
# I think this is an Inkscape bug
# Fix by creating a style specific to my id that includes the new clipping/masking
def fix_css_clipmask(el, mask=False):
    cm = "clip-path" if not mask else "mask"
    svg = el.croot
    if svg is not None:
        mycss = svg.cssdict.get(el.get_id())
        val = el.get(cm) or "none"  # no attribute means no clip/mask
        if mycss is not None and mycss.get(cm) is not None and mycss.get(cm) != val:
            sty = el.croot.crootsty
            sty.text = (sty.text or "") + "\n#{0}{{{1}:{2}}}".format(
                el.get_id(), cm, val
            )
            mycss[cm] = val
    if el.cstyle.get(cm) is not None:  # also clear local style
        el.cstyle[cm] = None


def intersect_paths(ptha, pthb):
    # Intersect two rectangular paths. Could be generalized later
    ptsa = list(ptha.end_points)
    ptsb = list(pthb.end_points)
    x1c = max(min([p.x for p in ptsa]), min([p.x for p in ptsb]))
    x2c = min(max([p.x for p in ptsa]), max([p.x for p in ptsb]))
    y1c = max(min([p.y for p in ptsa]), min([p.y for p in ptsb]))
    y2c = min(max([p.y for p in ptsa]), max([p.y for p in ptsb]))
    w = x2c - x1c
    h = y2c - y1c
    if w > 0 and h > 0:
        return Path("M {},{} h {} v {} h {} Z".format(x1c, y1c, w, h, -w))
    else:
        return Path("")


usetag = inkex.Use.ctag

def compose_clips(el, ptha, pthb):
    newpath = intersect_paths(ptha, pthb)
    isempty = str(newpath) == ""

    if not (isempty):
        p = PathElement()
        el.getparent().append(p)
        p.set("d", newpath)
    el.delete()
    return isempty  # if clipped out, safe to delete element

def merge_clipmask(node, newclip, mask=False):
    # Modified from Deep Ungroup
    if newclip is not None:
        svg = node.croot
        cmstr = "mask" if mask else "clip-path"
        if node.ctransform is not None:
            # Clip-paths on nodes with a transform have the transform
            # applied to the clipPath as well, which we don't want.
            # Duplicate the new clip and apply node's inverse transform to its children.
            if newclip is not None:
                d = newclip.duplicate()
                if not (hasattr(svg, "newclips")):
                    svg.newclips = []
                svg.newclips.append(d)  # for later cleanup
                for k in d:
                    compose_all(k, None, None, -node.ctransform, None)
                newclip = d

        if newclip is not None:
            for k in newclip:
                if k.tag == usetag:
                    unlink2(k)
        oldclip = node.get_link(cmstr, llget=True)
        if oldclip is not None:
            # Existing clip is replaced by a duplicate, then apply new clip to children of duplicate
            for k in oldclip:
                if k.tag == usetag:
                    unlink2(k)

            d = oldclip.duplicate()
            if not (hasattr(svg, "newclips")):
                svg.newclips = []
            svg.newclips.append(d)  # for later cleanup
            node.set_link(cmstr, d.get_id(2))

            newclipisrect = False
            if newclip is not None and len(newclip) == 1:
                newclipisrect = isrectangle(newclip[0])

            couts = []
            for k in reversed(d):  # may be deleting, so reverse
                oldclipisrect = isrectangle(k)
                if newclipisrect and oldclipisrect and mask == False:
                    # For rectangular clips, we can compose them easily
                    # Since most clips are rectangles this semi-fixes the PDF clip export bug
                    newclippth = newclip[0].cpath.transform(
                        newclip[0].ctransform
                    )
                    oldclippth = k.cpath.transform(k.ctransform)
                    cout = compose_clips(k, newclippth, oldclippth)
                else:
                    cout = merge_clipmask(k, newclip, mask)
                couts.append(cout)
            cout = all(couts)

        if oldclip is None:
            node.set_link(cmstr, newclip.get_id(2))
            cout = False

        return cout


# A cached list of all descendants of an svg in order
# Currently only handles deletions appropriately
class dtree:
    def __init__(self, svg):
        ds, pts = svg.descendants2(True)
        self.ds = ds
        self.iids = {d: ii for ii, d in enumerate(ds)}  # desc. index by el
        iipts = {
            ptv: (ii, jj) for ii, pt in enumerate(pts) for jj, ptv in enumerate(pt)
        }
        self.range = [(ii, iipts[d][0]) for ii, d in enumerate(ds)]

    def iterel(self, el):
        try:
            eli = self.iids[el]
            for ii in range(self.range[eli][0], self.range[eli][1]):
                yield self.ds[ii]
        except:
            pass

    def delel(self, el):
        try:
            eli = self.iids[el]
            strt = self.range[eli][0]
            stop = self.range[eli][1]
            self.ds = self.ds[:strt] + self.ds[stop:]
            self.range = self.range[:strt] + self.range[stop:]
            N = stop - strt
            self.range = [
                (x - N if x > strt else x, y - N if y > strt else y)
                for x, y in self.range
            ]
            self.iids = {d: ii for ii, d in enumerate(self.ds)}  # desc. index by el
        except:
            pass


def get_cd2(svg):
    if not (hasattr(svg, "_cd2")):
        svg._cd2 = dtree(svg)
    return svg._cd2


def set_cd2(svg, sv):
    if sv is None and hasattr(svg, "_cd2"):
        delattr(svg, "_cd2")


inkex.SvgDocumentElement.cdescendants2 = property(get_cd2, set_cd2)


masktag = inkex.addNS("mask", "svg")
svgtag = inkex.SvgDocumentElement.ctag

unrendered = tags(
    (
        inkex.NamedView,
        inkex.Defs,
        inkex.Metadata,
        inkex.ForeignObject,
        inkex.Guide,
        inkex.ClipPath,
        inkex.StyleElement,
        Tspan,
        inkex.FlowRegion,
        inkex.FlowPara,
    )
)
unrendered.update(
    {
        masktag,
        inkex.addNS("title", "svg"),  # one of these otherwise sends the whole
        inkex.addNS("desc", "svg"),  # document to the Inkscape binary in BB2
        inkex.addNS("RDF", "rdf"),
        inkex.addNS("Work", "cc"),
        inkex.addNS("format", "dc"),
        inkex.addNS("type", "dc"),
    }
)


# the Inkscape binary
import threading

# Inkscape processes we run at once: resident shells (InkscapeShell) and
# one-shot launches (subprocess_repeat) each keep to this many
MAX_THREADS = 1 if sys.platform == "darwin" else 3


class _Slots:
    """Admission for up to n concurrent Inkscape launches. priority 0 is the
    default and the most urgent; a waiter only takes a free slot when no
    waiter with a smaller priority number is queued, so the Autoexporter's
    SVG exports go ahead of the finalizer's PNG conversions."""

    def __init__(self, n):
        self.n, self.busy, self.waiting = n, 0, []
        self.cv = threading.Condition()

    def acquire(self, priority=0):
        with self.cv:
            self.waiting.append(priority)
            try:
                while self.busy >= self.n or min(self.waiting) < priority:
                    self.cv.wait()
            finally:
                self.waiting.remove(priority)
            self.busy += 1
            self.cv.notify_all()  # others re-check now that the queue changed

    def release(self):
        with self.cv:
            self.busy -= 1
            self.cv.notify_all()


inkscape_slots = _Slots(MAX_THREADS)


def subprocess_repeat(argin, cwd=None, priority=0):
    """
    In the event of a timeout, repeats a subprocess call several times.

    Parameters:
        argin (list): The command and arguments to run in the subprocess.
        priority (int): 0 (default) goes ahead of any queued call with a
            larger number; see _Slots.

    Returns:
        CompletedProcess: The result from the subprocess call.
    """
    base_timeout = 60
    nattempts = 6
    import subprocess

    nfails = 0
    ntime = 0
    inkscape_slots.acquire(priority)  # held across the retries: one slot per call
    try:
        for i in range(nattempts):
            timeout = base_timeout * 2**i
            try:
                os.environ["SELF_CALL"] = "true"  # seems to be needed for 1.3
                proc = subprocess.run(
                    argin,
                    shell=False,
                    timeout=timeout,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    check=True, cwd=cwd
                )
                break
            except subprocess.TimeoutExpired:
                nfails += 1
                ntime += timeout
    finally:
        inkscape_slots.release()
    if nfails == nattempts:
        raise TimeoutError(
            "\nThe call to the Inkscape binary timed out "
            + str(nattempts)
            + " times in "
            + str(ntime)
            + " seconds.\n\n"
            + "This may be a temporary issue; try running the extension again."
        )
    else:
        return proc


# Sizes of a few files that change between Inkscape releases, used to read the
# installed release off its files instead of running the binary (inkex's
# __version__ only tracks the minor series, and is absent before 1.1.1). Text
# files are measured with CRLF folded to LF, since Windows builds from 1.3.2
# on ship them CRLF while macOS and Linux ship LF; binary files use their raw
# size. Generated from every official release from 1.0 to 1.4.4 and checked
# against the macOS builds.
INKSCAPE_RELEASE_PROBES = (
    'screens/start-welcome.png',
    'extensions/inkex/elements/_base.py',
    'ui/menus.xml',
)
INKSCAPE_RELEASE_TABLE = {
    (1, 0, 0): {'screens/start-welcome.png': None, 'extensions/inkex/elements/_base.py': 17487, 'ui/menus.xml': 12918},
    (1, 0, 1): {'screens/start-welcome.png': None, 'extensions/inkex/elements/_base.py': 20018, 'ui/menus.xml': 12895},
    (1, 0, 2): {'screens/start-welcome.png': None, 'extensions/inkex/elements/_base.py': 20018, 'ui/menus.xml': 12954},
    (1, 1, 0): {'screens/start-welcome.png': 64600, 'extensions/inkex/elements/_base.py': 21612, 'ui/menus.xml': 13570},
    (1, 1, 1): {'screens/start-welcome.png': 64600, 'extensions/inkex/elements/_base.py': 21612, 'ui/menus.xml': 13610},
    (1, 1, 2): {'screens/start-welcome.png': 64600, 'extensions/inkex/elements/_base.py': 21408, 'ui/menus.xml': 13610},
    (1, 2, 0): {'screens/start-welcome.png': 111618, 'extensions/inkex/elements/_base.py': 24770, 'ui/menus.xml': None},
    (1, 2, 1): {'screens/start-welcome.png': 111618, 'extensions/inkex/elements/_base.py': 26897, 'ui/menus.xml': None},
    (1, 2, 2): {'screens/start-welcome.png': 111618, 'extensions/inkex/elements/_base.py': 26917, 'ui/menus.xml': None},
    (1, 3, 0): {'screens/start-welcome.png': 147598, 'extensions/inkex/elements/_base.py': 29053, 'ui/menus.xml': None},
    (1, 3, 1): {'screens/start-welcome.png': 150356, 'extensions/inkex/elements/_base.py': 29053, 'ui/menus.xml': None},
    (1, 3, 2): {'screens/start-welcome.png': 147977, 'extensions/inkex/elements/_base.py': 29053, 'ui/menus.xml': None},
    (1, 4, 0): {'screens/start-welcome.png': 173863, 'extensions/inkex/elements/_base.py': 33264, 'ui/menus.xml': None},
    (1, 4, 1): {'screens/start-welcome.png': 173863, 'extensions/inkex/elements/_base.py': 33472, 'ui/menus.xml': None},
    (1, 4, 2): {'screens/start-welcome.png': 172776, 'extensions/inkex/elements/_base.py': 33472, 'ui/menus.xml': None},
    (1, 4, 3): {'screens/start-welcome.png': 174042, 'extensions/inkex/elements/_base.py': 33472, 'ui/menus.xml': None},
    (1, 4, 4): {'screens/start-welcome.png': 173867, 'extensions/inkex/elements/_base.py': 33472, 'ui/menus.xml': None},
}



@lru_cache(maxsize=None)
def inkscape_binary_version():
    """
    The installed Inkscape's version, read from the sizes of a few files in
    its share folder (INKSCAPE_RELEASE_TABLE, fast) or, when nothing matches
    (a development build, a release newer than the table, a Snap/AppImage
    launcher with no share folder nearby), by running it with --version
    """
    binary = inkex.inkscape_system_info.binary_location
    prefix = os.path.dirname(os.path.dirname(os.path.abspath(binary)))
    for share_dir in (
        os.path.join(prefix, "share", "inkscape"),
        os.path.join(prefix, "Resources", "share", "inkscape"),  # macOS app
    ):
        if os.path.isdir(share_dir):
            observed = dict()
            for rel in INKSCAPE_RELEASE_PROBES:
                path = os.path.join(share_dir, *rel.split("/"))
                try:
                    if rel.endswith((".png", ".svgz")):
                        observed[rel] = os.path.getsize(path)
                    else:
                        with open(path, "rb") as f:
                            observed[rel] = len(f.read().replace(b"\r\n", b"\n"))
                except OSError:
                    observed[rel] = None
            hits = [v for v, row in INKSCAPE_RELEASE_TABLE.items() if row == observed]
            if len(hits) == 1:
                return ".".join(str(v) for v in hits[0])
            break

    proc = subprocess_repeat([binary, "--version"])

    match = re.search(r"Inkscape\s+(\S+)\s+\(", str(proc.stdout))
    return match.group(1) if match else None


class InkscapeShell:
    """
    A small pool of persistent `inkscape --shell` processes.

    Starting Inkscape costs a few seconds whatever the document, so
    inkscape_cli() hands each binary call to an idle shell from the pool (up
    to MAX_THREADS of them, so concurrent exports still overlap) instead of
    launching the binary; a caller that wants a one-shot launch calls
    subprocess_repeat directly. Shells are
    closed after IDLE seconds unused and at exit, and anything that goes
    wrong falls back to a one-shot launch of that call.

    Export settings persist for the life of a shell, so commands() starts
    every call from the state a fresh launch would have. The export area is
    the subtle one. On 1.3 and later, whole-document exports need the page
    area, export-id exports need the drawing area (which any id export also
    leaves behind), and both are switched explicitly. From 1.5 the drawing
    area with an export-id means the whole drawing; an id export gets the
    object's own area only when no area is set, and the one way back to that
    is an export-area that does not parse, which is ignored. Before 1.3 the page
    area is sticky once set and the drawing area cannot undo it, while with
    neither ever sent every export already gets the right area, so there the
    area actions are simply omitted. Shells before 1.3 are closed by killing
    them (1.1 hangs on quit), and COLUMNS keeps 1.2's readline from wrapping
    its echo of long lines into the output. Before 1.2 the shell is not
    safe: after a stroke-to-path its selection outlives the objects the
    conversion replaced and the next selection action crashes it, and even
    plain select/unselect lines sometimes crash or hang (1.1 less often than
    1.0). The fallback keeps the output right, but a hang first costs the
    whole TIMEOUT, so those versions stay one-shot.
    """

    IDLE = 3600  # seconds unused after which a shell is closed
    TIMEOUT = 600  # seconds to wait for one call
    MIN_VERSION = (1, 2)  # see the docstring for why not lower
    PROMPT = b"> "

    _cv = None  # threading.Condition guarding the pool
    _free = []  # idle shells
    _slots = _Slots(MAX_THREADS)  # admission to the pool, by priority
    _timer = None  # idle timer

    # one shell
    def __init__(self, binary, cwd):
        import subprocess, threading, queue, time

        self.cwd = cwd
        self.proc = subprocess.Popen(
            [binary, "--shell"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd=cwd,
            env=dict(os.environ, SELF_CALL="true", COLUMNS="100000"),
        )
        self.q = queue.Queue()
        threading.Thread(target=self._reader, daemon=True).start()
        self._wait(120)  # banner
        self.last_used = time.monotonic()

    def _reader(self):
        while True:
            b = self.proc.stdout.read1(65536)
            if not b:
                return
            self.q.put(b)

    def _wait(self, timeout):
        """Collect output until the next prompt"""
        import queue, time

        buf = b""
        end = time.monotonic() + timeout
        while not buf.endswith(self.PROMPT):
            if self.proc.poll() is not None and self.q.empty():
                raise RuntimeError("Inkscape shell exited")
            try:
                buf += self.q.get(timeout=min(1.0, max(0.0, end - time.monotonic())))
            except queue.Empty:
                if time.monotonic() > end:
                    raise TimeoutError("Inkscape shell timed out")
        return buf

    def run(self, cmds, timeout=None):
        """Run a list of actions as one shell line; returns their output"""
        line = "; ".join(c.strip() for c in cmds if c.strip())
        self.proc.stdin.write((line + "\n").encode("utf-8"))
        self.proc.stdin.flush()
        out = self._wait(timeout or self.TIMEOUT).decode("utf-8", "replace")
        out = out[: -len(self.PROMPT)]
        if out.startswith(line):  # the shell echoes the command
            out = out[len(line):]
        return out.lstrip("\r\n")

    def close(self):
        try:
            if self.version() < (1, 3):
                raise RuntimeError("old shells hang on quit")
            self.proc.stdin.write(b"quit\n")
            self.proc.stdin.flush()
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()
            self.proc.wait(timeout=5)
        for f in (self.proc.stdin, self.proc.stdout):
            try:
                f.close()
            except Exception:
                pass

    # the pool
    @classmethod
    def version(cls):
        """(major, minor) of the binary; an unknown one falls back to the
        inkex version"""
        bver = inkscape_binary_version()
        try:
            ver = inkex.vparse(bver)
        except (TypeError, ValueError):  # unknown or development build
            dev = re.match(r"(\d+)\.(\d+)", bver or "")  # e.g. 1.5-dev
            ver = [int(v) for v in dev.groups()] if dev else inkex.installed_ivp
        return tuple(ver[:2])

    @classmethod
    def usable(cls):
        return cls.version() >= cls.MIN_VERSION

    @classmethod
    def commands(cls, opts):
        """Translate command-line options (input file last) into shell actions"""
        area = cls.version() >= (1, 3)  # see the class docstring
        cmds = [
            "file-open:" + opts[-1],
            "export-id:",
            "export-id-only:false",
            "export-plain-svg:false",
            "export-latex:false",
        ]
        if area:
            cmds.insert(3, "export-area-page")
        nprefix = len(cmds)
        export = False
        opts = list(opts[:-1])
        while opts:
            o = opts.pop(0)
            if not o.startswith("--"):
                continue
            name, _, val = o[2:].partition("=")
            if not val and opts and not opts[0].startswith("--"):
                val = opts.pop(0)
            if name == "actions":
                cmds += [c for c in val.split(";") if c.strip()]
            else:
                cmds.append(name + ":" + val if val else name)
                export = export or name.startswith("export-")
        if export and not any(c.strip() == "export-do" for c in cmds):
            cmds.append("export-do")
        for i in range(nprefix, len(cmds)):
            if area and cmds[i].strip().startswith("export-id"):
                idarea = "export-area-drawing" if cls.version() < (1, 5) else "export-area:"
                cmds.insert(i, idarea)
                break
        return cmds + ["file-close"]

    @classmethod
    def call(cls, args, cwd=None, priority=0):
        """Run command-line style arguments (binary first, input file last)
        through the pool, or one-shot if that is not possible. priority as
        in subprocess_repeat. Returns an object with .stdout, like
        subprocess_repeat."""
        if not cls.usable():
            return subprocess_repeat(args, cwd=cwd, priority=priority)
        import types

        shell = None
        try:
            shell = cls._acquire(args[0], cwd, priority)
            out = shell.run(cls.commands(args[1:]))
            cls._release(shell)
            return types.SimpleNamespace(stdout=out, returncode=0)
        except Exception:
            if shell is not None:
                cls._release(shell, discard=True)
            return subprocess_repeat(args, cwd=cwd, priority=priority)

    @classmethod
    def _acquire(cls, binary, cwd, priority=0):
        """A slot in the pool (urgent calls get free slots first), then an
        idle shell (any cwd if none is asked for) or a new one"""
        import threading, atexit

        if cls._cv is None:
            cls._cv = threading.Condition()
            atexit.register(cls.close_all)
        cls._slots.acquire(priority)
        with cls._cv:
            for s in cls._free:
                if s.proc.poll() is None and (cwd is None or s.cwd == cwd):
                    cls._free.remove(s)
                    return s
            for s in [s for s in cls._free if s.proc.poll() is not None]:
                cls._free.remove(s)  # died while idle
            if cls._free and len(cls._free) + cls._slots.busy > MAX_THREADS:
                cls._free.pop().close()  # idle ones are in the wrong cwd: replace one
        try:
            return cls(binary, cwd)  # started outside the lock: takes seconds
        except Exception:
            cls._slots.release()
            raise

    @classmethod
    def _release(cls, shell, discard=False):
        import time

        with cls._cv:
            if discard or shell.proc.poll() is not None:
                shell.close()
            else:
                shell.last_used = time.monotonic()
                cls._free.append(shell)
                if cls._timer is None:
                    cls._arm_timer(cls.IDLE)
        cls._slots.release()

    @classmethod
    def _arm_timer(cls, delay):
        import threading

        cls._timer = threading.Timer(delay, cls._idle_check)
        cls._timer.daemon = True  # never keeps the process alive
        cls._timer.start()

    @classmethod
    def _idle_check(cls):
        """Timer callback: close shells idle for IDLE seconds, then come back
        when the next one would be due"""
        import time

        with cls._cv:
            cls._timer = None
            now = time.monotonic()
            for s in list(cls._free):
                if now - s.last_used >= cls.IDLE:
                    cls._free.remove(s)
                    s.close()
            if cls._free:
                cls._arm_timer(max(1.0, min(cls.IDLE - (now - s.last_used) for s in cls._free)))

    @classmethod
    def close_all(cls):
        if cls._cv is None:
            return
        with cls._cv:
            for s in cls._free:
                s.close()
            cls._free.clear()


def inkscape_cli(args, cwd=None, priority=0):
    """Run the Inkscape binary with command-line style arguments (binary
    first, input file last), through the shell pool when the binary supports
    it. priority as in subprocess_repeat. Returns an object with .stdout,
    like subprocess_repeat."""
    return InkscapeShell.call(args, cwd=cwd, priority=priority)


def vacuum_defs(svg):
    """Remove <defs> children nothing refers to, like Inkscape's --vacuum-defs
    (which has no shell-mode equivalent). Repeats until nothing changes,
    since definitions can refer to each other."""
    import re

    refre = re.compile(r"url\(\s*#([^)\s'\"]+)\s*\)|^#(\S+)$")
    deftag = inkex.Defs.ctag
    keep = {inkex.addNS(t, "svg") for t in ("font", "font-face", "style", "script")}
    # Like Inkscape, only the direct children of outermost <defs> are
    # candidates, and one stays if it or anything inside it is referenced
    topdefs = [
        d for d in svg.iter(deftag)
        if not any(a.tag == deftag for a in d.iterancestors())
    ]
    while True:
        used = set()
        for el in svg.iter("*"):
            for v in el.attrib.values():
                for m in refre.finditer(v):
                    used.add(m.group(1) or m.group(2))
        gone = [
            d
            for defs in topdefs
            for d in defs
            if isinstance(d.tag, str) and d.tag not in keep
            and not any(e.get("id") in used for e in d.iter("*"))
        ]
        if not gone:
            return
        for d in gone:
            d.getparent().remove(d)


def wrapped_binary(
    filename, inkscape_binary=None, extra_args=None, svg=None, get_bbs=True, cwd=None
):
    """
    Retrieves all of a document's bounding boxes using a call to the Inkscape binary.

    Parameters:
        filename (str): The path to the SVG file.
        inkscape_binary (str): The path to the Inkscape binary. If not provided,
        it will attempt to find it.
        extra_args (list): Additional arguments to pass to the Inkscape command.
        svg: An optional svg to use instead of loading from file.

    Returns:
        dict: A dictionary where keys are element IDs and values are bounding
        boxes in user units.
    """
    if inkscape_binary is None:
        inkscape_binary = inkex.inkscape_system_info.binary_location
    extra_args = [] if extra_args is None else extra_args

    if get_bbs:
        arg2 = [inkscape_binary, "--query-all"] + extra_args + [filename]
        proc = inkscape_cli(arg2, cwd=cwd)
    else:
        arg2 = [inkscape_binary] + extra_args + [filename]
        proc = inkscape_cli(arg2, cwd=cwd)
        return None
    tfstr = proc.stdout

    # Parse the output
    tbbli = tfstr.splitlines()
    bbs = dict()
    for line in tbbli:
        keyv = str(line).split(",", maxsplit=1)[0]
        if keyv[0:2] == "b'":  # pre version 1.1
            keyv = keyv[2:]
        try:
            data = [float(x.strip("'")) for x in str(line).split(",")[1:]]
        except ValueError:
            continue  # not a bounding-box line, e.g. a console/status message
            # such as v1.0's "WARNING: Requested update while update in
            # progress, counter = %d" or "Unable to find: %s"
        if len(data) < 4:
            continue  # likewise; a short entry would break pxtouu downstream
        if keyv != "'":  # sometimes happens in v1.3
            bbs[keyv] = data

    # Inkscape always reports a bounding box in pixels, relative to the viewbox
    # Convert to user units for the output
    if svg is None:
        # If SVG not supplied, load from file from load_svg
        svg = load_svg(filename).getroot()

    dsz = svg.cdocsize
    for k in bbs:
        bbs[k] = dsz.pxtouu(bbs[k])
    return bbs


# Determine if object has a bbox
# Memoized on the element itself (like cspecified_style) so the record dies
# with its document
def hasbbox(el):
    ret = el.__dict__.get("_hasbbox")
    if ret is None:
        myp = el.getparent()
        if myp is None:
            ret = el.tag == svgtag
        else:
            ret = el.tag not in unrendered if hasbbox(myp) else False
        el._hasbbox = ret
    return ret


# Determine if object itself is drawn
def isdrawn(el):
    ret = el.__dict__.get("_isdrawn")
    if ret is None:
        ret = (
            el.tag not in grouplike_tags
            and hasbbox(el)
            and el.cspecified_style.get("display") != "none"
        )
        el._isdrawn = ret
    return ret


# A wrapper that replaces get_bounding_boxes with Pythonic calls only if possible
def BB2(svg, els=None, forceupdate=False, roughpath=False, parsed=False):
    if els is None:
        els = svg.descendants2()
    if all([d.tag in bb2_support_tags or not (hasbbox(d)) for d in els]):
        # All descendants of all els in the list
        allds = set()
        for el in els:
            if el not in allds:  # so we're not re-descendants2ing
                allds.update(el.iter('*'))
        tels = [
            d
            for d in unique(allds)
            if isinstance(d, (inkex.TextElement, inkex.FlowRoot))
        ]

        if len(tels) > 0:
            if forceupdate:
                svg.char_table = None
                for d in els:
                    d.cbbox = None
                    d.parsed_text = None
            ctable = getattr(svg, "_char_table", None)
            if ctable is None or not set(tels) <= set(ctable.els):
                # No table yet, or text was added since it was built
                from inkex.text import parser  # noqa

                svg.char_table = None
                svg.make_char_table(els=tels)
                # pts = [el.parsed_text for el in tels]
                ptl = parser.ParsedTextList(tels)
                ptl.precalcs()
        ret = dict()
        for d in els:
            if d.tag in bb2_support_tags and hasbbox(d):
                mbbox = bounding_box2(d, roughpath=roughpath, parsed=parsed)
                if not (mbbox.isnull):
                    ret[d.get_id()] = mbbox.sbb
    else:
        import tempfile

        # with tempfile.TemporaryFile() as temp:
        #     idebug(temp.name)
        #     tname = os.path.abspath(temp.name)
        #     overwrite_svg(svg, tname)
        #     ret = wrapped_binary(filename=tname, svg=svg)

        with tempfile.NamedTemporaryFile(delete=False) as temp:
            tname = os.path.abspath(temp.name)
        try:
            overwrite_svg(svg, tname)
            ret = wrapped_binary(filename=tname, svg=svg)
        finally:
            if os.path.exists(tname):
                os.remove(tname)

    return ret


# For diagnosing BB2
def Check_BB2(svg):
    bb2 = BB2(svg)
    HIGHLIGHT_STYLE = "fill:#007575;fill-opacity:0.4675"  # mimic selection
    for el in svg.iter('*'):
        if el.get_id() in bb2 and not el.tag in grouplike_tags:
            bb = bbox(bb2[el.get_id()])
            # bb = bbox(bb2[el.get_id()])*(1/slf.svg.cscale);
            r = inkex.Rectangle()
            r.set("mysource", el.get_id())
            r.set("x", bb.x1)
            r.set("y", bb.y1)
            r.set("height", bb.h)
            r.set("width", bb.w)
            r.set("style", HIGHLIGHT_STYLE)
            el.croot.append(r)


# Vectorized calculation of bbox intersection bools
# Returns a matrix sized len(bbs) x len(bb2s)
def bb_intersects(bbs, bb2s=None):
    if bb2s is None:
        bb2s = bbs
    import numpy as np

    if len(bbs) == 0 or len(bb2s) == 0:
        return np.zeros((len(bbs), len(bb2s)), dtype=bool)
    else:
        xc1, yc1, wd1, ht1 = np.array(
            [
                (bb.xc, bb.yc, bb.w, bb.h)
                if not bb.isnull
                else (np.nan, np.nan, np.nan, np.nan)
                for bb in bbs
            ]
        ).T

        xc2, yc2, wd2, ht2 = np.array(
            [
                (bb.xc, bb.yc, bb.w, bb.h)
                if not bb.isnull
                else (np.nan, np.nan, np.nan, np.nan)
                for bb in bb2s
            ]
        ).T
        return np.logical_and(
            np.nan_to_num(
                abs(xc1.reshape(-1, 1) - xc2) * 2 < (wd1.reshape(-1, 1) + wd2),
                nan=False,
            ),
            np.nan_to_num(
                abs(yc1.reshape(-1, 1) - yc2) * 2 < (ht1.reshape(-1, 1) + ht2),
                nan=False,
            ),
        )


# Return list of objects on top of other objects
def overlapping_els(svg, tocheck, bbs=None):
    els = [el for el in svg.iter('*') if isdrawn(el)]
    if bbs is None:
        bbs = BB2(svg, els, roughpath=True, parsed=True)
    bbs = [bbox(bbs.get(el.get_id())) for el in els]

    chki = [i for i, el in enumerate(els) if el in tocheck]
    bbs_check = [bbs[i] for i in chki]
    intrscts = bb_intersects(bbs, bbs_check)

    ret = {el: [] for el in tocheck}
    for j, ci in enumerate(chki):
        elj = els[ci]
        ds = set(elj.descendants2())
        for i in range(ci + 1, len(els)):
            eli = els[i]
            if intrscts[i, j] and eli not in ds:
                ret[elj].append(eli)

    # for k,v in ret.items():
    #     dh.idebug(k.get_id()+': '+str([v2.get_id() for v2 in v]))
    return ret


# Get SVG from file
from inkex import load_svg


def svg_from_file(fin):
    svg = load_svg(fin).getroot()
    return svg


def el_from_string(strin):
    prefix = """
    <svg
       xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape"
       xmlns:sodipodi="http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd"
       xmlns="http://www.w3.org/2000/svg"
       xmlns:svg="http://www.w3.org/2000/svg"
       xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#"
       xmlns:cc="http://creativecommons.org/ns#"
       xmlns:dc="http://purl.org/dc/elements/1.1/">
      """
    svgtxt = prefix + strin + "</svg>"
    nsvg = svg_from_file(svgtxt)
    return list(nsvg)[0]


# Write to disk, removing any existing file
def overwrite_svg(svg, fileout):
    try:
        os.remove(fileout)
    except:
        pass
    # idebug(inkex)
    import inkex.command  # needed for a weird bug in v1.1

    for attempt in range(3):
        try:
            inkex.command.write_svg(svg, fileout)
            return
        except PermissionError:
            # Windows only: a file written moments ago (by Inkscape, say)
            # can still be held briefly by real-time scanning or indexing
            if attempt == 2:
                raise
            time.sleep(0.5)


global debugs
debugs = ""


def debug(x):
    # inkex.utils.debug(x);
    global debugs
    if debugs != "":
        debugs += "\n"
    debugs += str(x)


def write_debug():
    global debugs
    if debugs != "":
        debugname = "Debug.txt"
        f = open(debugname, "w", encoding="utf-8")
        f.write(debugs)
        f.close()


def idebug(x, printids=True):
    def is_nested_list_of_base_elements(x):
        if not isinstance(x, (list, tuple)):
            return False
        for element in x:
            if isinstance(element, (list, tuple)):
                if not is_nested_list_of_base_elements(element):
                    return False
            elif not isinstance(element, BaseElement):
                return False
        return True

    if printids and is_nested_list_of_base_elements(x):

        def process_nested_list(input_list):
            if isinstance(input_list, list):
                return [process_nested_list(e) for e in input_list]
            if isinstance(input_list, tuple):
                return tuple([process_nested_list(e) for e in input_list])
            elif isinstance(input_list, BaseElement):
                return input_list.get_id()

        pv = process_nested_list(x)
    else:
        pv = x
    inkex.utils.debug(pv)


import time

global lasttic


def tic():
    global lasttic
    lasttic = time.time()


def toc():
    global lasttic
    idebug(time.time() - lasttic)


def benchmark_functions(func1, func2):
    import numpy as np

    differences = []
    time1s = []

    MINIBATCH_TIME = 0.01
    TOTAL_TIME = 10

    strt = time.time()
    f1cnt = 0
    while time.time() - strt < MINIBATCH_TIME:
        func1()
        f1cnt += 1
    strt = time.time()
    f2cnt = 0
    while time.time() - strt < MINIBATCH_TIME:
        func2()
        f2cnt += 1

    for Nr in range(5):
        strt = time.time()
        for ii in range(f1cnt):
            func1()
        f1act = time.time() - strt
        strt = time.time()
        for ii in range(f2cnt):
            func2()
        f2act = time.time() - strt
        f1cnt = int(f1cnt * MINIBATCH_TIME / f1act)
        f2cnt = int(f2cnt * MINIBATCH_TIME / f2act)

    M = int(TOTAL_TIME / MINIBATCH_TIME / 2)
    N1 = f1cnt
    N2 = f2cnt

    for _ in range(M):
        # Timing function 1
        start_time = time.time()
        for _ in range(N1):
            func1()
        end_time = time.time()
        time_func1 = (end_time - start_time) / N1
        time1s.append(time_func1)

        # Timing function 2
        start_time = time.time()
        for _ in range(N2):
            func2()
        end_time = time.time()
        time_func2 = (end_time - start_time) / N2

        # Calculate the difference in times
        time_difference = time_func2 - time_func1
        differences.append(time_difference)

    # Calculating mean and standard deviation of time differences
    mean_difference = np.mean(differences)
    std_deviation = np.std(differences)

    return np.mean(time1s), mean_difference, std_deviation / np.sqrt(M)


# style atts that could have urls
urlatts = [
    "fill",
    "stroke",
    "clip-path",
    "mask",
    "filter",
    "marker-start",
    "marker-mid",
    "marker-end",
    "marker",
    "shape-inside",
    "shape-subtract",
    "fill-opacity",
    "stroke-opacity",
    "lighting-color",
    "flood-color",
    "flood-opacity",
    "stop-color",
    "stop-opacity",
    "enable-background",
    "background-image",
    "cursor",
]


# An efficient Pythonic version of Clean Up Document
def clean_up_document(svg):
    # defs types that do nothing unless they are referenced
    prune = [
        "clipPath",
        "mask",
        "linearGradient",
        "radialGradient",
        "pattern",
        "symbol",
        "marker",
        "filter",
        "animate",
        "animateTransform",
        "animateMotion",
        "textPath",
        "font",
        "font-face",
    ]
    prune = [inkex.addNS(v, "svg") for v in prune]

    # defs types that don't need to be referenced
    exclude = [inkex.addNS(v, "svg") for v in ["style", "glyph"]]

    def should_prune(el):
        return el.tag in prune or (
            el.getparent() == svg.cdefs and el.tag not in exclude
        )

    xlink = [inkex.addNS("href", "xlink"), "href"]
    attids = {sa: dict() for sa in urlatts}
    xlinks = dict()

    def miterdescendants(el):
        yield el
        for d in el.iterdescendants():
            yield d

    # Make dicts of all url-containing style atts and xlinks
    for d in svg.cdescendants2.ds:
        for attName in d.attrib.keys():
            if attName in urlatts:
                if d.attrib[attName].startswith("url"):
                    attids[attName][d.get_id()] = d.attrib[attName][5:-1]
            elif attName in xlink:
                if d.attrib[attName].startswith("#"):
                    xlinks[d.get_id()] = d.attrib[attName][1:]
            elif attName == "style":
                if "url" in d.attrib[attName]:
                    sty = Style(d.attrib[attName])
                    for an2 in sty.keys():
                        if an2 in urlatts:
                            if sty[an2].startswith("url"):
                                attids[an2][d.get_id()] = sty[an2][5:-1]

    deletedsome = True
    while deletedsome:
        allurls = set(
            [v for sa in urlatts for v in attids[sa].values()] + list(xlinks.values())
        )
        # sets much faster than lists for membership testing
        deletedsome = False
        for el in svg.cdescendants2.ds:
            if should_prune(el):
                eldids = [dv.get_id() for dv in svg.cdescendants2.iterel(el)]
                if not (any([idv in allurls for idv in eldids])):
                    el.delete()
                    deletedsome = True
                    for did in eldids:
                        for anm in urlatts:
                            if did in attids[anm]:
                                del attids[anm][did]
                        if did in xlinks:
                            del xlinks[did]


def global_transform(el, trnsfrm, irange=None, trange=None, preserveStroke=True):
    # Transforms an object and fuses it to any paths
    # If preserveStroke is set the stroke width will be unchanged, otherwise
    # will also be scaled

    # If parent layer is transformed, need to rotate out of its coordinate system
    myp = el.getparent()
    if myp is None:
        prt = Transform([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]])
    else:
        prt = myp.ccomposed_transform

    myt = el.ctransform
    if myt == None:
        newtr = (-prt) @ trnsfrm @ prt
        if trange is not None:
            for ii in range(len(trange)):
                trange[ii] = (-prt) @ trange[ii] @ prt
    else:
        newtr = (-prt) @ trnsfrm @ prt @ Transform(myt)
        if trange is not None:
            for ii in range(len(trange)):
                trange[ii] = (-prt) @ trange[ii] @ prt @ Transform(myt)

    sw, _, _ = composed_width(el, "stroke-width")
    sd, _ = composed_list(el, "stroke-dasharray")

    el.ctransform = newtr  # Add the new transform
    fuseTransform(el, irange=irange, trange=trange)

    if preserveStroke:
        if sw is not None:
            neww, sf, _ = composed_width(el, "stroke-width")
            if sf != 0:
                el.cstyle["stroke-width"] = str(sw / sf)
            # fix width
        if not (sd in [None, "none"]):
            nd, sf = composed_list(el, "stroke-dasharray")
            if sf != 0:
                el.cstyle["stroke-dasharray"] = (
                    str([sdv / sf for sdv in sd]).strip("[").strip("]")
                )
            # fix dash


# Combines a group of path-like elements
def combine_paths(els, mergeii=0):
    import numpy as np

    mel = els[mergeii]
    ds = [el.get("d") for el in els]
    parts = None  # each element's segments, absolute and transformed
    if None not in ds and sum(map(len, ds)) >= 2000:  # the segment walk below is slow on long paths
        try:
            parts = [DAttr(d).absolute(el.ccomposed_transform) for d, el in zip(ds, els)]
        except ValueError:
            pass
    if parts is None:
        parts = [el.cpath.to_absolute().transform(el.ccomposed_transform) for el in els]
    si = []  # start indices
    n = 0  # segments so far
    for el, p in zip(els, parts):
        cbc = el.get("inkscape-scientific-combined-by-color")
        if cbc is None:
            si.append(n)
        else:  # take existing ones and weld them
            si += [int(v) + n for v in cbc.split()[0:-1]]
        n += len(p)
    si.append(n)

    # Set the path on the mergeiith element
    if mel.get("d") is None:  # Polylines and lines have to be converted to a path
        mel.object_to_path()
    if isinstance(parts[0], Path):
        pnew = Path()
        for p in parts:
            pnew.extend(p)
        dnew = str(pnew.transform(-mel.ccomposed_transform))
    else:
        dnew = DAttr.to_d(DAttr.transformed(np.concatenate(parts), -mel.ccomposed_transform))
    mel.set("d", dnew)

    # Release clips/masks
    mel.set_link("clip-path", "none")
    # release any clips
    mel.set_link("mask", "none")
    # release any masks
    fix_css_clipmask(mel, mask=False)  # fix CSS bug
    fix_css_clipmask(mel, mask=True)

    mel.set("inkscape-scientific-combined-by-color", " ".join([str(v) for v in si]))
    for s in range(len(els)):
        if s != mergeii:
            # deleteup(els[s])
            els[s].delete(deleteup=True)


# Gets all of the stroke and fill properties from a style
# Alpha is its effective alpha including opacity
# Note to self: inkex.Color inherits from list
from inkex.text.utils import default_style_atts as dsa

NONES = [None, "none"]

class StrokeFill:
    def __init__(self, *args):
        (
            self.stroke,
            self.fill,
            self.strokewidth,
            self.strokedasharray,
            self.markerstart,
            self.markermid,
            self.markerend,
            self.strk_isurl,
            self.fill_isurl,
        ) = args

def get_strokefill(el):
    sty = el.cspecified_style
    strk = sty.get("stroke", dsa.get("stroke"))
    fill = sty.get("fill", dsa.get("fill"))
    op = float(sty.get("opacity", 1.0))
    strk_isurl, fill_isurl = False, False
    if not (strk in NONES):
        try:
            strk = inkex.Color(strk).to_rgb()
            strkl = strk.lightness
            strkop = float(sty.get("stroke-opacity", 1.0))
            strk.alpha = strkop * op
            strkl = strk.alpha * strkl / 255 + (1 - strk.alpha) * 1
            # effective lightness frac with a white bg
            strk.efflightness = strkl
        except:  # inkex.colors.ColorIdError:
            if "url(#" in strk:
                strk = sty.get_link("stroke", el.croot)
                strk_isurl = True
            else:
                strk = None
    else:
        strk = None
    if not (fill in NONES):
        try:
            fill = inkex.Color(fill).to_rgb()
            filll = fill.lightness
            fillop = float(sty.get("fill-opacity", 1.0))
            fill.alpha = fillop * op
            filll = fill.alpha * filll / 255 + (1 - fill.alpha) * 1
            # effective lightness frac with a white bg
            fill.efflightness = filll
        except:  # inkex.colors.ColorIdError:
            if "url(#" in fill:
                fill = sty.get_link("fill", el.croot)
                fill_isurl = True
            else:
                fill = None
    else:
        fill = None

    sw, _, _ = composed_width(el, "stroke-width")
    sd, _ = composed_list(el, "stroke-dasharray")
    if sd in NONES:
        sd = None
    if sw in NONES or sw == 0 or strk is None:
        sw = None
        strk = None
        sd = None

    ms = sty.get("marker-start", None)
    mm = sty.get("marker-mid", None)
    me = sty.get("marker-end", None)

    return StrokeFill(strk, fill, sw, sd, ms, mm, me, strk_isurl, fill_isurl)


# Gets the caller's location
def get_script_path():
    return os.path.dirname(os.path.realpath(sys.argv[0]))


# Return a document's visible descendants not in Defs/Metadata/etc
def visible_descendants(svg):
    ndefs = [el for el in list(svg) if not (el.tag in unungroupable)]
    return [v for el in ndefs for v in el.iter('*')]


# Get document location or prompt
def Get_Current_File(ext, msgstr):
    tooearly = inkex.installed_ivp[0] <= 1 and inkex.installed_ivp[1] < 1
    if not (tooearly):
        myfile = ext.document_path()
    else:
        myfile = None

    if myfile is None or myfile == "":
        if tooearly:
            msg = msgstr + "Inkscape must be version 1.1.0 or higher."
        else:
            msg = (
                msgstr
                + "the SVG must first be saved. Please retry after you have done so."
            )
        inkex.utils.errormsg(msg)
        quit()
        return None
    else:
        return myfile


class SI_Config:
    """
    Loads a config json file that can be used to adjust certain Scientific
    Inkscape behaviors.
    identical_dirs: A list of directories that the Autoexporter / Gallery Viewer
                    should treat as identical when searching for linked files.
                    Useful for looking for locations in cloud drives that have
                    different absolute paths on different machines.
    subdirs
    """

    def __init__(self):
        base_dir = os.path.dirname(os.path.abspath(__file__))
        local = os.path.join(base_dir, "config.local.json")
        default = os.path.join(base_dir, "config.json")
    
        self.config_path = local if os.path.exists(local) else default
    
        self.data = {}
        self.loaded = False

    def _load(self):
        import json

        if os.path.exists(self.config_path):
            with open(self.config_path, "r", encoding="utf-8") as f:
                self.data = json.load(f)
        self.loaded = True

    @property
    def identical_dirs(self):
        if not self.loaded:
            self._load()
        groups = self.data.get("identical_dirs", [])
        if isinstance(groups, list) and all(isinstance(g, list) for g in groups):
            return groups
        return []

    @property
    def subdirs(self):
        if not self.loaded:
            self._load()
        subdirs = self.data.get("subdirs", [])
        if isinstance(subdirs, list):
            return subdirs
        return []

    @property
    def dark_mode_colors(self):
        """
        Dict mapping light-mode colors to dark-mode colors.
        """
        if not hasattr(self,'dmc'):
            if not self.loaded:
                self._load()
            dmc = self.data.get("dark_mode_colors", {})
            
            ret = {}
            if isinstance(dmc,dict):
                for color in dmc:
                    try:
                        r, g, b, a = inkex.Color(color).to_rgba()
                        r2, g2, b2, a2 = inkex.Color(dmc[color]).to_rgba()
                        ret[(r,g,b)] = (r2,g2,b2)
                    except inkex.colors.ColorError:
                        pass
            self._dmc = ret
        return self._dmc

    def get_option(self, section, key, default=None):
        if not self.loaded:
            self._load()
        sec = self.data.get(section, {})
        if not isinstance(sec, dict):
            return default
        return sec.get(key, default)
    
    def find_missing_links(self,missing_file):
        '''
        For linked files that were missing, check the identical_dirs and subdirs
        '''
        idir_groups = self.identical_dirs
        ipaths = []
        of_abs = os.path.abspath(missing_file)
        for idirg in idir_groups:
            for idir in idirg:
                id_abs = os.path.abspath(idir)
                if id_abs in of_abs:
                    for idir2 in idirg:
                        if not idir==idir2:
                            ipaths.append(of_abs.replace(id_abs,os.path.abspath(idir2)))
                            
        subdirs = self.subdirs
        for ipth in ipaths[:]:
            for sd in subdirs:
                dn = os.path.dirname(ipth)
                bn = os.path.basename(ipth)
                ipaths.append(os.path.join(dn,sd,bn))
        ipaths = [of_abs] + ipaths
        
        if any(os.path.exists(p) for p in ipaths):
            return [p for p in ipaths if os.path.exists(p)][0]
        return None


si_config = SI_Config()

def si_bat_discovery(script_name, console=False):
    """Batch-file preamble that discovers everything a launcher needs on a
    machine it has never run on: Inkscape (PATH, then the App Paths registry,
    then Program Files), its bundled Python, and the folder holding
    script_name (next to the bat itself, else under Inkscape's user
    extensions directory -- asking Inkscape for its profile location so
    relocated profiles work). Sets INK, INKBIN, SIPY, and SIDIR; prepends
    INKBIN to PATH and exports SI_INKSCAPE_BFN so the launched script can
    correct a stale pickled binary path. Errors pause so they can be read.

    console=True prefers python.exe (attached console UI); otherwise
    pythonw.exe (detached GUI)."""
    py_a, py_b = (("python.exe", "pythonw.exe") if console
                  else ("pythonw.exe", "python.exe"))
    return (
        'REM ---- locate Inkscape ------------------------------------------\n'
        'set "INK="\n'
        'for /f "delims=" %%I in (\'where inkscape.exe 2^>nul\') do if not defined INK set "INK=%%I"\n'
        'if not defined INK for /f "tokens=2*" %%A in (\'reg query "HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\inkscape.exe" /ve 2^>nul ^| findstr /i "REG_SZ"\') do set "INK=%%B"\n'
        'if not defined INK for /f "tokens=2*" %%A in (\'reg query "HKCU\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\inkscape.exe" /ve 2^>nul ^| findstr /i "REG_SZ"\') do set "INK=%%B"\n'
        'if not defined INK if exist "%ProgramFiles%\\Inkscape\\bin\\inkscape.exe" set "INK=%ProgramFiles%\\Inkscape\\bin\\inkscape.exe"\n'
        'if not defined INK if exist "%ProgramFiles(x86)%\\Inkscape\\bin\\inkscape.exe" set "INK=%ProgramFiles(x86)%\\Inkscape\\bin\\inkscape.exe"\n'
        'if defined INK goto si_ink_found\n'
        'echo ERROR: could not locate inkscape.exe ^(PATH, App Paths registry, or Program Files^).\n'
        'pause\n'
        'exit /b 1\n'
        ':si_ink_found\n'
        'for %%I in ("%INK%") do set "INKBIN=%%~dpI"\n'
        '\n'
        'REM ---- locate Inkscape\'s Python --------------------------------\n'
        f'set "SIPY=%INKBIN%{py_a}"\n'
        f'if not exist "%SIPY%" set "SIPY=%INKBIN%{py_b}"\n'
        'if exist "%SIPY%" goto si_py_found\n'
        'echo ERROR: no python under "%INKBIN%".\n'
        'pause\n'
        'exit /b 1\n'
        ':si_py_found\n'
        '\n'
        'REM ---- locate the Scientific Inkscape scripts -------------------\n'
        'set "SIDIR="\n'
        f'if exist "%~dp0{script_name}" set "SIDIR=%~dp0"\n'
        'if defined SIDIR goto si_dir_found\n'
        'set "PROFDIR=%INKSCAPE_PROFILE_DIR%"\n'
        'if not defined PROFDIR for /f "usebackq delims=" %%I in (`"%INKBIN%inkscape.com" --user-data-directory 2^>nul`) do set "PROFDIR=%%I"\n'
        'if not defined PROFDIR set "PROFDIR=%APPDATA%\\inkscape"\n'
        'set "EXTDIR=%PROFDIR%\\extensions"\n'
        'if not exist "%EXTDIR%" set "EXTDIR=%APPDATA%\\inkscape\\extensions"\n'
        f'if exist "%EXTDIR%\\{script_name}" set "SIDIR=%EXTDIR%"\n'
        f'if not defined SIDIR for /d %%D in ("%EXTDIR%\\*") do if not defined SIDIR if exist "%%D\\{script_name}" set "SIDIR=%%D"\n'
        'if defined SIDIR goto si_dir_found\n'
        f'echo ERROR: could not find {script_name} next to this file or under "%EXTDIR%".\n'
        'pause\n'
        'exit /b 1\n'
        ':si_dir_found\n'
        '\n'
        'set "PATH=%INKBIN%;%PATH%"\n'
        'set "SI_INKSCAPE_BFN=%INK%"\n'
        'cd /d "%SIDIR%"\n'
    )


def shared_temp(headprefix=None, filename=None):
    """
    Generate a temporary file in the system temp folder or SI's location
    (tempfile does not always work with Linux Snap distributions)

    Can also generate a unique temp_head that can be used to prefix all temp files.
    Since the Inkscape binary cannot handle multiple cwd arguments when multithreading,
    (and might switch dirs unexpectedly), any exports with multiple cwd's and relative
    paths must be done here.

    """
    import si_tmp
    tempdir = si_tmp.root()  # single source of truth for the si_temp location

    if headprefix is not None:
        if not hasattr(shared_temp, "_sema"):
            import threading
            shared_temp._sema = threading.Semaphore(1)
        with shared_temp._sema:
            pnum = random.randint(1, 100000)
            while any(
                t.startswith(f"{headprefix}{pnum:05d}") for t in os.listdir(tempdir)
            ):
                pnum = random.randint(1, 100000)
            temphead = f"{headprefix}{pnum:05d}"
            tempbase = os.path.join(tempdir, temphead)
            open(tempbase + ".lock", "w").close()
        return tempdir, temphead
    if filename is not None:
        return os.path.join(tempdir, filename)
    return tempdir


ttags = tags((inkex.TextElement, inkex.FlowRoot))
line_tag = inkex.Line.ctag
cpath_support_tags = tags(BaseElementCache.cpath_support)
mask_tag = inkex.addNS("mask", "svg")
grouplike_tags = tags(
    (
        inkex.SvgDocumentElement,
        inkex.Group,
        inkex.Layer,
        inkex.ClipPath,
        inkex.Symbol,
    )
)
grouplike_tags.add(mask_tag)


class DAttr:
    """
    The d attribute of a path made only of M, L, H, V, C and Z commands
    (what the PDF importer and most drawing programs write), parsed into
    numpy arrays without building segment objects. Raises ValueError for
    anything it cannot read: other commands, numbers after a Z, an
    incomplete command, or no commands at all. Every coordinate is formed
    with the same float operations as inkex's segment walk, so results
    agree with it exactly.
    """

    nargs = (2, 2, 1, 1, 6, 0)  # M L H V C Z
    info = {L: (k, L.islower()) for k, LL in enumerate("MLHVCZ") for L in (LL, LL.lower())}

    def __init__(self, d):
        import numpy as np

        rk, rr, rn, toks = [], [], [], []  # per run: kind, relative, segments
        for L, chunk in speedups.LEX_REX.findall(d):
            try:
                k, rel = self.info[L]
            except KeyError:
                raise ValueError(L)
            nums = speedups.NUMBER_REX.findall(chunk)
            n = len(nums)
            if k == 5:
                if n:
                    raise ValueError("numbers after Z")
                rk.append(5)
                rr.append(False)
                rn.append(1)
                continue
            if n == 0:
                continue
            if n % self.nargs[k]:
                raise ValueError("incomplete command")
            toks += nums
            if k == 0:  # a move, then implicit lines
                rk += [0, 1]
                rr += [rel, rel]
                rn += [1, n // 2 - 1]
            else:
                rk.append(k)
                rr.append(rel)
                rn.append(n // self.nargs[k])
        if not rk:
            raise ValueError("no commands")
        rk, rr, rn = np.array(rk), np.array(rr, dtype=bool), np.array(rn)
        self.kind, self.rel = kind, rel = np.repeat(rk, rn), np.repeat(rr, rn)
        T = len(kind)
        na = np.array(self.nargs)[rk]
        nv = rn * na
        N = int(nv.sum())
        self.A = A = np.zeros((T, 6))  # each segment's arguments
        if N:
            run = np.repeat(np.arange(len(rk)), nv)
            pos = np.arange(N) - np.repeat(np.cumsum(nv) - nv, nv)
            kk = na[run]
            A[(np.cumsum(rn) - rn)[run] + pos // kk, pos % kk] = np.array(toks, dtype=float)
        isM, isH, isV, isC, isZ = (kind == i for i in (0, 2, 3, 4, 5))
        ex = np.where(isC, A[:, 4], A[:, 0])
        ey = np.where(isC, A[:, 5], np.where(isV, A[:, 0], A[:, 1]))
        # the current point after each segment (the subpath start after a Z)
        self.cx = self.coord(rel, ex, ~isV & ~isZ, isM, isZ)
        self.cy = self.coord(rel, ey, ~isH & ~isZ, isM, isZ)

    @staticmethod
    def coord(rel, e, chg, isM, isZ):
        """
        One coordinate of the current point after each segment of a d
        attribute. e: that coordinate of the segment's end argument; chg:
        whether the segment sets it (H leaves y alone, V leaves x alone).
        Absolute segments reset it to 0.0 + e, Z to the subpath start, and
        relative segments add to it in sequence, each run of additions a
        single cumulative sum so the float operations match the segment walk
        """
        import numpy as np

        T = len(e)
        c = np.zeros(T)
        absset = chg & ~rel
        c[absset] = 0.0 + e[absset]
        known = absset.copy()
        relchg = rel & chg
        if relchg.any() or isZ.any():
            reset = absset | isZ
            starts = np.flatnonzero(reset)
            if len(starts) == 0 or starts[0] != 0:
                starts = np.concatenate(([0], starts))  # the path starts at 0.0
            ends = np.concatenate((starts[1:], [T]))
            mstart = np.flatnonzero(isM)
            todo = np.add.reduceat(relchg.astype(int), starts) > 0
            for g in np.flatnonzero(todo | isZ[starts]):
                b, nb = starts[g], ends[g]
                if isZ[b]:
                    i = np.searchsorted(mstart, b) - 1
                    c[b] = c[mstart[i]] if i >= 0 else 0.0
                    known[b] = True
                    v0, first = c[b], b + 1
                elif reset[b]:
                    v0, first = c[b], b + 1
                else:
                    v0, first = 0.0, b
                idx = np.flatnonzero(relchg[first:nb]) + first
                if len(idx):
                    c[idx] = np.cumsum(np.concatenate(([v0], e[idx])))[1:]
                    known[idx] = True
        if not known.all():  # segments that leave this coordinate as it was
            last = np.maximum.accumulate(np.where(known, np.arange(T), -1))
            c = np.where(last >= 0, c[np.maximum(last, 0)], 0.0)
        return c

    def bbox(self, rough=False):
        """
        (x1, y1, x2, y2) of the path, or None for a curved path with
        rough=False, where the segment walk finds the exact extrema.
        rough=True returns the control-point hull, an upper bound
        """
        import numpy as np

        kind, rel, A, cx, cy = self.kind, self.rel, self.A, self.cx, self.cy
        isH, isV, isC, isZ = (kind == i for i in (2, 3, 4, 5))
        if isC.any() and not rough:
            return None
        xs, ys = [cx[~isV & ~isZ]], [cy[~isH & ~isZ]]
        if isC.any():  # control points, relative to the segment's start
            bx = np.where(rel[isC], np.concatenate(([0.0], cx[:-1]))[isC], 0.0)
            by = np.where(rel[isC], np.concatenate(([0.0], cy[:-1]))[isC], 0.0)
            xs += [bx + A[isC, 0], bx + A[isC, 2]]
            ys += [by + A[isC, 1], by + A[isC, 3]]
        if kind[0] != 0:  # the segment walk starts at the origin
            xs.append(np.zeros(1))
            ys.append(np.zeros(1))
        xs, ys = np.concatenate(xs), np.concatenate(ys)
        return (float(xs.min()), float(ys.min()), float(xs.max()), float(ys.max()))

    def fused(self, transf):
        """
        The d attribute that fuseTransform's round trip through
        CubicSuperPath writes after applying transf: absolute M, L, C and Z.
        The round trip writes a curve as a line when its handles are
        retracted or lie on the chord (CubicSuperPath.is_line), and a
        subpath's last line as Z when it returns to the start within
        tolerance; it tests both before and after the transform, so both are
        reproduced here. None for a path that does not start with M, or a Z
        followed by anything but M: there the round trip drops or merges
        segments in ways the arrays do not reproduce
        """
        import numpy as np

        kind = self.kind
        T = len(kind)
        isM, isC, isZ = kind == 0, kind == 4, kind == 5
        after_z = np.flatnonzero(isZ) + 1
        if kind[0] != 0 or not isM[after_z[after_z < T]].all():
            return None
        first = np.flatnonzero(isM)  # each subpath's M
        last = np.concatenate((first[1:], [T])) - 1  # and its final segment
        m = transf.matrix

        def tf(x, y):
            return m[0][0] * x + m[0][1] * y + m[0][2], m[1][0] * x + m[1][1] * y + m[1][2]

        def closes(px, py, qx, qy):  # Vector2d.is_close(p, q) with its default tolerances
            dx, dy = px - qx, py - qy
            return np.sqrt(dx * dx + dy * dy) < 1e-8 + 1e-5 * np.sqrt(qx * qx + qy * qy)

        def on(ax, ay, bx, by, cx, cy):  # CubicSuperPath.is_on: a on the chord from b to c
            col = np.abs((bx - ax) * (cy - ay) - (cx - ax) * (by - ay)) < 1e-8
            wx = ((bx <= ax) & (ax <= cx)) | ((cx <= ax) & (ax <= bx))
            wy = ((by <= ay) & (ay <= cy)) | ((cy <= ay) & (ay <= by))
            return col & np.where(ax != bx, wx, wy)

        def is_line(px, py, h1x, h1y, h2x, h2y, nx, ny):  # CubicSuperPath.is_line, curve p to n
            retracted = closes(px, py, h1x, h1y) & closes(h2x, h2y, nx, ny)
            return retracted | (on(h2x, h2y, nx, ny, h1x, h1y) & on(h1x, h1y, px, py, h2x, h2y))

        x, y = self.cx, self.cy
        X, Y = tf(x, y)
        lpre = ~isM & ~isZ  # written as a line before the transform (L, H, V always)
        lpost = lpre.copy()  # and after it
        ci = np.flatnonzero(isC)
        if len(ci):
            A, rel = self.A[ci], self.rel[ci]
            px, py = x[ci - 1], y[ci - 1]  # the curve's start
            h1x, h1y = np.where(rel, px + A[:, 0], A[:, 0]), np.where(rel, py + A[:, 1], A[:, 1])
            h2x, h2y = np.where(rel, px + A[:, 2], A[:, 2]), np.where(rel, py + A[:, 3], A[:, 3])
            lpre[ci] = is_line(px, py, h1x, h1y, h2x, h2y, x[ci], y[ci])
            H1X, H1Y = tf(h1x, h1y)
            H2X, H2Y = tf(h2x, h2y)
            lpost[ci] = is_line(X[ci - 1], Y[ci - 1], H1X, H1Y, H2X, H2Y, X[ci], Y[ci])
        line = lpre | lpost
        # a subpath's last segment closes it when it is a line back to the start:
        # a line before the transform is tested at both stages, a curve that
        # became a line only after it is tested after
        fi = first[last > first]
        la = last[last > first]
        cpre = closes(x[la], y[la], x[fi], y[fi])
        cpost = closes(X[la], Y[la], X[fi], Y[fi])
        isZ = isZ.copy()
        isZ[la[np.where(lpre[la], cpre | cpost, lpost[la] & cpost)]] = True
        rows = np.zeros((T, 7))
        rows[:, 0] = np.where(isM, 0, np.where(isZ, 5, np.where(isC & ~line, 4, 1)))
        rows[:, 5], rows[:, 6] = X, Y
        if len(ci):
            rows[ci, 1], rows[ci, 2], rows[ci, 3], rows[ci, 4] = H1X, H1Y, H2X, H2Y
        return self.to_d(rows)

    def absolute(self, transf):
        """
        One row per segment, (kind, x1, y1, x2, y2, x, y), as
        el.cpath.to_absolute().transform(transf) leaves it: kind 0 for M,
        1 for L (H and V become lines), 4 for C with its handles in x1..y2,
        5 for Z; x, y the end point
        """
        import numpy as np

        kind, A, rel = self.kind, self.A, self.rel
        rows = np.zeros((len(kind), 7))
        rows[:, 0] = np.where((kind == 2) | (kind == 3), 1, kind)
        rows[:, 5], rows[:, 6] = self.cx, self.cy
        ci = np.flatnonzero(kind == 4)
        if len(ci):
            # the start of each curve, (0, 0) before the first segment
            start = np.where((ci > 0)[:, None], np.column_stack((self.cx, self.cy, self.cx, self.cy))[ci - 1], 0.0)
            rows[ci, 1:5] = np.where(rel[ci, None], start + A[ci, :4], A[ci, :4])
        return self.transformed(rows, transf)

    @staticmethod
    def transformed(rows, transf):
        """
        Rows from absolute() with transf applied to every point, in the
        float operations of Transform.apply_to_point
        """
        m = transf.matrix
        X, Y = rows[:, 1::2], rows[:, 2::2]
        out = rows.copy()
        out[:, 1::2] = m[0][0] * X + m[0][1] * Y + m[0][2]
        out[:, 2::2] = m[1][0] * X + m[1][1] * Y + m[1][2]
        return out

    @staticmethod
    def to_d(rows):
        """
        The d attribute for rows from absolute(), as str(Path) writes it
        """
        import numpy as np

        kind = rows[:, 0]
        segs = [
            f"{L} {x:.6g} {y:.6g}"
            for L, x, y in zip(np.where(kind == 0, "M", "L").tolist(), rows[:, 5].tolist(), rows[:, 6].tolist())
        ]
        for i, (a, b, c, d, e, f) in zip(np.flatnonzero(kind == 4).tolist(), rows[kind == 4, 1:].tolist()):
            segs[i] = f"C {a:.6g} {b:.6g} {c:.6g} {d:.6g} {e:.6g} {f:.6g}"
        for i in np.flatnonzero(kind == 5).tolist():
            segs[i] = "Z"
        return " ".join(segs)


def path_bbox(el, rough=False):
    """
    Bounding box (x1, y1, x2, y2) of a path-like element, or None if it has
    no points. A long path element whose d DAttr can read is measured from
    its arrays, without building segment objects. Anything else goes
    through el.cpath: every segment becomes four cubic control points in
    one flat list and the extrema are taken with numpy. rough=True returns
    the control-point hull, an upper bound that skips the extrema.
    """
    import numpy as np

    def from_path(pth):
        """
        The segment walk over el.cpath, for every path
        """
        cp = []  # x0,y0, x1,y1, x2,y2, x3,y3 for each cubic piece
        cx = cy = sx = sy = 0.0
        kx = ky = qx = qy = None  # last cubic / quadratic control, for S and T
        curved = False  # lines only: the hull is already exact
        for seg in pth:
            L = seg.letter
            a = seg.args
            l = L.upper()
            ox, oy = (cx, cy) if L.islower() else (0.0, 0.0)
            if l == "M":
                cx, cy = ox + a[0], oy + a[1]
                sx, sy = cx, cy
                cp += [cx, cy] * 4
                kx = qx = None
            elif l == "Z":
                cp += [cx, cy, cx, cy, sx, sy, sx, sy]
                cx, cy = sx, sy
                kx = qx = None
            elif l in "LHV":
                nx, ny = cx, cy
                if l == "L":
                    nx, ny = ox + a[0], oy + a[1]
                elif l == "H":
                    nx = ox + a[0]
                else:
                    ny = oy + a[0]
                cp += [cx, cy, cx, cy, nx, ny, nx, ny]
                cx, cy = nx, ny
                kx = qx = None
            elif l in "CS":
                if l == "C":
                    x1, y1, x2, y2, nx, ny = (ox + a[0], oy + a[1], ox + a[2],
                                              oy + a[3], ox + a[4], oy + a[5])
                else:
                    x1, y1 = (2 * cx - kx, 2 * cy - ky) if kx is not None else (cx, cy)
                    x2, y2, nx, ny = ox + a[0], oy + a[1], ox + a[2], oy + a[3]
                cp += [cx, cy, x1, y1, x2, y2, nx, ny]
                curved = True
                kx, ky = x2, y2
                cx, cy = nx, ny
                qx = None
            elif l in "QT":
                if l == "Q":
                    x1, y1, nx, ny = ox + a[0], oy + a[1], ox + a[2], oy + a[3]
                else:
                    x1, y1 = (2 * cx - qx, 2 * cy - qy) if qx is not None else (cx, cy)
                    nx, ny = ox + a[0], oy + a[1]
                cp += [cx, cy, cx + (x1 - cx) * 2 / 3, cy + (y1 - cy) * 2 / 3,
                       nx + (x1 - nx) * 2 / 3, ny + (y1 - ny) * 2 / 3, nx, ny]
                curved = True
                qx, qy = x1, y1
                cx, cy = nx, ny
                kx = None
            elif l == "A":
                nx, ny = ox + a[5], oy + a[6]
                nodes = inkex.paths.arc_to_path([cx, cy], (a[0], a[1], a[2], a[3], a[4], nx, ny))
                for n0, n1 in zip(nodes, nodes[1:]):
                    cp += [n0[1][0], n0[1][1], n0[2][0], n0[2][1],
                           n1[0][0], n1[0][1], n1[1][0], n1[1][1]]
                curved = True
                cx, cy = nx, ny
                kx = qx = None
        if not cp:
            return None
        if len(cp) < 400:  # small paths: plain Python beats numpy's call overhead
            if rough or not curved:
                xs, ys = cp[0::2], cp[1::2]
                return (min(xs), min(ys), max(xs), max(ys))
            xs, ys = cp[0::8] + cp[6::8], cp[1::8] + cp[7::8]  # endpoints
            for i in range(0, len(cp), 8):
                for p0, p1, p2, p3, out in ((cp[i], cp[i + 2], cp[i + 4], cp[i + 6], xs),
                                            (cp[i + 1], cp[i + 3], cp[i + 5], cp[i + 7], ys)):
                    a, b, c = 3 * (p3 - p0 + 3 * (p1 - p2)), 6 * (p0 - 2 * p1 + p2), 3 * (p1 - p0)
                    if abs(a) > 1e-12:
                        d = b * b - 4 * a * c
                        ts = [(-b + d ** 0.5) / (2 * a), (-b - d ** 0.5) / (2 * a)] if d >= 0 else []
                    else:
                        ts = [-c / b] if abs(b) > 1e-12 else []
                    for t in ts:
                        if 0 < t < 1:
                            u = 1 - t
                            out.append(u * u * u * p0 + 3 * u * u * t * p1 + 3 * u * t * t * p2 + t * t * t * p3)
            return (min(xs), min(ys), max(xs), max(ys))
        P = np.array(cp).reshape(-1, 4, 2)
        if rough or not curved:
            lo, hi = P.min(axis=(0, 1)), P.max(axis=(0, 1))
        else:
            p0, p1, p2, p3 = P[:, 0], P[:, 1], P[:, 2], P[:, 3]
            lo, hi = np.minimum(p0, p3).min(axis=0), np.maximum(p0, p3).max(axis=0)
            # interior extrema: roots of the derivative a t^2 + b t + c in (0, 1)
            a, b, c = 3 * (p3 - p0 + 3 * (p1 - p2)), 6 * (p0 - 2 * p1 + p2), 3 * (p1 - p0)
            with np.errstate(divide="ignore", invalid="ignore"):
                disc = np.sqrt(np.maximum(b * b - 4 * a * c, 0))
                roots = [(-b + disc) / (2 * a), (-b - disc) / (2 * a), -c / b]
            for t in roots:
                ok = (t > 0) & (t < 1)
                t = np.where(ok, t, 0.5)
                v = ((1 - t) ** 3 * p0 + 3 * (1 - t) ** 2 * t * p1
                     + 3 * (1 - t) * t ** 2 * p2 + t ** 3 * p3)
                lo = np.minimum(lo, np.where(ok, v, np.inf).min(axis=0))
                hi = np.maximum(hi, np.where(ok, v, -np.inf).max(axis=0))
        return (float(lo[0]), float(lo[1]), float(hi[0]), float(hi[1]))

    bb = None
    if el.tag == BaseElementCache.path_tag:
        d = el.get("d", "")
        if len(d) >= 2000:  # numpy's call overhead outweighs the parse on short paths
            try:
                bb = DAttr(d).bbox(rough)
            except ValueError:
                pass
    if bb is None:
        bb = from_path(el.cpath)
    return bb


def bounding_box2(
    self,
    dotransform=True,
    includestroke=True,
    roughpath=False,
    parsed=False,
    includeclipmask=True,
):
    """
    Cached bounding box that requires no command call
    Uses extents for text
    dotransform: whether or not we want the element's bbox or its true
                 transformed bbox
    includestroke: whether or not to add the stroke to the calculation
    roughpath: use control points for a path's bbox, which is faster and an
               upper bound for the true bbox
    """
    if not (hasattr(self, "_cbbox")):
        self._cbbox = dict()
    inputs = (dotransform, includestroke, roughpath, parsed, includeclipmask)
    if inputs not in self._cbbox:
        try:
            ret = bbox(None)
            if self.tag in ttags:
                # The character walk depends only on parsed; share it across
                # the transform/stroke/rough/clip variants of the key
                tkey = ("text", parsed)
                if tkey not in self._cbbox:
                    self._cbbox[tkey] = self.parsed_text.get_full_extent(
                        parsed=parsed
                    )
                ret = self._cbbox[tkey]
            elif self.tag in cpath_support_tags:
                if self.tag == line_tag:
                    bb = None
                    if len(self.cpath) > 0:
                        x = [ipx(self.get("x1", "0")), ipx(self.get("x2", "0"))]
                        y = [ipx(self.get("y1", "0")), ipx(self.get("y2", "0"))]
                        bb = (min(x), min(y), max(x), max(y))
                else:
                    bb = path_bbox(self, rough=roughpath)
                if bb is not None:
                    swd = ipx(self.cspecified_style.get("stroke-width", "0px"))
                    if self.cspecified_style.get("stroke") in NONES or not (
                        includestroke
                    ):
                        swd = 0
                    ret = bbox(
                        [
                            bb[0] - swd / 2,
                            bb[1] - swd / 2,
                            bb[2] - bb[0] + swd,
                            bb[3] - bb[1] + swd,
                        ]
                    )

            elif self.tag in grouplike_tags:
                for kid in list2(self):
                    dbb = bounding_box2(
                        kid,
                        dotransform=False,
                        includestroke=includestroke,
                        roughpath=roughpath,
                        parsed=parsed,
                    )
                    if not (dbb.isnull):
                        ret = ret.union(dbb.transform(kid.ctransform))
            elif isinstance(self, (inkex.Image)):
                ret = bbox(self.xywh())
            elif isinstance(self, (inkex.Use,)):
                lel = self.get_link("xlink:href")
                if lel is not None:
                    ret = bounding_box2(
                        lel, dotransform=False, roughpath=roughpath, parsed=parsed
                    )

                    # clones have the transform of the link, followed by any
                    # xy transform
                    xyt = inkex.Transform(
                        "translate({0},{1})".format(
                            ipx(self.get("x", "0")), ipx(self.get("y", "0"))
                        )
                    )
                    ret = ret.transform(xyt @ lel.ctransform)

            if not (ret.isnull):
                if includeclipmask:
                    for cmv in ["clip-path", "mask"]:
                        clip = self.get_link(cmv, llget=True)
                        if clip is not None and clip != self.getparent():
                            # ignore self-clipping
                            cbb = bounding_box2(
                                clip,
                                dotransform=False,
                                includestroke=False,
                                roughpath=roughpath,
                                parsed=parsed,
                            )
                            if not (cbb.isnull):
                                ret = ret.intersection(cbb)
                            else:
                                ret = bbox(None)

                if dotransform:
                    if not (ret.isnull):
                        ret = ret.transform(self.ccomposed_transform)
        except:
            # For some reason errors are occurring silently
            import traceback

            inkex.utils.debug(traceback.format_exc())
        self._cbbox[inputs] = ret
    return self._cbbox[inputs]


def set_cbbox(self, val):
    """Invalidates the cached bounding box."""
    if val is None and hasattr(self, "_cbbox"):
        delattr(self, "_cbbox")


inkex.BaseElement.cbbox = property(bounding_box2, set_cbbox)
inkex.BaseElement.bounding_box2 = bounding_box2

bb2_support = (
    inkex.TextElement,
    inkex.FlowRoot,
    inkex.Image,
    inkex.Use,
    inkex.SvgDocumentElement,
    inkex.Group,
    inkex.Layer,
) + BaseElementCache.cpath_support
bb2_support_tags = tags(bb2_support)


masktag = inkex.addNS("mask", "svg")


def isMask(el):
    return el.tag == masktag


# cprofile tic and toc
def ctic():
    import cProfile

    global pr
    pr = cProfile.Profile()
    pr.enable()


def ctoc():
    import io, pstats

    global pr
    pr.disable()
    s = io.StringIO()
    sortby = pstats.SortKey.CUMULATIVE
    profiledir = os.path.dirname(os.path.abspath(__file__))
    try:
        pr.dump_stats(os.path.abspath(os.path.join(profiledir, "cprofile.prof")))
        ps = pstats.Stats(pr, stream=s).sort_stats(sortby)
        ps.print_stats()
        ppath = os.path.abspath(os.path.join(profiledir, "cprofile.csv"))

        result = s.getvalue()
        prefix = result.split("ncalls")[0]
        # chop the string into a csv-like buffer
        result = "ncalls" + result.split("ncalls")[-1]
        result = "\n".join(
            [",".join(line.rstrip().split(None, 5)) for line in result.split("\n")]
        )
        result = prefix + "\n" + result
        with open(ppath, "w") as f:
            f.write(result)
    except OSError:  # occasional irreproducible error, doesn't matter
        return


def Run_SI_Extension(effext, name):
    Version_Check(name)

    def run_and_cleanup():
        effext.run()
        # flush_stylesheet_entries(effext.svg)

    alreadyran = False
    lprofile = os.getenv("LINEPROFILE") == "True"
    cprofile = os.getenv("SI_PROFILE") == "1" and not lprofile
    if cprofile or lprofile:
        profiledir = get_script_path()
        if cprofile:
            ctic()
        if lprofile:
            # try:
                from line_profiler import LineProfiler

                lp = LineProfiler()
                from inkex.text import parser
                from inkex.text import font_properties
                import speedups  # noqa
                from inkex.text import cache
                import remove_kerning
                from inspect import getmembers, isfunction, isclass, getmodule

                fns = []
                for m in [
                    sys.modules[__name__],
                    parser,
                    remove_kerning,
                    Style,
                    font_properties,
                    inkex.transforms,
                    getmodule(effext),
                    speedups,
                    cache,
                ]:
                    fns += [v[1] for v in getmembers(m, isfunction)]
                    for c in getmembers(m, isclass):
                        if getmodule(c[1]) is m:
                            fns += [v[1] for v in getmembers(c[1], isfunction)]
                            for p in getmembers(
                                c[1], lambda o: isinstance(o, property)
                            ):
                                if p[1].fget is not None:
                                    fns += [p[1].fget]
                                if p[1].fset is not None:
                                    fns += [p[1].fset]
                for fn in fns:
                    lp.add_function(fn)
                lp.add_function(ipx.__wrapped__)
                lp.add_function(font_properties.true_style.__wrapped__)
                lp.add_function(speedups.transform_to_matrix.__wrapped__)
                lp.add_function(Style.parse_str.__wrapped__)

                lp(run_and_cleanup)()
                import io

                stdouttrap = io.StringIO()
                lp.dump_stats(
                    os.path.abspath(os.path.join(profiledir, "lprofile.prof"))
                )
                lp.print_stats(stdouttrap)

                ppath = os.path.abspath(os.path.join(profiledir, "lprofile.csv"))
                result = stdouttrap.getvalue()
                with open(ppath, "w", encoding="utf-8") as f:
                    f.write(result)

                # Copy lprofile.csv to the profiles subdirectory
                profiles_dir = os.path.join(os.path.dirname(ppath), "profiles")
                if not os.path.exists(profiles_dir):
                    os.makedirs(profiles_dir)
                from datetime import datetime
                import shutil

                timestamp = datetime.now().strftime("%Y-%m-%dT%H-%M-%S")
                new_filename = f"lprofile_{timestamp}.csv"
                dst_path = os.path.join(profiles_dir, new_filename)
                shutil.copy2(ppath, dst_path)

                alreadyran = True
            # except ImportError:
            #     pass

    if not (alreadyran):
        try:
            run_and_cleanup()
        except lxml.etree.XMLSyntaxError:
            try:
                # Try getting Inkscape to write a new clean copy
                s = effext
                s.parse_arguments(sys.argv[1:])
                if s.options.input_file is None:
                    s.options.input_file = sys.stdin
                elif "DOCUMENT_PATH" not in os.environ:
                    os.environ["DOCUMENT_PATH"] = s.options.input_file

                def overwrite_output(filein, fileout):
                    try:
                        os.remove(fileout)
                    except:
                        pass
                    arg2 = [
                        inkex.inkscape_system_info.binary_location,
                        "--export-filename",
                        fileout,
                        filein,
                    ]
                    subprocess_repeat(arg2)

                tmpname = s.options.input_file.strip(".svg") + "_tmp.svg"
                overwrite_output(s.options.input_file, tmpname)
                os.remove(s.options.input_file)
                os.rename(tmpname, s.options.input_file)
                try:
                    run_and_cleanup()
                except lxml.etree.XMLSyntaxError:
                    # Try removing problematic bytes
                    with open(s.options.input_file, "rb") as f:
                        bytes_content = f.read()
                    cleaned_content = bytes_content.decode("utf-8", errors="ignore")
                    nfin = s.options.input_file.strip(".svg") + "_tmp.svg"
                    with open(nfin, "w", encoding="utf-8") as f:
                        f.write(cleaned_content)
                    os.remove(s.options.input_file)
                    os.rename(tmpname, s.options.input_file)
                    run_and_cleanup()
            except:
                inkex.utils.errormsg(
                    "Error reading file! Extensions can only run on SVG files.\n\nIf this is a file imported from another format, try saving as an SVG and restarting Inkscape. Alternatively, try pasting the contents into a new document."
                )
    if cprofile:
        ctoc()
    write_debug()

    # Display accumulated caller info if any
    # from inkex.transforms import callinfo
    global callinfo
    try:
        callinfo
    except:
        callinfo = dict()
    sorted_items = sorted(callinfo.items(), key=lambda x: x[1], reverse=True)
    for key, value in sorted_items:
        idebug(f"{key}: {value}")


# Patch Style string conversion to restore single-quote strings
# Do not delete, needed in future maybe
# FQUOTE = r'^[^\'"]*\"'
# def swap_quotes(s):
#     return s.translate(str.maketrans({"'": '"', '"': "'"}))
# def to_str(self, sep=";"):
#     return sep.join(
#         [f"{key}:{value}" if not re.search(FQUOTE, str(value)) else f"{key}:{swap_quotes(value)}" for key, value in self.items()]
#     )
# def __str__(self):
#     return ";".join(
#         [f"{key}:{value}" if not re.search(FQUOTE, str(value)) else f"{key}:{swap_quotes(value)}" for key, value in self.items()]
#     )
# inkex.Style.to_str = to_str
# inkex.Style.__str__ = __str__

# Patch arc_to_path to handle the case where norm(OA) or norm(OB)
# evaluates to zero, which crashes the original on acos(OA[0] / norm(OA)).
from inkex.paths import matprod, rotmat, applymat, norm
from math import pi, sqrt, acos, tan, cos, sin

def _safe_arc_to_path(point, params):
    """Approximates an arc with cubic bezier segments. Patched to treat
    a collapsed OA/OB as degenerate, avoiding ZeroDivisionError."""
    # pylint: disable=invalid-name, too-many-locals
    A = point[:]
    rx, ry, teta, longflag, sweepflag, x2, y2 = params[:]
    teta = teta * pi / 180.0
    B = [x2, y2]
    if rx == 0 or ry == 0 or A == B:
        return [[A[:], A[:], A[:]], [B[:], B[:], B[:]]]
    mat = matprod((rotmat(teta), [[1.0 / rx, 0.0], [0.0, 1.0 / ry]], rotmat(-teta)))
    applymat(mat, A)
    applymat(mat, B)
    k = [-(B[1] - A[1]), B[0] - A[0]]
    d = k[0] * k[0] + k[1] * k[1]
    k[0] /= sqrt(d)
    k[1] /= sqrt(d)
    d = sqrt(max(0, 1 - d / 4.0))
    if longflag == sweepflag:
        d *= -1
    O = [(B[0] + A[0]) / 2.0 + d * k[0], (B[1] + A[1]) / 2.0 + d * k[1]]
    OA = [A[0] - O[0], A[1] - O[1]]
    OB = [B[0] - O[0], B[1] - O[1]]
    nOA, nOB = norm(OA), norm(OB)
    if nOA == 0 or nOB == 0:
        return [[point[:], point[:], point[:]], [[x2, y2], [x2, y2], [x2, y2]]]
    start = acos(OA[0] / nOA)
    if OA[1] < 0:
        start *= -1
    end = acos(OB[0] / nOB)
    if OB[1] < 0:
        end *= -1
    if sweepflag and start > end:
        end += 2 * pi
    if (not sweepflag) and start < end:
        end -= 2 * pi
    NbSectors = int(abs(start - end) * 2 / pi) + 1
    dTeta = (end - start) / NbSectors
    v = 4 * tan(dTeta / 4.0) / 3.0
    p = []
    for i in range(0, NbSectors + 1, 1):
        angle = start + i * dTeta
        v1 = [
            O[0] + cos(angle) - (-v) * sin(angle),
            O[1] + sin(angle) + (-v) * cos(angle),
        ]
        pt = [O[0] + cos(angle), O[1] + sin(angle)]
        v2 = [O[0] + cos(angle) - v * sin(angle), O[1] + sin(angle) + v * cos(angle)]
        p.append([v1, pt, v2])
    p[0][0] = p[0][1][:]
    p[-1][2] = p[-1][1][:]
    mat = matprod((rotmat(teta), [[rx, 0], [0, ry]], rotmat(-teta)))
    for pts in p:
        applymat(mat, pts[0])
        applymat(mat, pts[1])
        applymat(mat, pts[2])
    return p

inkex.paths.arc_to_path = _safe_arc_to_path


def nonascii(c):
    """Returns True if the character is non-ASCII."""
    return ord(c) >= 128


def nonletter(c):
    """Returns True if the character is not a letter."""
    return not ((ord(c) >= 65 and ord(c) <= 90) or (ord(c) >= 97 and ord(c) <= 122))


fixwith = {
    "Avenir": (nonletter, "'Avenir Next', 'Arial'"),
    "Whitney": (nonascii, "'Avenir Next', 'Arial'"),
    "Whitney Book": (nonascii, "'Avenir Next', 'Arial'"),
}
fw2 = {k.lower(): val for k, val in fixwith.items()}


def shouldfixfont(ffam):
    """Checks if the font needs fixing based on non-ASCII or non-letter characters."""
    shouldfix = (
        ffam is not None
        and ffam.split(",")[0].strip("'").strip('"').lower() in fw2.keys()
    )
    fixw = (
        None if not shouldfix else fw2[ffam.split(",")[0].strip("'").strip('"').lower()]
    )
    return shouldfix, fixw


def character_fixer(els):
    """Fixes characters in a list of elements based on their text style."""
    from inkex.text.parser import TextTree, TYP_TEXT
    for elem in els:
        tree = TextTree(elem)
        for _, typ, tel, sel, txt in tree.dgenerator():
            if txt is not None and len(txt) > 0:
                sty = sel.cspecified_style
                shouldfix, fixw = shouldfixfont(sty.get("font-family"))
                if shouldfix:
                    # replace_non_ascii_font(sel, fixw)
                    elem.set("xml:space", "preserve")  # so spaces don't vanish
                    fixcondition, fixw = fixw

                    if all(fixcondition(c) for c in txt) and typ == TYP_TEXT:
                        sel.cstyle["font-family"] = fixw
                    else:
                        prev_nonascii = False
                        for j, c in enumerate(reversed(txt)):
                            i = len(txt) - 1 - j
                            if fixcondition(c):
                                if not prev_nonascii:
                                    t = Tspan()
                                    t.text = c
                                    if typ == TYP_TEXT:
                                        tbefore = tel.text[0:i]
                                        tafter = tel.text[i + 1 :]
                                        tel.text = tbefore
                                        tel.insert(0, t)
                                        t.tail = tafter
                                    else:
                                        tbefore = tel.tail[0:i]
                                        tafter = tel.tail[i + 1 :]
                                        tel.tail = tbefore
                                        grp = tel.getparent()
                                        # parent is a Tspan, so insert it into
                                        # the grandparent
                                        grp.insert(grp.index(tel) + 1, t)
                                        # after the parent
                                        t.tail = tafter
                                    t.cstyle = Style(
                                        "font-family:" + fixw + ";baseline-shift:0%"
                                    )
                                else:
                                    t.text = c + t.text
                                    if typ == TYP_TEXT:
                                        tel.text = tel.text[0:i]
                                    else:
                                        tel.tail = tel.tail[0:i]
                                if tel.text is not None and tel.text == "":
                                    tel.text = None
                                if tel.tail is not None and tel.tail == "":
                                    tel.tail = None
                            prev_nonascii = nonascii(c)


spantags = tags((Tspan, inkex.FlowPara, inkex.FlowSpan))
TEtag = inkex.TextElement.ctag


def replace_non_ascii_font(elem, newfont, *args):
    """Replaces non-ASCII characters in an element with a specified font."""

    def alltext(elem):
        astr = elem.text
        if astr is None:
            astr = ""
        for k in list(elem):
            if k.tag in spantags:
                astr += alltext(k)
                tlv = k.tail
                if tlv is None:
                    tlv = ""
                astr += tlv
        return astr

    forcereplace = len(args) > 0 and args[0]
    if forcereplace or any(nonascii(c) for c in alltext(elem)):
        alltxt = [elem.text]
        elem.text = ""
        for k in list(elem):
            if k.tag in spantags:
                dupe = k.duplicate()
                alltxt.append(dupe)
                alltxt.append(k.tail)
                k.tail = ""
                k.delete()
        lstspan = None
        for t in alltxt:
            if t is None:
                pass
            elif isinstance(t, str):
                chks = []
                sind = 0
                for i in range(1, len(t)):
                    # split into chunks based on whether unicode or not
                    if nonletter(t[i - 1]) != nonletter(t[i]):
                        chks.append(t[sind:i])
                        sind = i
                chks.append(t[sind:])
                sty = "baseline-shift:0%;"
                for chk in chks:
                    if any(nonletter(c) for c in chk):
                        chk = chk.replace(" ", "\u00a0")
                        # spaces can disappear, replace with NBSP
                        if elem.croot is not None:
                            nts = Tspan()
                            elem.append(nts)
                            nts.text = chk
                            nts.cstyle = Style(sty + "font-family:" + newfont)
                            nts.cspecified_style = None
                            nts.ccomposed_transform = None
                            lstspan = nts
                    else:
                        if lstspan is None:
                            elem.text = chk
                        else:
                            lstspan.tail = chk
            elif t.tag in spantags:
                replace_non_ascii_font(t, newfont, True)
                elem.append(t)
                t.cspecified_style = None
                t.ccomposed_transform = None
                lstspan = t

    # Inkscape automatically prunes empty text/tails
    # Do the same so future parsing is not affected
    if elem.tag == TEtag:
        for ddv in elem.iter('*'):
            if ddv.text is not None and ddv.text == "":
                ddv.text = None
            if ddv.tail is not None and ddv.tail == "":
                ddv.tail = None


def split_text(elem):
    """
    Splits a text or tspan into its constituent blocks of text
    (i.e., each text and each tail in separate hierarchies)
    """
    dups = []
    dds = elem.descendants2()
    from inkex.text.parser import TextTree
    for dgen in reversed(list(TextTree(elem).dgenerator())):
        _, _, _, sel, txt = dgen
        if txt is not None:
            # For each block of text, spin off a copy of the structure
            # that only has this block and only the needed ancestors.
            dup = elem.duplicate()
            d2s = dup.descendants2()
            mydup = d2s[dds.index(sel)]
            ancs = mydup.ancestors2(includeme=True)
            for dd2 in d2s:
                dd2.text = None
                dd2.tail = None
                if dd2 not in ancs:
                    dd2.delete()
            mydup.text = txt
            dups = [dup] + dups
    if len(dups) > 0 and elem.tail is not None:
        dups[-1].tail = elem.tail
    elem.delete()
    return dups


def Version_Check(caller):
    siv = "v1.4.26"  # Scientific Inkscape version
    maxsupport = "1.5.0"
    minsupport = "1.1.0"

    logname = "Log.txt"
    NFORM = 200

    maxsupp = inkex.vparse(maxsupport)
    minsupp = inkex.vparse(minsupport)

    try:
        f = open(logname, "r")
        d = f.readlines()
        f.close()
    except:
        d = []

    displayedform = False
    if len(d) > 0:
        displayedform = d[-1] == "Displayed form screen"
        if displayedform:
            d = d[: len(d) - 1]

    prevvp = [inkex.vparse(dv[-6:]) for dv in d]
    if (inkex.ivp[0] < minsupp[0] or inkex.ivp[1] < minsupp[1]) and not (
        inkex.ivp in prevvp
    ):
        msg = (
            "For best results, Scientific Inkscape requires Inkscape version "
            + minsupport
            + " or higher. "
            + "You are running an older version—all features may not work as expected.\n\nThis is a one-time message.\n\n"
        )
        inkex.utils.errormsg(msg)
    if (inkex.ivp[0] > maxsupp[0] or inkex.ivp[1] > maxsupp[1]) and not (
        inkex.ivp in prevvp
    ):
        msg = (
            "For best results, Scientific Inkscape requires Inkscape version "
            + maxsupport
            + " or lower. "
            + "You are running a newer version—you must be from the future!\n\n"
            + "It might work, it might not. Check if there is a more recent version of Scientific Inkscape available. \n\nThis is a one-time message.\n\n"
        )
        inkex.utils.errormsg(msg)

    from datetime import datetime

    dt = datetime.now().strftime("%Y.%m.%d, %H:%M:%S")
    d.append(
        dt
        + " Running "
        + caller
        + " "
        + siv
        + ", Inkscape v"
        + inkex.__version__
        + "\n"
    )

    if len(d) > NFORM:
        d = d[-NFORM:]
        if not (displayedform):
            sif3 = "dt9mt3Br6"
            sif1 = "https://forms.gle/"
            sif2 = "RS6HythP"
            msg = (
                f"You have run Scientific Inkscape extensions over {NFORM} times! Thank you for being such a dedicated user!"
                "\n\nBuilding and maintaining Scientific Inkscape is a time-consuming job,"
                " and I have no real way of tracking the number of active users. For reporting purposes, I would greatly "
                "appreciate it if you could sign my guestbook to indicate that you use Scientific Inkscape. "
                f"It is located at\n\n{sif1}{sif2}{sif3}"
                "\n\nPlease note that this is a one-time message. "
                "You will never get this message again, so please copy the URL before you click OK.\n\n"
            )
            inkex.utils.errormsg(msg)
        d.append("Displayed form screen")

    try:
        f = open(logname, "w")
        f.write("".join(d))
        f.close()
    except:
        err_msg = (
            "Error: You do not have write access to the directory where the Scientific Inkscape "
            "extensions are installed. You may have not installed them in the correct location. "
            "\n\nMake sure you install them in the User Extensions directory, not the Inkscape Extensions "
            "directory."
        )
        inkex.utils.errormsg(err_msg)
        quit()
