#!/usr/bin/env python3
"""Reserve, publish, replace, and remove vet2vet.shklr.org keepsakes.

Uses the machine's existing Git credentials. No keys or tokens are stored.
"""
import argparse
import contextlib
import fcntl
import hashlib
import html
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.request
import zlib
from pathlib import Path
from urllib.parse import quote, urlsplit

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent
BASES = {
    "files": "https://sergioshklr.github.io/keepsakes/",
    "memorial": "https://sergioshklr.github.io/memorial/",
}
REMOTES = {
    "qr": "https://github.com/sergioSHKLR/qr.git",
    "files": "https://github.com/sergioSHKLR/keepsakes.git",
    "memorial": "https://github.com/sergioSHKLR/memorial.git",
}
PATH_RE = re.compile(r"samples/[a-z0-9]+(?:-[a-z0-9]+)*/[a-z0-9]+(?:-[a-z0-9]+)*-keepsake\.pdf")
PROTECTED = {Path("/workspace/qr"), Path("/workspace/memorial-main"), Path("/workspace/memorial-3i"), Path("/workspace/vet2vet")}
RETENTION = """GitHub may still retain old commits after a force-push: forks, other clones,
cached views accessible by commit SHA, and pull request references can keep copies.
GitHub Support is needed to request removal of GitHub's remaining cached copies and
pull request references; Support handles eligible sensitive-data requests only.
Fork owners must clean or delete their forks. Other clones must be discarded and
re-created. Do not merge or push an old clone back into these repositories."""


SETTINGS = json.loads((ROOT / "publisher-settings.json").read_text())
LEGACY_FOLDER = "samples"


def configure(settings):
    SETTINGS.update(settings)
    for key in ("short_url", "pdf_url", "lookup_url"):
        value = SETTINGS[key]
        u = urlsplit(value)
        if u.scheme != "https" or not u.hostname or u.username or u.password:
            fail(key + " must be a public HTTPS address without credentials")
    SETTINGS["short_url"] = SETTINGS["short_url"].rstrip("/")
    SETTINGS["pdf_url"] = SETTINGS["pdf_url"].rstrip("/") + "/"
    if urlsplit(SETTINGS["short_url"]).path:
        fail("short_url must be the root of a website")
    folder = SETTINGS["pdf_folder"].strip("/")
    if not re.fullmatch(r"[A-Za-z0-9_-]+(?:/[A-Za-z0-9_-]+)*", folder):
        fail("pdf_folder must be a relative folder such as samples")
    SETTINGS["pdf_folder"] = folder
    BASES["files"] = SETTINGS["pdf_url"]
    REMOTES["qr"] = SETTINGS["short_remote"]
    REMOTES["files"] = SETTINGS["pdf_remote"]
    if BASES["files"] == BASES["memorial"] or REMOTES["files"].removesuffix(".git") == REMOTES["memorial"].removesuffix(".git"):
        fail("new keepsakes must not be stored in the main memorial app repository")


class Error(Exception):
    pass


def fail(message):
    raise Error(message)


def run(args, data=None, env=None, check=True, binary=False):
    e = os.environ.copy()
    e.update({"GIT_TERMINAL_PROMPT": "0", "PYTHONDONTWRITEBYTECODE": "1"})
    if env:
        e.update(env)
    try:
        p = subprocess.run([str(a) for a in args], input=data, capture_output=True,
                           text=not binary, env=e)
    except FileNotFoundError:
        fail("required command not found: " + str(args[0]))
    if check and p.returncode:
        err = p.stderr.decode(errors="replace") if binary else p.stderr
        out = p.stdout.decode(errors="replace") if binary else p.stdout
        fail("command failed: " + " ".join(str(a) for a in args[:3]) + "\n" + (err or out).strip())
    return p


def g(repo, *args, **kwargs):
    out = run(["git", "-C", str(repo), *args], **kwargs)
    if not kwargs.get("check", True):
        return out.stdout.strip() if out.returncode == 0 else ""
    return out.stdout if kwargs.get("binary") else out.stdout.strip()


def status(repo):
    return run(["git", "-C", str(repo), "status", "--porcelain", "--untracked-files=all"]).stdout


def slugify(text):
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def normalize(code):
    code = code.strip()
    if not re.fullmatch(r"[A-Za-z0-9]{4}", code):
        fail("code must be four letters or digits")
    return code.upper()


def short(code):
    return SETTINGS["short_url"].upper() + "/" + code


def matches(value, code):
    if not isinstance(value, str):
        return False
    bases = {SETTINGS["short_url"]}
    return any(re.fullmatch(re.escape(base) + "/" + re.escape(code) + r"/?", value,
                            flags=re.IGNORECASE | re.ASCII) for base in bases)


def sha(data):
    return hashlib.sha256(data).hexdigest()


class Context:
    def __init__(self, args):
        self.args = args
        qr = Path(args.qr_repo or ROOT).resolve()
        settings_path = Path(args.settings).resolve() if args.settings else qr / "publisher-settings.json"
        if not settings_path.exists() and not args.settings:
            settings_path = ROOT / "publisher-settings.json"
        configure(json.loads(settings_path.read_text()))

        def location(value):
            path = Path(value).expanduser()
            return (path if path.is_absolute() else qr / path).resolve()

        self.repos = {
            "qr": qr,
            "files": location(args.pdf_repo or SETTINGS["pdf_repo"]),
            "memorial": location(args.memorial_repo or SETTINGS.get("memorial_repo", "/workspace/keepsake-publisher-memorial")),
        }
        for key, repo in self.repos.items():
            if repo in PROTECTED:
                fail("refusing to use protected checkout " + str(repo) + "; use a separate clone")
        if self.repos["files"] == self.repos["memorial"]:
            fail("new keepsakes must not use the memorial app repository")
        self.qr = qr
        self.combined = self.repos["files"] == qr
        if self.combined and REMOTES["files"] != REMOTES["qr"]:
            fail("a combined short-link and PDF repository must use the same remote")
        self.keys = ("qr",) if self.combined else ("qr", "files")
        self.links = load_module("keepsake_links", qr / "links.py")
        self.links.SETTINGS.update(SETTINGS)

    def destination(self, entry):
        if entry.get("removed"):
            fail("this code is retired and can never be reused")
        url = entry["url"]
        for key, base in BASES.items():
            if url.startswith(base):
                path = url[len(base):]
                folder = LEGACY_FOLDER if key == "memorial" else SETTINGS["pdf_folder"]
                pattern = (re.escape(folder) + r"/[a-z0-9]+(?:-[a-z0-9]+)*/"
                           r"[a-z0-9]+(?:-[a-z0-9]+)*-keepsake\.pdf")
                if re.fullmatch(pattern, path):
                    return key, path, self.repos[key] / path
        fail("this code does not identify a keepsake PDF: " + url)

    def check_repo(self, key):
        repo = self.repos[key]
        if not (repo / ".git").exists():
            fail("missing " + key + " Git repository: " + str(repo))
        top = Path(g(repo, "rev-parse", "--show-toplevel")).resolve()
        if top != repo:
            fail("unexpected Git root: " + str(top))
        branch = g(repo, "symbolic-ref", "--quiet", "--short", "HEAD", check=False)
        # symbolic-ref failure is handled below.
        if branch not in ("main", "keepsake-publisher", "draft/hosted-keepsake-removal"):
            fail(str(repo) + " must be on main or a dedicated keepsake branch (current: " + str(branch) + ")")
        state = status(repo)
        if state.strip():
            fail("working tree is not clean: " + str(repo) + "\n" + state.rstrip())
        gd = Path(g(repo, "rev-parse", "--absolute-git-dir"))
        for marker in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply"):
            if (gd / marker).exists():
                fail("Git operation in progress in " + str(repo))
        return repo



