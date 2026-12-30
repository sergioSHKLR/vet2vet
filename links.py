#!/usr/bin/env python3
"""Generate keepsake short-link pages. Standard library only."""

import argparse
import fcntl
import html
import json
import os
import secrets
import string
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
LINKS = ROOT / "links.json"
ALPHABET = "".join(c for c in string.ascii_uppercase + "23456789" if c not in "0O1IL")
LENGTH = 4
_settings_file = ROOT / "publisher-settings.json"
SETTINGS = json.loads(_settings_file.read_text()) if _settings_file.exists() else {
    "short_url": "https://vet2vet.shklr.org",
    "preserve_root_page": False,
    "lookup_url": "https://vet2vet.shklr.org/#find-keepsake",
}


def fail(message):
    sys.exit("Error: " + message)


def js(value):
    text = json.dumps(value, ensure_ascii=True)
    return text.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            fail("duplicate key in links.json: " + key)
        result[key] = value
    return result


def parse(text):
    return json.loads(text, object_pairs_hook=unique_object)


def valid_code(code):
    return len(code) == LENGTH and all(c in ALPHABET for c in code)


def check_entry(url, label):
    if not isinstance(url, str) or not url or any(c.isspace() or ord(c) < 32 or ord(c) == 127 or c == "\\" for c in url):
        fail("target must be a public http(s) URL without whitespace")
    try:
        parts = urlsplit(url)
        host = parts.hostname
        parts.port
    except ValueError:
        fail("invalid target URL")
    if parts.scheme not in ("https", "http") or not host or parts.username is not None or parts.password is not None:
        fail("target must be a public http(s) URL without credentials")
    short_host = urlsplit(SETTINGS["short_url"]).hostname
    normalized_host = host.lower().rstrip(".")
    if normalized_host == short_host and not parts.path.lower().endswith(".pdf"):
        fail("target must not point back to a short-link page")
    if not isinstance(label, str) or not label.strip():
        fail("a short public label is required")


def git(*args):
    if not (ROOT / ".git").exists():
        return None
    return subprocess.run(["git", "-C", str(ROOT), *args], check=True, capture_output=True, text=True).stdout


def history():
    """Every code ever committed, so none can be deleted, reassigned, or reused."""
    seen = {}
    retired = set()
    log = git("log", "--all", "--format=%H", "--", "links.json")
    for commit in (log or "").split():
        exists = git("ls-tree", "--name-only", commit, "--", "links.json")
        if exists and exists.strip():
            for code, entry in parse(git("show", commit + ":links.json")).items():
                if entry == {"removed": True}:
                    retired.add(code)
                    continue
                previous = seen.setdefault(code, entry["url"])
                if previous != entry["url"]:
                    fail("git history reassigned code " + code)
    for code in retired:
        seen[code] = None
    return seen


def load():
    links = parse(LINKS.read_text(encoding="utf-8"))
    if not isinstance(links, dict):
        fail("links.json must be an object mapping codes to links")
    past = history()
    for code, entry in links.items():
        if not valid_code(code):
            fail("invalid code in links.json: " + code)
        if entry == {"removed": True}:
            continue
        if not isinstance(entry, dict) or not (
            set(entry) == {"url", "label"}
            or (set(entry) == {"url", "label", "pending"} and entry["pending"] is True)
        ):
            fail("entry " + code + " must contain url and label, with optional pending status")
        check_entry(entry["url"], entry["label"])

    for code, url in past.items():
        if code not in links:
            fail("code " + code + " was deleted or reassigned; restore it from git history")
        entry = links[code]
        if entry == {"removed": True}:
            continue
        if url is None or entry["url"] != url:
            fail("code " + code + " was deleted, retired, or reassigned; restore it from git history")

    # Protect generated codes that have not been committed yet, too.
    for path in ROOT.iterdir():
        code = path.name.upper()
        if path.is_dir() and valid_code(code) and code not in links:
            fail("existing code directory " + path.name + " is missing from links.json")
    return links


