#!/usr/bin/env python3
"""No orphan docs, ever. Checks every Markdown doc in the repo (tracked or staged).

Copied from the datacenter repo's scripts/check-doc-links.py (rules 1-4).

1. Every relative link points at a file that exists inside the repo, and every
   #anchor at a heading (or id) that exists in the target doc.
2. Every doc except the root README links UP (to a README in its folder or
   above, or to any doc in a parent folder).
3. Every doc except the root README is linked DOWN from a parent: its folder's
   README, a README above it, or a doc in a parent folder.
4. Every doc is REACHABLE by following links from the root README
   (so a cluster of docs that only link to each other is still an orphan).

Not checked (vendored, generated or tool config, not our docs): any path with a
folder named in EXCLUDE_DIRS, or starting with one of EXCLUDE_PREFIXES.
Links to gitignored local-only files (for example private/) are not checked:
they never exist in a fresh clone.

Usage: python3 scripts/check-doc-links.py
Runs in the pre-commit hook (.githooks/pre-commit) and in GitHub on every push
(.github/workflows/doc-links.yml). Stdlib only.
"""
import os
import re
import subprocess
import sys
from collections import deque
from urllib.parse import unquote

EXCLUDE_DIRS = {
    "node_modules", ".venv", "venv", "env", "vendor", "site-packages", "__pycache__",
    "dist", "build", "out", "target", "coverage", ".next", ".nuxt", ".git",
}
EXCLUDE_PREFIXES = (
    ".github/",  # issue / PR templates and workflow prompts: GitHub config, not docs
)

root = subprocess.check_output(["git", "rev-parse", "--show-toplevel"], text=True).strip()
os.chdir(root)
listed = subprocess.check_output(
    ["git", "ls-files", "--cached", "--others", "--exclude-standard", "*.md"], text=True
).splitlines()


def is_doc(path):
    if not os.path.isfile(path) or path.startswith(EXCLUDE_PREFIXES):
        return False
    return not any(part in EXCLUDE_DIRS for part in path.split("/")[:-1])


def is_readme(path):
    return os.path.basename(path).lower() == "readme.md"


files = sorted({f for f in listed if is_doc(f)})
docs = set(files)
ROOT_README = next((f for f in files if "/" not in f and is_readme(f)), "README.md")

md_link_re = re.compile(r"\[[^\]]*\]\(<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\)")
href_re = re.compile(r"""\b(?:href|src)\s*=\s*["']([^"']+)["']""", re.I)
id_re = re.compile(r"""\b(?:id|name)\s*=\s*["']([^"']+)["']""", re.I)
fence_re = re.compile(r"^\s*(```|~~~)")
code_span_re = re.compile(r"(`+)(?:(?!\1).)+?\1")


def read(path):
    return open(path, encoding="utf-8", errors="replace").read()


def strip_fences(text):
    """Drop fenced code blocks and inline code so example links are not checked."""
    out, inside = [], False
    for line in text.splitlines():
        if fence_re.match(line):
            inside = not inside
            continue
        if not inside:
            out.append(code_span_re.sub("", line))
    return out


def slug(heading):
    """GitHub-style heading anchor."""
    h = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading)  # [text](link) -> text
    h = re.sub(r"<[^>]+>", "", h)                          # html tags
    h = h.replace("`", "").replace("*", "").strip().lower()
    h = re.sub(r"[^\w\- ]", "", h)
    return h.replace(" ", "-")


_anchor_cache = {}


def anchors(path):
    if path not in _anchor_cache:
        text = read(path)
        found = set(id_re.findall(text))
        seen = {}
        inside = False
        for line in text.splitlines():
            if fence_re.match(line):
                inside = not inside
                continue
            m = None if inside else re.match(r"^#{1,6}\s+(.*?)\s*#*\s*$", line)
            if m:
                s = slug(m.group(1))
                n = seen.get(s, 0)
                found.add(s if n == 0 else f"{s}-{n}")
                seen[s] = n + 1
        _anchor_cache[path] = found
    return _anchor_cache[path]


def is_parent(target, f):
    """target is 'above' f: a README in f's folder or an ancestor, or any doc in an ancestor folder."""
    if target == f:
        return False
    tdir, fdir = os.path.dirname(target), os.path.dirname(f)
    above = tdir == "" or fdir == tdir or fdir.startswith(tdir + "/")
    if not above:
        return False
    return is_readme(target) or tdir != fdir


edges = {f: set() for f in files}
inbound = {f: set() for f in files}
problems = []

for f in files:
    body = "\n".join(strip_fences(read(f)))
    targets = md_link_re.findall(body) + href_re.findall(body)
    links_up = False
    for target in targets:
        if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I) or target.startswith("//"):
            continue  # external (https:, mailto:, data:, ...)
        path, _, frag = target.partition("#")
        path = unquote(path.split("?")[0])
        if not path:
            if frag and frag not in anchors(f):
                problems.append(f"{f}: broken anchor -> {target}")
            continue
        if path.startswith("/"):
            resolved = os.path.normpath(path.lstrip("/"))
        else:
            resolved = os.path.normpath(os.path.join(os.path.dirname(f), path))
        if resolved == ".." or resolved.startswith("../"):
            problems.append(f"{f}: link leaves the repo -> {target}")
            continue
        if os.path.isdir(resolved):
            readme = next((os.path.join(resolved, n) for n in ("README.md", "readme.md", "Readme.md")
                           if os.path.isfile(os.path.join(resolved, n))), None)
            if not readme:
                continue  # a plain folder link: valid, but not a doc
            resolved = os.path.normpath(readme)
        if not os.path.exists(resolved):
            if subprocess.run(["git", "check-ignore", "-q", resolved]).returncode == 0:
                continue  # gitignored local-only file (e.g. private/): never present in CI
            problems.append(f"{f}: broken link -> {target}")
            continue
        if frag and resolved in docs and frag not in anchors(resolved):
            problems.append(f"{f}: broken anchor -> {target}")
        if resolved in docs and resolved != f:
            edges[f].add(resolved)
            inbound[resolved].add(f)
        if is_parent(resolved, f):
            links_up = True
    if f != ROOT_README and not links_up:
        problems.append(f"{f}: no link up (add 'Up: [README](...)')")

for f in files:
    if f == ROOT_README:
        continue
    if not inbound[f]:
        problems.append(f"{f}: orphan - nothing links to it (add it to its folder's README)")
    elif not any(is_parent(src, f) for src in inbound[f]):
        problems.append(f"{f}: not linked down from a parent (add it to its folder's README)")

if ROOT_README in docs:
    seen, queue = {ROOT_README}, deque([ROOT_README])
    while queue:
        for nxt in edges[queue.popleft()]:
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
    for f in files:
        if f not in seen:
            problems.append(f"{f}: unreachable from the root README (link it from its parent's README)")
elif files:
    problems.append("README.md: missing root README")

if problems:
    print(f"Doc links check failed ({len(problems)} problems):", file=sys.stderr)
    for p in problems:
        print("  " + p, file=sys.stderr)
    sys.exit(1)
print(f"Doc links OK: {len(files)} docs, all linked up, down, reachable from the root README, anchors valid.")