def render(pdf, prefix, page=1, dpi=200):
    run(["pdftoppm", "-f", str(page), "-l", str(page), "-r", str(dpi), "-png", pdf, prefix])
    images = sorted(Path(prefix).parent.glob(Path(prefix).name + "-*.png"))
    if len(images) != 1:
        fail("could not render PDF page " + str(page))
    return images[0]


def decode_qr(pdf, tmp):
    for dpi in (200, 300, 400):
        image = render(pdf, tmp / ("qr-" + str(dpi)), dpi=dpi)
        found = set()
        if shutil.which("zbarimg"):
            p = run(["zbarimg", "-q", "--raw", "-Sdisable", "-Sqrcode.enable", image], check=False)
            if p.returncode not in (0, 4):
                fail("QR decoder failed: " + p.stderr.strip())
            found.update(line for line in p.stdout.splitlines() if line)
        else:
            try:
                import cv2
            except ImportError:
                fail("install zbar-tools or opencv-python to decode QR codes")
            im = cv2.imread(str(image))
            ok, values, _, _ = cv2.QRCodeDetector().detectAndDecodeMulti(im)
            if ok:
                found.update(v for v in values if v)
            value = cv2.QRCodeDetector().detectAndDecode(im)[0]
            if value:
                found.add(value)
        if found:
            return sorted(found)
    fail("could not decode a QR code on page 1")


def obj(value):
    return value.get_object() if value is not None and hasattr(value, "get_object") else value


def read_pdf(path):
    from pypdf import PdfReader
    try:
        r = PdfReader(str(path), strict=False)
        if r.is_encrypted:
            fail("encrypted PDFs are not supported")
        if len(r.pages) < 2:
            fail("PDF must contain the plate and at least one explanation page")
        return r
    except Error:
        raise
    except Exception as e:
        fail("could not read PDF: " + str(e))


ACTION_TYPES = {
    "/GoTo", "/GoToR", "/GoToE", "/GoTo3DView", "/URI", "/Launch", "/Thread",
    "/Sound", "/Movie", "/Hide", "/Named", "/SubmitForm", "/ResetForm", "/ImportData",
    "/JavaScript", "/SetOCGState", "/Rendition", "/Trans", "/RichMediaExecute",
}
EXTERNAL_KEYS = {"/GoToR", "/GoToE", "/Launch", "/JavaScript", "/SubmitForm", "/ImportData"}


def check_external(reader, code, decoded=None):
    """Inspect compressed and uncompressed PDF objects, including bookmarks and actions."""
    from pypdf.generic import ArrayObject, DictionaryObject, IndirectObject

    problems = []
    seen = set()
    kept = []

    def uri(value):
        value = str(obj(value))
        if not matches(value, code):
            problems.append("external link: " + value)

    def action(value):
        value = obj(value)
        if value is None:
            return
        if isinstance(value, ArrayObject):
            for v in value:
                action(v)
            return
        if not isinstance(value, DictionaryObject):
            return
        marker = ("action", id(value))
        if marker in seen:
            return
        seen.add(marker)
        kept.append(value)
        kind = str(value.get("/S", ""))
        if kind == "/URI":
            uri(value.get("/URI", ""))
        elif kind == "/GoTo":
            pass
        elif kind == "/Named" and str(value.get("/N")) in ("/NextPage", "/PrevPage", "/FirstPage", "/LastPage"):
            pass
        else:
            problems.append("unsupported or external PDF action: " + (kind or "unknown"))
        if "/Next" in value:
            action(value["/Next"])

    stack = [reader.trailer]
    # Include every indexed object, even those not reached from the catalog.
    numbers = set()
    for generation, entries in reader.xref.items():
        for number in entries:
            if number:
                numbers.add((number, generation))
    for number in getattr(reader, "xref_objStm", {}):
        numbers.add((number, 0))
    for number, generation in numbers:
        stack.append(IndirectObject(number, generation, reader))

    while stack:
        value = stack.pop()
        if isinstance(value, IndirectObject):
            key = (value.idnum, value.generation)
            if key in seen:
                continue
            seen.add(key)
            value = value.get_object()
        if isinstance(value, DictionaryObject):
            key = ("dict", id(value))
            if key in seen:
                continue
            seen.add(key)
            kept.append(value)
            typ = str(value.get("/Type", ""))
            sub = str(value.get("/Subtype", ""))
            kind = str(value.get("/S", ""))
            if "/URI" in value:
                u = obj(value["/URI"])
                if isinstance(u, DictionaryObject):
                    if "/Base" in u:
                        problems.append("PDF defines an external base URI: " + str(u["/Base"]))
                else:
                    uri(u)
            if typ == "/Action" or kind in EXTERNAL_KEYS:
                action(value)
            if "/OpenAction" in value:
                opened = obj(value["/OpenAction"])
                if isinstance(opened, DictionaryObject):
                    action(opened)
            if "/AA" in value:
                aa = obj(value["/AA"])
                if isinstance(aa, DictionaryObject):
                    for a in aa.values():
                        action(a)
            if "/A" in value:
                a = obj(value["/A"])
                if isinstance(a, DictionaryObject) and (
                    typ != "/StructElem" and
                    (sub in ("/Link", "/Widget", "/Screen") or str(a.get("/S", "")) in ACTION_TYPES)
                ):
                    action(a)
            if sub in ("/FileAttachment", "/RichMedia", "/Screen", "/Movie", "/Sound", "/3D"):
                problems.append("PDF contains an attachment or active content: " + sub)
            if "/EmbeddedFiles" in value or "/EF" in value:
                problems.append("PDF contains an embedded file")
            if "/FS" in value and sub == "/Link":
                problems.append("PDF contains a file-system link")
            # External stream data and reference XObjects.
            if hasattr(value, "get_data") and ("/F" in value or "/Ref" in value):
                problems.append("PDF stream refers to external content")
            for k, v in value.items():
                if k in ("/Parent", "/P"):
                    continue
                stack.append(v)
        elif isinstance(value, ArrayObject):
            key = ("array", id(value))
            if key in seen:
                continue
            seen.add(key)
            kept.append(value)
            stack.extend(value)
    if problems:
        fail("refused PDF:\n  " + "\n  ".join(sorted(set(problems))))


