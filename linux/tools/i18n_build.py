"""Regenerate core/i18n_data.py: Russian UI strings -> English.

Scans ui/, core/ and app.py, translates unique Russian strings via Google
Translate (unofficial endpoint, small volumes), and writes:

    EN       exact string dictionary
    PREFIXES / SUFFIXES  for "label: " + value concatenations
    RULES    f-string templates as regex + literal/group parts

Run from the repository root:

    python3 tools/i18n_build.py

The cache lives in tools/.i18n_cache.json (git-ignored), so reruns only
translate new strings. Review the result before shipping.
"""
from __future__ import annotations

import ast
import json
import pathlib
import re
import time
import urllib.parse
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
CACHE = pathlib.Path(__file__).resolve().parent / ".i18n_cache.json"
OUT = ROOT / "core" / "i18n_data.py"
CYR = re.compile(r"[А-Яа-яЁё]")
CODE = re.compile(r"\(\?P<|\\\\|\[А-Я|0123456789 abcdefghijklmnopqrstuvwxyz|%[sd]|\{[^}]*\}|https?://")


def collect():
    static, frags = set(), set()
    files = list((ROOT / "ui").glob("*.py")) + [ROOT / "app.py"] + list((ROOT / "core").glob("*.py"))
    for path in files:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and CYR.search(node.value):
                if len(node.value) <= 400 and node.value.strip():
                    static.add(node.value)
            if isinstance(node, ast.JoinedStr):
                for v in node.values:
                    if isinstance(v, ast.Constant) and isinstance(v.value, str) and CYR.search(v.value):
                        if v.value.strip():
                            frags.add(v.value.strip())
    return static, frags


def batches(items, max_chars=1600, max_n=40):
    cur, size = [], 0
    for s in items:
        if "\n" in s:
            if cur:
                yield cur
                cur, size = [], 0
            yield [s]
            continue
        if cur and (size + len(s) > max_chars or len(cur) >= max_n):
            yield cur
            cur, size = [], 0
        cur.append(s)
        size += len(s) + 1
    if cur:
        yield cur


def gtranslate(lines):
    query = "\n".join(lines)
    url = ("https://translate.googleapis.com/translate_a/single?client=gtx&sl=ru&tl=en&dt=t&q="
           + urllib.parse.quote(query))
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.loads(r.read().decode("utf-8"))
    return "".join(part[0] for part in data[0])


def translate_all(static, frags):
    cache = json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.exists() else {}
    todo = sorted((static | frags) - set(cache), key=len)
    print(f"static={len(static)} frags={len(frags)} todo={len(todo)}")
    for batch in batches(todo):
        try:
            text = gtranslate(batch)
            if len(batch) == 1:
                cache[batch[0]] = text
            else:
                parts = text.split("\n")
                if len(parts) == len(batch):
                    cache.update(dict(zip(batch, parts)))
                else:
                    for item in batch:
                        try:
                            cache[item] = gtranslate([item])
                        except Exception as e:  # noqa: BLE001
                            print("FAIL", e)
                        time.sleep(0.1)
        except Exception as e:  # noqa: BLE001
            print("ERR", e)
            time.sleep(2)
        CACHE.write_text(json.dumps(cache, ensure_ascii=False, indent=0), encoding="utf-8")
        time.sleep(0.12)
    return cache


def build(cache):
    def clean(key, value):
        if not isinstance(key, str) or not isinstance(value, str):
            return None
        if len(key.strip()) < 2 or not value.strip():
            return None
        if CODE.search(key) or value.strip() == key.strip():
            return None
        return value

    en = {}
    for key, value in cache.items():
        good = clean(key, value)
        if good is not None:
            en[key] = good
        stripped = key.strip()
        if stripped and stripped != key:
            good = clean(stripped, value)
            if good is not None:
                en.setdefault(stripped, good)

    def frag(text):
        lead = text[:len(text) - len(text.lstrip())]
        trail = text[len(text.rstrip()):]
        return lead + en.get(text.strip(), text.strip()) + trail

    prefixes, suffixes, rules = {}, {}, {}
    for path in list((ROOT / "ui").glob("*.py")) + [ROOT / "app.py"] + list((ROOT / "core").glob("*.py")):
        try:
            tree = ast.parse(path.read_text(encoding="utf-8"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
                left, right = node.left, node.right
                if isinstance(left, ast.Constant) and isinstance(left.value, str) and CYR.search(left.value) and len(left.value.strip()) >= 2:
                    prefixes[left.value] = frag(left.value)
                if isinstance(right, ast.Constant) and isinstance(right.value, str) and CYR.search(right.value) and len(right.value.strip()) >= 2:
                    suffixes[right.value] = frag(right.value)
            if not isinstance(node, ast.JoinedStr):
                continue
            parts, gi, litlen, has_cyr, ok = [], 0, 0, False, True
            for v in node.values:
                if isinstance(v, ast.Constant) and isinstance(v.value, str):
                    if CYR.search(v.value):
                        has_cyr = True
                    parts.append(("lit", frag(v.value)))
                    litlen += len(v.value)
                elif isinstance(v, ast.FormattedValue):
                    gi += 1
                    parts.append(("grp", gi))
                else:
                    ok = False
                    break
            if not ok or not has_cyr or gi == 0 or litlen < 2:
                continue
            rx = "^" + "".join(
                re.escape(v.value) if isinstance(v, ast.Constant) else "(.*?)"
                for v in node.values if isinstance(v, (ast.Constant, ast.FormattedValue))) + "$"
            rules.setdefault(rx, parts)

    lines = [
        "# Generated automatically: Russian UI strings and dynamic templates -> English.",
        "# Regenerate with tools/i18n_build.py after changing UI text.",
        "",
        "EN = {",
    ]
    for key in sorted(en):
        lines.append("    " + repr(key) + ": " + repr(en[key]) + ",")
    lines += ["}", "", "# Prefixes/suffixes for string concatenation like \"Label: \" + value.", "PREFIXES = ["]
    for key, value in sorted(prefixes.items(), key=lambda kv: -len(kv[0])):
        lines.append("    (" + repr(key) + ", " + repr(value) + "),")
    lines += ["]", "SUFFIXES = ["]
    for key, value in sorted(suffixes.items(), key=lambda kv: -len(kv[0])):
        lines.append("    (" + repr(key) + ", " + repr(value) + "),")
    lines += ["]", "", "# (regex, [('lit', text) | ('grp', n)]) - dynamic f-string templates.", "RULES = ["]
    for rx, parts in sorted(rules.items(), key=lambda kv: -sum(len(p[1]) for p in kv[1] if p[0] == "lit")):
        lines.append("    (" + repr(rx) + ", " + repr(parts) + "),")
    lines += ["]", ""]
    OUT.write_text("\n".join(lines), encoding="utf-8")
    print(f"written {OUT}: {len(en)} strings, {len(prefixes)} prefixes, {len(rules)} rules")


if __name__ == "__main__":
    static, frags = collect()
    build(translate_all(static, frags))