def page(title, body, head=""):
    return (
        '<!DOCTYPE html>\n<html lang="en">\n<head>\n'
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="robots" content="noindex, nofollow">\n'
        '<meta name="referrer" content="no-referrer">\n'
        "<title>" + html.escape(title) + "</title>\n"
        + head
        + "<style>body{font-family:'EB Garamond',Georgia,serif;font-size:1.125rem;max-width:36rem;margin:12vh auto;padding:1.25rem;line-height:1.5;color:#1C2430;background:#F7F5F0;overflow-wrap:anywhere}main{background:#FFFDF9;border-top:4px solid #C9A55C;padding:1.5rem}h1{font-family:Cinzel,Georgia,serif;color:#0F1D32}a{color:#0F1D32}</style>" + chr(10) +
        "</head>\n<body>\n<main>\n" + body + "\n</main>\n</body>\n</html>\n"
    )


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def status_page(entry):
    if entry.get("removed"):
        return page("This keepsake was removed", "<h1>This keepsake was removed</h1>")
    if entry.get("pending"):
        return page(
            "Not published yet",
            "<h1>Not published yet</h1>\n"
            "<p>This keepsake has not been published yet. Please check again later.</p>",
        )
    return None


def save(links):
    write(LINKS, json.dumps(links, indent=2, ensure_ascii=False) + "\n")


def add_link(links, url, label, pending=False):
    check_entry(url, label)
    used = set(links) | set(history()) | {p.name.upper() for p in ROOT.iterdir()}
    if sum(valid_code(c) for c in used) >= len(ALPHABET) ** LENGTH:
        fail("no unused codes remain")
    while True:
        code = "".join(secrets.choice(ALPHABET) for _ in range(LENGTH))
        if code not in used:
            break
    links[code] = {"url": url, "label": label}
    if pending:
        links[code]["pending"] = True
    save(links)
    return code


def build(links):
    for code, entry in links.items():
        status = status_page(entry)
        if status is not None:
            write(ROOT / code / "index.html", status)
            continue
        url = html.escape(entry["url"], quote=True)
        label = html.escape(entry["label"])
        head = (
            '<meta http-equiv="refresh" content="0; url=' + url + '">\n'
            "<script>location.replace(" + js(entry["url"]) + ");</script>\n"
        )
        body = (
            "<h1>" + label + "</h1>\n<p>Redirecting…</p>\n"
            '<p><a href="' + url + '">Continue to ' + label + "</a></p>"
        )
        write(ROOT / code / "index.html", page(entry["label"], body, head))

    targets = {
        code: ("/" + code + "/")
        if entry.get("pending") or entry.get("removed") else entry["url"]
        for code, entry in links.items()
    }
    fallback = (
        "<script>\n(function () {\n"
        "  var targets = " + js(targets) + ";\n"
        '  var path = location.pathname.replace(/\\/+$/, "");\n'
        '  var parts = path.split("/");\n'
        '  var first = parts[1] || "";\n'
        "  var code = first.toUpperCase();\n"
        '  if (parts.length === 2 && parts[0] === "" && /^[A-Za-z0-9]+$/.test(first) &&\n'
        "      Object.prototype.hasOwnProperty.call(targets, code)) {\n"
        "    location.replace(targets[code]);\n"
        "  }\n"
        "})();\n</script>\n"
    )
    lookup = html.escape(SETTINGS["lookup_url"], quote=True)
    # All other addresses on Vet 2 Vet get the same gentle page.
    write(ROOT / "404.html", page(
        "We couldn't find that code — Vet 2 Vet",
        "<h1>We couldn't find that code</h1>\n"
        "<p>Please check the four characters printed on the keepsake and try again.</p>\n"
        '<p><a href="' + lookup + '">Return to Vet 2 Vet to find a keepsake</a></p>',
        fallback,
    ))
    if SETTINGS.get("preserve_root_page") or (
        SETTINGS.get("pdf_repo") and Path(ROOT / SETTINGS["pdf_repo"]).resolve() == ROOT.resolve()
    ):
        return
    write(ROOT / "index.html", page(
        "Vet 2 Vet Short Links",
        "<h1>Vet 2 Vet Short Links</h1>\n<p>This service opens the link associated with a qr.shklr.org code.</p>",
    ))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    add = sub.add_parser("add", help="create a new link with a random code")
    add.add_argument("url", help="public target URL")
    add.add_argument("label", help="short public label")
    sub.add_parser("build", help="regenerate static pages from links.json")
    args = parser.parse_args()

    # Lock the directory itself to serialize concurrent additions without a lock file.
    fd = os.open(ROOT, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        links = load()
        if args.command == "add":
            url, label = args.url, args.label.strip()
            code = add_link(links, url, label)
        build(links)
        if args.command == "add":
            print(SETTINGS["short_url"].upper() + "/" + code)
        else:
            print("Generated " + str(len(links)) + " link page(s).")
    finally:
        os.close(fd)


if __name__ == "__main__":
    main()