def verify_backlinks(path):
    r = read_pdf(path)
    stamp = load_module("keepsake_stamp", ROOT / "publisher" / "stamp_backlinks.py")
    root = obj(r.trailer["/Root"])
    oc = obj(root.get("/OCProperties"))
    if not oc:
        fail("prepared PDF has no screen-only Back-link layer")
    default = obj(oc["/D"])
    layers = []
    for ref in obj(oc["/OCGs"]):
        layer = obj(ref)
        if str(layer.get("/Name")) == "Back links (screen only)":
            layers.append(ref)
    if len(layers) != 1:
        fail("expected exactly one Back-link layer")
    layer_ref = layers[0]
    layer = obj(layer_ref)
    usage = obj(layer.get("/Usage", {}))
    if str(obj(usage.get("/Print", {})).get("/PrintState")) != "/OFF":
        fail("Back-link layer is not disabled for printing")
    if str(obj(usage.get("/View", {})).get("/ViewState")) != "/ON":
        fail("Back-link layer is not enabled on screen")
    if layer_ref not in list(obj(default.get("/ON", []))) or layer_ref in list(obj(default.get("/OFF", []))):
        fail("Back-link layer has incorrect default visibility")
    auto = [obj(a) for a in obj(default.get("/AS", []))]
    if not any(str(a.get("/Event")) == "/Print" and layer_ref in list(obj(a.get("/OCGs", [])))
               and "/Print" in [str(x) for x in obj(a.get("/Category", []))] for a in auto):
        fail("Back-link layer has no automatic print setting")

    counts = []
    for i, page in enumerate(r.pages[1:], 2):
        back = 0
        pills = 0
        for ref in obj(page.get("/Annots", [])):
            a = obj(ref)
            if a.get("/Subtype") != "/Link":
                continue
            if stamp.dest_page_index(r, a) == 0:
                flags = int(a.get("/F", 0))
                if not flags & (1 | 2 | 32):
                    back += 1
                if str(a.get("/Name")) == "/Vet2VetBackPill":
                    pills += 1
                    if flags & (2 | 4 | 32) or stamp.dest_page_index(r, a) != 0:
                        fail("invalid Back button on page " + str(i))
        if not back:
            fail("page " + str(i) + " has no working Back link to page 1")
        content = page.get_contents()
        data = content.get_data() if content is not None else b""
        baked = len(re.findall(rb"/BackPill\d+\s+Do", data))
        if baked != pills:
            fail("page " + str(i) + " has mismatched visible and clickable Back buttons")
        if baked:
            resources = obj(page.get("/Resources", {}))
            props = obj(resources.get("/Properties", {}))
            if props.get("/OCBack") != layer_ref:
                fail("page " + str(i) + " Back buttons are not on the screen-only layer")
            # Every baked button must occur inside the corresponding marked-content block.
            blocks = re.findall(rb"/OC\s+/OCBack\s+BDC(.*?)EMC", data, flags=re.S)
            if sum(len(re.findall(rb"/BackPill\d+\s+Do", b)) for b in blocks) != baked:
                fail("page " + str(i) + " contains a printable Back button")
        counts.append((i, back, pills))
    return counts


def prepare_pdf(source, code, tmp):
    if not source.is_file():
        fail("PDF not found: " + str(source))
    original = tmp / "original.pdf"
    shutil.copyfile(source, original)
    r = read_pdf(original)
    decoded = decode_qr(original, tmp)
    if not all(matches(v, code) for v in decoded):
        fail("QR code on page 1 does not match " + code + ": found " + ", ".join(decoded))
    check_external(r, code)

    root = obj(r.trailer["/Root"])
    oc = obj(root.get("/OCProperties"))
    if oc:
        for ref in obj(oc.get("/OCGs", [])):
            if str(obj(ref).get("/Name")) == "Back links (screen only)":
                fail("PDF already contains prepared Back links; use the original builder export")

    stamped, final = tmp / "stamped.pdf", tmp / "prepared.pdf"
    run([sys.executable, ROOT / "publisher" / "stamp_backlinks.py", original, stamped])
    run([sys.executable, ROOT / "publisher" / "web_backlinks.py", stamped, final])
    counts = verify_backlinks(final)
    check_external(read_pdf(final), code)
    if len(read_pdf(final).pages) != len(r.pages):
        fail("page count changed during preparation")
    after = decode_qr(final, tmp / "after") if ensure_dir(tmp / "after") else []
    if after != decoded:
        fail("QR code changed during preparation")
    if final.stat().st_size >= 100 * 1024 * 1024:
        fail("PDF exceeds GitHub's 100 MB file limit")
    print("QR verified on rendered page 1: " + decoded[0])
    print("Pages: " + str(len(r.pages)))
    for i, back, pills in counts:
        print(f"  Page {i}: {back} link(s) to page 1; {pills} screen-only Back button(s)")
    return final


def ensure_dir(path):
    path.mkdir(parents=True, exist_ok=True)
    return path


def safe_file(repo, relative):
    path = repo / relative
    current = repo
    for part in Path(relative).parts:
        current = current / part
        if current.is_symlink():
            fail("refusing symbolic link: " + str(current))
    if path.exists() and not path.is_file():
        fail("destination is not a regular file: " + str(path))
    return path


def commit(repo, paths, message, force=()):
    changed = status(repo)
    if not changed.strip():
        return
    normal = [p for p in paths if p not in force]
    if force:
        g(repo, "add", "-f", "--", *force)
    if normal:
        g(repo, "add", "--", *normal)
    g(repo, "commit", "--only", "-m", message, "--", *paths)
    print(f"Committed {repo}: {g(repo, 'rev-parse', '--short', 'HEAD')} {message}")


def remote_refs(c, key):
    repo = c.repos[key]
    expected = REMOTES[key]
    urls = []
    for options in (
        ["remote", "get-url", "--all", "origin"],
        ["remote", "get-url", "--push", "--all", "origin"],
    ):
        urls.extend(g(repo, *options).splitlines())
    normalized = {u[:-4] if u.endswith(".git") else u for u in urls}
    if normalized != {expected[:-4]}:
        fail("unexpected origin for " + str(repo) + "; expected " + expected)
    output = g(repo, "ls-remote", "origin")
    refs = {}
    for line in output.splitlines():
        value, name = line.split("\t", 1)
        if name != "HEAD":
            refs[name] = value
    return refs


def preflight(c, keys):
    """Fetch only on explicit --push; never overwrite divergent remote work."""
    result = {}
    for key in keys:
        repo = c.repos[key]
        refs = remote_refs(c, key)
        result[key] = refs
        if "refs/heads/main" in refs:
            g(repo, "fetch", "--no-tags", "origin", "refs/heads/main")
            remote = refs["refs/heads/main"]
            p = run(["git", "-C", repo, "merge-base", "--is-ancestor", remote, "HEAD"], check=False)
            if p.returncode:
                fail(str(repo) + " has diverged from origin/main; update it or use a fresh clone. Nothing was pushed.")
        elif refs:
            fail("origin has no main branch for " + str(repo))
    # A stale QR clone must not restore or reuse a retired code.
    if "refs/heads/main" in result.get("qr", {}):
        remote_links = run(["git", "-C", c.qr, "show", result["qr"]["refs/heads/main"] + ":links.json"], check=False)
        remote = json.loads(remote_links.stdout) if remote_links.returncode == 0 else {}
        local = c.links.load()
        for code, entry in remote.items():
            if code not in local:
                fail("local QR repository is missing remote code " + code)
            if entry.get("removed") and not local[code].get("removed"):
                fail("remote code " + code + " is retired")
            if not entry.get("removed") and not local[code].get("removed") and entry["url"] != local[code]["url"]:
                fail("remote code " + code + " has a different destination")
    return result


def outgoing(c, key):
    repo = c.repos[key]
    tracking = g(repo, "rev-parse", "--verify", "--quiet", "refs/remotes/origin/main", check=False)
    args = ["log", "--oneline", "HEAD"]
    if tracking:
        args.append("^" + tracking)
    return g(repo, *args)


def show_outgoing(c, keys):
    for key in keys:
        commits = outgoing(c, key)
        print(f"{c.repos[key]} -> {REMOTES[key]} (main)")
        if commits:
            for line in commits.splitlines():
                print("  existing local commit: " + line)


def push(c, key, remote):
    # Normal pushes are fast-forward only.
    args = ["push", "origin", "HEAD:refs/heads/main"]
    g(c.repos[key], *args)
    head = g(c.repos[key], "rev-parse", "HEAD")
    g(c.repos[key], "update-ref", "refs/remotes/origin/main", head)
    print("Pushed " + str(c.repos[key]))


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url):
    sep = "&" if "?" in url else "?"
    req = urllib.request.Request(url + sep + "verify=" + str(time.time_ns()),
                                 headers={"Cache-Control": "no-cache", "User-Agent": "keepsake-publisher"})
    try:
        with urllib.request.urlopen(req, timeout=30) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def wait_live(code, state, target=None, expected=None):
    deadline = time.monotonic() + 600
    last = ""
    print("Waiting for the live link (up to 10 minutes)...")
    while True:
        try:
            upper_status, upper = fetch(SETTINGS["short_url"] + "/" + code)
            lower_status, lower = fetch(SETTINGS["short_url"] + "/" + code.lower())
            mapping = json.dumps({code: target if state == "published" else "/" + code + "/"})[1:-1].encode()
            if state == "published":
                good = (upper_status == 200 and target.encode() in upper
                        and lower_status in (200, 404) and mapping in lower)
                pdf_status, pdf = fetch(target)
                good = good and pdf_status == 200 and sha(pdf) == expected
            else:
                text = b"This keepsake was removed" if state == "removed" else b"Not published yet"
                good = (upper_status == 200 and text in upper and b"location.replace" not in upper
                        and lower_status in (200, 404) and mapping in lower)
                if state == "removed" and target:
                    pdf_status, _ = fetch(target)
                    good = good and pdf_status in (404, 410)
            if good:
                print("Live link verified: " + SETTINGS["short_url"] + "/" + code + " (uppercase and lowercase)")
                return
            last = f"uppercase HTTP {upper_status}, lowercase HTTP {lower_status}; content not yet as expected"
        except (OSError, urllib.error.URLError) as e:
            last = str(e)
        if time.monotonic() >= deadline:
            fail("changes were pushed, but live verification timed out: " + last)
        time.sleep(15)


def generated_paths(c, code):
    paths = ["links.json", "404.html", code + "/index.html"]
    if not c.combined and not SETTINGS["preserve_root_page"]:
        paths.append("index.html")
    return paths


def reserve(c):
    a = c.args
    c.check_repo("qr")
    c.check_repo("files")
    links = c.links.load()
    label = a.label.strip()
    if not label or any(ord(ch) < 32 for ch in label):
        fail("a short public label without control characters is required")
    name = slugify(label)
    directory = slugify(a.slug) if a.slug is not None else name
    if not name or not directory:
        fail("label and slug must contain letters or digits")
    path = f"{SETTINGS['pdf_folder']}/{directory}/{name}-keepsake.pdf"
    for code, entry in links.items():
        if entry.get("removed"):
            continue
        _, existing, _ = destination_or_none(c, entry)
        if existing and existing.split("/")[-2] == directory:
            fail(f"this destination is already reserved by {code}; publish to that code to replace its PDF")
    for key in ("files", "memorial"):
        repo = c.repos[key]
        folder = LEGACY_FOLDER if key == "memorial" else SETTINGS["pdf_folder"]
        if (repo / folder / directory).exists():
            fail("destination directory already exists: " + str(repo / folder / directory))
        if (repo / ".git").exists():
            if g(repo, "log", "--all", "-1", "--format=%H", "--", folder + "/" + directory):
                fail("destination directory exists in Git history: " + str(repo / folder / directory))
    remote = preflight(c, ["qr"]) if a.push else None

    url = BASES["files"] + path
    code = c.links.add_link(links, url, label, pending=True)
    paths = generated_paths(c, code)
    for p in paths:
        safe_file(c.qr, p)
    c.links.build(links)
    commit(c.qr, paths, "Reserve keepsake " + code)
    print("Paste this link into the builder:\n" + short(code))
    print("Destination: " + url)
    print("Reservation saved locally. The link is not online until pushed.")
    if a.push:
        push(c, "qr", remote["qr"])
        wait_live(code, "pending")


def destination_or_none(c, entry):
    try:
        return c.destination(entry)
    except Error:
        return None, None, None


def lookup(c, text):
    code = normalize(text)
    links = c.links.load()
    if code not in links:
        fail("unknown code " + code)
    return code, links, links[code]


def publish(c):
    a = c.args
    c.check_repo("qr")
    code, links, entry = lookup(c, a.code)
    key, relative, _ = c.destination(entry)
    repo = c.check_repo(key)
    dest = safe_file(repo, relative)
    tracked = bool(g(repo, "ls-files", "--", relative))
    if dest.exists() and not tracked:
        fail("destination contains an untracked file; move it before publishing: " + str(dest))
    keys = [key] if c.repos[key] == c.qr else [key, "qr"]
    remote = preflight(c, keys) if a.push else None

    with tempfile.TemporaryDirectory(prefix="keepsake-") as td:
        final = prepare_pdf(Path(a.pdf).resolve(), code, Path(td))
        data = final.read_bytes()
        print("DRY RUN: no repository changes." if not (a.commit or a.push) else "Preparing local commits.")
        print(("Replace" if dest.exists() else "Add") + f" {dest} ({len(data):,} bytes)")
        print("Keep code " + code + " and URL " + entry["url"])
        print(f"Commit in {repo}: " + ("Replace" if dest.exists() else "Publish") + " keepsake " + code)
        print("Short link: " + ("activate pending code" if entry.get("pending") else "unchanged"))
        show_outgoing(c, keys)
        if a.output:
            output = Path(a.output).resolve()
            for r in c.repos.values():
                if output == r or r in output.parents:
                    fail("--output must be outside the repositories")
            if output.exists():
                fail("--output already exists: " + str(output))
            shutil.copyfile(final, output)
            print("Prepared preview: " + str(output))
        if not (a.commit or a.push):
            print("Nothing committed or pushed. Use --commit to save locally, or --push to publish live.")
            return

        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        paths = [relative]
        commit(repo, paths, ("Replace" if tracked else "Publish") + " keepsake " + code, force=[relative])
        if entry.get("pending"):
            del entry["pending"]
            paths = generated_paths(c, code)
            for p in paths:
                safe_file(c.qr, p)
            c.links.save(links)
            c.links.build(links)
            commit(c.qr, paths, "Activate keepsake " + code)
        if a.push:
            push(c, key, remote[key])
            if c.repos[key] != c.qr:
                push(c, "qr", remote["qr"])
            wait_live(code, "published", entry["url"], sha(data))
        else:
            print("Saved local commits only. Nothing pushed.")


def all_refs(repo):
    result = {}
    for line in g(repo, "for-each-ref", "--format=%(refname)%00%(objectname)%00%(symref)").splitlines():
        name, value, symbolic = line.split("\0")
        result[name] = (value, symbolic)
    return result


def tree(repo, commit):
    result = {}
    for record in g(repo, "ls-tree", "-r", "-z", "--full-tree", commit, binary=True).split(b"\0"):
        if record:
            meta, path = record.split(b"\t", 1)
            mode, kind, oid = meta.decode().split()
            result[path.decode("utf-8", "surrogateescape")] = (mode, oid)
    return result


def blob(repo, data):
    return g(repo, "hash-object", "-w", "--stdin", data=data, binary=True).decode().strip()


def read_object(repo, oid):
    return g(repo, "cat-file", "blob", oid, binary=True)


def identifiers(entry, relative):
    parts = relative.split("/")
    values = {entry["label"], slugify(entry["label"]), parts[-2]}
    for value in list(values):
        values.update({html.escape(value), html.escape(value, quote=True),
                       json.dumps(value)[1:-1], quote(value)})
    patterns = [
        re.compile(r"(?<![A-Za-z0-9])" + re.escape(v) + r"(?![A-Za-z0-9])", re.I)
        for v in sorted(values, key=len, reverse=True) if v
    ]
    return patterns


def contains(data, patterns):
    if isinstance(data, bytes):
        data = data.decode("utf-8", "ignore")
    return any(p.search(data) for p in patterns)


def removal_refs(repo):
    if not (repo / ".git").is_dir():
        fail("removal requires a standalone clone, not a linked worktree: " + str(repo))
    if g(repo, "rev-parse", "--is-shallow-repository") == "true":
        fail("removal requires a complete clone: " + str(repo))
    worktrees = g(repo, "worktree", "list", "--porcelain").splitlines()
    if sum(line.startswith("worktree ") for line in worktrees) != 1:
        fail("removal refused because this repository has other worktrees: " + str(repo))
    if (repo / ".git" / "objects" / "info" / "alternates").exists():
        fail("removal requires a clone with independent Git objects: " + str(repo))
    refs = all_refs(repo)
    for name, (value, symbolic) in refs.items():
        if not (name.startswith("refs/heads/") or name.startswith("refs/remotes/origin/")):
            fail(f"removal found an unsupported ref in {repo}: {name}. Review and remove tags, stashes, or other refs first.")
        if g(repo, "cat-file", "-t", value) != "commit":
            fail(f"unsupported ref target in {repo}: {name}")
    return refs


def rewrite_history(c, key, code, entry, relative, pdf_ids, patterns, tmp):
    repo = c.repos[key]
    refs = removal_refs(repo)
    commits = g(repo, "rev-list", "--reverse", "--topo-order", "--all", "HEAD").splitlines()
    mapping = {}
    cache = {}
    index = tmp / (key + "-index")
    env = {"GIT_INDEX_FILE": str(index)}
    removed_page = c.links.status_page({"removed": True}).encode()

    for commit_id in commits:
        raw = g(repo, "cat-file", "commit", commit_id, binary=True)
        header, _, message = raw.partition(b"\n\n")
        lines = header.split(b"\n")
        old_tree = lines[0].split()[1].decode()
        parents = [line.split()[1].decode() for line in lines if line.startswith(b"parent ")]

        if old_tree not in cache:
            entries = tree(repo, commit_id)
            changes = {}
            deletes = set()
            for path, (mode, oid) in entries.items():
                if key == "files" or c.combined:
                    if path == relative:
                        deletes.add(path)
                        continue
                    elif oid in pdf_ids:
                        fail("an identical PDF exists at another path in history: " + path)
                if key == "files":
                    continue
                if path == "links.json":
                    content = read_object(repo, oid)
                    data = json.loads(content)
                    if code in data and data[code] != {"removed": True}:
                        data[code] = {"removed": True}
                        changes[path] = (json.dumps(data, indent=2, ensure_ascii=False) + "\n").encode()
                elif path.startswith(code + "/"):
                    if path != code + "/index.html":
                        deletes.add(path)
                    else:
                        changes[path] = removed_page
                elif path == "404.html":
                    content = read_object(repo, oid).decode("utf-8")
                    pattern = r'("' + re.escape(code) + r'"\s*:\s*)"(?:\\.|[^"\\])*"'
                    updated = re.sub(pattern, lambda m: m.group(1) + json.dumps("/" + code + "/"), content)
                    if updated != content:
                        changes[path] = updated.encode()

            new_tree = old_tree
            if changes or deletes:
                if index.exists():
                    index.unlink()
                g(repo, "read-tree", old_tree, env=env)
                records = []
                zero = "0" * len(old_tree)
                for path in sorted(deletes):
                    records.append(("0 " + zero + "\t" + path + "\0").encode())
                for path, content in sorted(changes.items()):
                    oid = blob(repo, content)
                    records.append((entries[path][0] + " " + oid + "\t" + path + "\0").encode())
                g(repo, "update-index", "-z", "--index-info", data=b"".join(records), binary=True, env=env)
                new_tree = g(repo, "write-tree", env=env)
            cache[old_tree] = new_tree
        new_tree = cache[old_tree]
        new_parents = [mapping[p] for p in parents]
        new_message = message
        if contains(message, patterns):
            new_message = ("Update keepsake " + code + "\n").encode()

        if new_tree == old_tree and new_parents == parents and new_message == message:
            mapping[commit_id] = commit_id
            continue

        output = [b"tree " + new_tree.encode()]
        output.extend(b"parent " + p.encode() for p in new_parents)
        skipping = False
        for line in lines[1:]:
            if line.startswith(b" "):
                if not skipping:
                    output.append(line)
                continue
            skipping = line.startswith(b"gpgsig ") or line.startswith(b"gpgsig-sha256 ")
            if skipping or line.startswith(b"parent "):
                continue
            output.append(line)
        rewritten = b"\n".join(output) + b"\n\n" + new_message
        mapping[commit_id] = g(repo, "hash-object", "-w", "-t", "commit", "--stdin",
                               data=rewritten, binary=True).decode().strip()

    new_refs = {name: (mapping[value], symbolic) for name, (value, symbolic) in refs.items()}
    return {"refs": refs, "new_refs": new_refs, "mapping": mapping,
            "head": g(repo, "rev-parse", "HEAD")}


def scan_remaining(repo, tips, key, relative, pdf_ids, patterns):
    problems = set()
    seen = set()
    trees_seen = set()
    if not tips:
        return []
    commits = g(repo, "rev-list", *sorted(set(tips))).splitlines()
    for commit_id in commits:
        raw = g(repo, "cat-file", "commit", commit_id, binary=True)
        if contains(raw, patterns):
            problems.add("name remains in commit metadata or message")
        tid = raw.split(b"\n", 1)[0].split()[1].decode()
        if tid in trees_seen:
            continue
        trees_seen.add(tid)
        for path, (mode, oid) in tree(repo, commit_id).items():
            if contains(path, patterns):
                problems.add("name remains in path: " + path)
            if (key == "files" or relative == path) and path == relative:
                problems.add("PDF path remains: " + path)
            if oid in pdf_ids:
                problems.add("PDF content remains at: " + path)
            if oid in seen:
                continue
            seen.add(oid)
            data = read_object(repo, oid)
            if contains(data, patterns):
                problems.add("name remains in file: " + path)
            if data.startswith(b"%PDF-"):
                # PDF text and metadata may be stored in compressed streams.
                for match in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", data, re.S):
                    try:
                        decoded = zlib.decompress(match.group(1))
                    except zlib.error:
                        continue
                    if contains(decoded, patterns):
                        problems.add("name remains inside PDF: " + path)
    return sorted(problems)


@contextlib.contextmanager
def temporary_objects(repo, directory):
    objects = Path(g(repo, "rev-parse", "--path-format=absolute", "--git-path", "objects"))
    directory.mkdir(parents=True, exist_ok=True)
    previous = {k: os.environ.get(k) for k in ("GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES")}
    os.environ["GIT_OBJECT_DIRECTORY"] = str(directory)
    os.environ["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = str(objects)
    try:
        yield
    finally:
        for k, value in previous.items():
            if value is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = value


def removal_remote_plan(c, key, retry=False):
    repo = c.repos[key]
    remote = remote_refs(c, key)
    local = all_refs(repo)
    branch = g(repo, "symbolic-ref", "--short", "HEAD")
    plan = {}
    for name, value in remote.items():
        if name.startswith("refs/pull/"):
            print(f"Warning: {REMOTES[key]} has {name}; GitHub Support may be needed to clear it.")
            continue
        if not name.startswith("refs/heads/"):
            fail(f"remote {REMOTES[key]} has unsupported ref {name}; review it before removal")
        local_name = name
        if local_name not in local and name == "refs/heads/main":
            local_name = "refs/heads/" + branch
        if local_name not in local:
            fail(f"remote {REMOTES[key]} has an additional branch {name}; reconcile it before removal")
        local_value = local[local_name][0]
        if value != local_value:
            # Do not download old objects that a previous local removal already purged.
            exists = run(["git", "-C", repo, "cat-file", "-e", value + "^{commit}"], check=False).returncode == 0
            if not exists:
                record = c.repos[key] / ".git" / "keepsake-removal.json"
                previous = json.loads(record.read_text()) if record.exists() else {}
                if retry and value in previous.get(name, []):
                    plan[name] = (value, local_name)
                    continue
                fail(f"remote {REMOTES[key]} {name} has unknown changes; refresh the clone before removal")
            p = run(["git", "-C", repo, "merge-base", "--is-ancestor", value, local_value], check=False)
            if p.returncode:
                fail(f"remote {REMOTES[key]} {name} diverged; refresh the clone before removal")
        plan[name] = (value, local_name)
    return plan


def apply_rewrite(c, key, plan):
    repo = c.repos[key]
    old = plan["head"]
    new = plan["mapping"][old]
    before, after = tree(repo, old), tree(repo, new)
    commands = []
    for name, (value, symbolic) in plan["refs"].items():
        if symbolic:
            continue
        updated = plan["new_refs"][name][0]
        if updated != value:
            commands.append(f"update {name} {updated} {value}")
    if commands:
        g(repo, "update-ref", "--stdin", data="\n".join(commands) + "\n")
    for path in sorted(set(before) | set(after)):
        if before.get(path) == after.get(path):
            continue
        target = repo / path
        if path not in after:
            if target.exists() or target.is_symlink():
                target.unlink()
            parent = target.parent
            while parent != repo and parent.exists() and not any(parent.iterdir()):
                parent.rmdir()
                parent = parent.parent
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(read_object(repo, after[path][1]))
    g(repo, "read-tree", new)


def prune_removed(repo):
    gd = repo / ".git"
    for name in ("ORIG_HEAD", "FETCH_HEAD", "COMMIT_EDITMSG", "AUTO_MERGE", "MERGE_MSG"):
        p = gd / name
        if p.is_file():
            p.unlink()
    g(repo, "reflog", "expire", "--expire=now", "--expire-unreachable=now", "--all")
    g(repo, "gc", "--prune=now", "--quiet")


def remove(c):
    a = c.args
    c.check_repo("qr")
    code, links, entry = lookup(c, a.code)
    if entry.get("removed"):
        if a.push:
            return retry_removal(c, code)
        print(f"{code} is already retired. Its code will never be reused.")
        return

    key, relative, dest = c.destination(entry)
    if key == "memorial":
        fail(f"{code} is a legacy keepsake in the main memorial app repository. "
             "This tool will not rewrite that repository's history. Nothing changed.")
    repo = c.check_repo("files")
    safe_file(repo, relative)
    for other, item in links.items():
        if other != code and item.get("url") == entry["url"]:
            fail("another code points to the same PDF: " + other)

    patterns = identifiers(entry, relative)
    pdf_ids = set()
    files = c.repos["files"]
    for r in (c.qr, files):
        removal_refs(r)
    for commit_id in g(files, "rev-list", "--all", "HEAD").splitlines():
        item = tree(files, commit_id).get(relative)
        if item:
            pdf_ids.add(item[1])

    remote = {}
    if a.push:
        for k in c.keys:
            remote[k] = removal_remote_plan(c, k)

    print("DRY RUN: no repository changes." if not (a.commit or a.push) else "PERMANENT REMOVAL")
    print(f"Remove {entry['label']} and permanently retire {code}.")
    for k in tuple(reversed(c.keys)):
        r = c.repos[k]
        print(f"Rewrite history in {r}:")
        for name, (value, symbolic) in all_refs(r).items():
            if not symbolic:
                print(f"  {name}: {value}")
        if k == "files" or c.combined:
            print(f"  Remove {relative} and every earlier version ({len(pdf_ids)} PDF blob(s)).")
        if k == "qr":
            print(f"  Replace {code} throughout links.json history with a retired-code marker.")
            print(f"  Replace {code}/index.html with: This keepsake was removed.")
            print("  Update 404.html so lowercase and mixed-case codes show the same notice.")
    print("Delete local reflogs and prune unreachable Git objects from the listed repositories.")
    if a.push:
        for k in c.keys:
            print(f"Force-push {REMOTES[k]} (with lease):")
            if not remote[k]:
                print("  " + "refs/heads/main: (does not exist)")
            for name, (value, local_name) in remote[k].items():
                print(f"  {name}: {value}")
    else:
        print("No remote changes. With --push, the following remote main branches would be force-pushed:")
        for k in c.keys:
            print("  " + REMOTES[k] + " refs/heads/main")
    print(RETENTION)

    # Extra ignored copies could otherwise leave the PDF on disk.
    extra_copies = []
    for r in (c.qr, files):
        ignored = g(r, "ls-files", "--others", "--ignored", "--exclude-standard", "-z", binary=True).split(b"\0")
        untracked = g(r, "ls-files", "--others", "--exclude-standard", "-z", binary=True).split(b"\0")
        for raw in ignored + untracked:
            if not raw:
                continue
            path = r / raw.decode()
            if path.is_file() and not path.is_symlink():
                oid = g(r, "hash-object", "--", str(path))
                if oid in pdf_ids:
                    extra_copies.append(path)
    for path in extra_copies:
        print("Also delete untracked copy: " + str(path))

    with tempfile.TemporaryDirectory(prefix="keepsake-remove-") as td:
        tmp = Path(td)

        def build_and_verify(dry):
            plans = {}
            for k in tuple(reversed(c.keys)):
                context = temporary_objects(c.repos[k], tmp / ("objects-" + k)) if dry else contextlib.nullcontext()
                with context:
                    p = rewrite_history(c, k, code, entry, relative, pdf_ids, patterns, tmp)
                    tips = [p["mapping"][p["head"]]] + [v for v, _ in p["new_refs"].values()]
                    problems = scan_remaining(c.repos[k], tips, k, relative, pdf_ids, patterns)
                    if problems:
                        fail("cannot completely remove this keepsake from " + str(c.repos[k]) +
                             "; no refs changed:\n  " + "\n  ".join(problems))
                    plans[k] = p
            return plans

        dry_plans = build_and_verify(True)
        print("Verification before changes: rewritten histories contain neither the PDF nor its name.")
        for k, p in dry_plans.items():
            print(f"  {c.repos[k]}: {p['head'][:12]} -> {p['mapping'][p['head']][:12]}")
        if not (a.commit or a.push):
            print("Nothing changed. Use --commit for local removal, or --push for local and live removal.")
            return

        expected = "REMOVE " + code
        print(f"Type {expected} to confirm permanent removal: ", end="", flush=True)
        answer = sys.stdin.readline().strip()
        if answer != expected:
            fail("confirmation did not match; nothing changed")
        for k in c.keys:
            c.check_repo(k)
            if all_refs(c.repos[k]) != dry_plans[k]["refs"]:
                fail("repository changed during confirmation; nothing changed")
        plans = build_and_verify(False)
        for k in c.keys:
            record = c.repos[k] / ".git" / "keepsake-removal.json"
            previous = json.loads(record.read_text()) if record.exists() else {}
            for name, (value, symbolic) in plans[k]["refs"].items():
                if name.startswith("refs/remotes/origin/") and not symbolic:
                    remote_name = "refs/heads/" + name[len("refs/remotes/origin/"):]
                    previous.setdefault(remote_name, []).append(value)
            for name, (value, _) in remote.get(k, {}).items():
                previous.setdefault(name, []).append(value)
            record.write_text(json.dumps(previous) + "\n")
        for k in c.keys:
            apply_rewrite(c, k, plans[k])
        for path in extra_copies:
            path.unlink(missing_ok=True)

        for k in c.keys:
            r = c.repos[k]
            prune_removed(r)
            tips = [g(r, "rev-parse", "HEAD")] + [v for v, _ in all_refs(r).values()]
            problems = scan_remaining(r, tips, k, relative, pdf_ids, patterns)
            if problems:
                fail("removal verification failed in " + str(r) + ":\n" + "\n".join(problems))
            if status(r).strip():
                fail("working tree is not clean after removal: " + str(r))
        c.links.load()
        print(f"Removed locally. {code} is permanently retired.")

    if a.push:
        force_removal(c, remote)
        wait_live(code, "removed", entry["url"])
    else:
        print(f"Nothing pushed. To publish this local removal later, run: remove {code} --push")


def force_removal(c, remote):
    for k in c.keys:
        repo = c.repos[k]
        plan = remote[k] or {"refs/heads/main": ("", "HEAD")}
        args = ["push", "--atomic"]
        specs = []
        for name, (old, local_name) in plan.items():
            args.append(f"--force-with-lease={name}:{old}")
            value = g(repo, "rev-parse", local_name)
            specs.append(f"{value}:{name}")
        g(repo, *args, *specs)
        print("Force-pushed cleaned history to " + REMOTES[k])
        for name, (_, local_name) in plan.items():
            tracking = "refs/remotes/origin/" + name[len("refs/heads/"):]
            g(repo, "update-ref", tracking, g(repo, "rev-parse", local_name))
    for k in c.keys:
        (c.repos[k] / ".git" / "keepsake-removal.json").unlink(missing_ok=True)


def retry_removal(c, code):
    """Publish a previously confirmed local removal, including recovery after a partial push."""
    c.check_repo("files")
    remote = {k: removal_remote_plan(c, k, retry=True) for k in c.keys}
    print(f"{code} is already retired locally.")
    print("Push the cleaned histories, overwriting these remote refs with a lease:")
    for k in c.keys:
        print("  " + REMOTES[k])
        if not remote[k]:
            print(f"    refs/heads/main: (does not exist) -> {g(c.repos[k], 'rev-parse', 'HEAD')}")
        for name, (old, local_name) in remote[k].items():
            print(f"    {name}: {old} -> {g(c.repos[k], 'rev-parse', local_name)}")
    print(RETENTION)
    expected = "REMOVE " + code
    print(f"Type {expected} to confirm permanent removal: ", end="", flush=True)
    if sys.stdin.readline().strip() != expected:
        fail("confirmation did not match; nothing changed")
    force_removal(c, remote)
    wait_live(code, "removed")


def show_lookup(c):
    code, links, entry = lookup(c, c.args.code)
    print(short(code))
    if entry.get("removed"):
        print("This keepsake was removed")
    elif entry.get("pending"):
        print("Not published yet")
    else:
        key, relative, dest = c.destination(entry)
        print("Published: " + entry["url"])
        print("Local file: " + str(dest))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--settings", help="JSON settings for addresses and hosting (default: publisher-settings.json)")
    common.add_argument("--qr-repo", help="dedicated QR repository clone (default: directory containing this script)")
    common.add_argument("--pdf-repo", help="dedicated PDF repository clone")
    common.add_argument("--memorial-repo", help="dedicated memorial clone, only for replacing Kyle's legacy PDF")

    p = sub.add_parser("reserve", parents=[common], help="reserve a code and save a local commit")
    p.add_argument("label", help="public name of the person or keepsake")
    p.add_argument("--slug", help="short directory name; defaults to the label")
    p.add_argument("--push", action="store_true", help="push the reserved code's not-published-yet page")

    p = sub.add_parser("publish", parents=[common], help="check and publish or replace an exported PDF")
    p.add_argument("code")
    p.add_argument("pdf")
    p.add_argument("--output", help="save a separate preview of the prepared PDF")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--commit", action="store_true", help="save local commits without pushing")
    mode.add_argument("--push", action="store_true", help="commit, push, and verify the live link")

    p = sub.add_parser("remove", parents=[common], help="purge a keepsake from files and history and retire its code")
    p.add_argument("code")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--commit", action="store_true", help="rewrite local histories after typed confirmation")
    mode.add_argument("--push", action="store_true", help="rewrite and force-push after typed confirmation")

    p = sub.add_parser("lookup", parents=[common], help="show the address and status of a code")
    p.add_argument("code")

    args = parser.parse_args()
    try:
        c = Context(args)
        fd = os.open(c.qr, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            {"reserve": reserve, "publish": publish, "remove": remove, "lookup": show_lookup}[args.command](c)
        finally:
            os.close(fd)
    except Error as e:
        sys.exit("Error: " + str(e))
    except (OSError, ValueError) as e:
        sys.exit("Error: " + str(e))


if __name__ == "__main__":
    main()
