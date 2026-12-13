"""Code swallowed into a comment (verify-all Phase 3.1). On 12 Dec 2026 the statement that removed the Cockpit's old level
lines ended up inside a // comment, so every redraw stacked another set and the price axis filled with copies. This scans
every comment in the site's scripts and every trailing comment in the Python packages for text that reads as a
statement, and checks the scan on the 12 Dec line and on prose that only looks like code."""
import io
import re
import tokenize
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGES = ("gexsys", "gexpro", "trackrecord", "feeds", "briefings", "tools")
# the 12 Dec 2026 line (app.js, renderCockpit): the two statements after the comment never ran
BUG_12_DEC = ("    se.applyOptions({priceLineVisible: ckReplay == null, lastValueVisible: ckReplay == null});   // the live "
              "price is not shown on a past time ckLines.forEach(l => se.removePriceLine(l)); ckLines = [];\n")

ARGS = r"\([^()]*(?:\([^()]*\)[^()]*)*\)"
CALL = r"[\w$\]\)]" + ARGS
JS_STMT = re.compile(CALL + r"\s*;|\b[\w$.]+\s*=\s*(?:\[\]|\{\}|null|true|false|-?\d[\d.]*|[\"'`][^\"'`]*[\"'`]|[\w$.]+" + ARGS + r")\s*;|=>\s*[\w$.]+\(")

def js_comments(src):
    """(line, text) of each // comment outside strings, template literals (with nested ${...}) and regex literals."""
    out, i, n, line = [], 0, len(src), 1
    stack = ["code"]          # code | ' | " | ` ; with brace depths for ${ } inside templates
    depth = [0]
    prev = ""
    while i < n:
        c = src[i]
        top = stack[-1]
        if c == "\n":
            line += 1
        if top == "code":
            if c in "'\"":
                stack.append(c)
            elif c == "`":
                stack.append("`")
            elif c == "{":
                depth[-1] += 1
            elif c == "}":
                if depth[-1] == 0 and len(stack) > 1:
                    stack.pop(); depth.pop(); i += 1; continue     # back into the template literal
                depth[-1] -= 1
            elif src.startswith("//", i):
                j = src.find("\n", i); j = n if j < 0 else j
                out.append((line, src[i + 2:j])); i = j; continue
            elif src.startswith("/*", i):
                j = src.find("*/", i + 2); j = n if j < 0 else j + 2
                line += src.count("\n", i, j); i = j; continue
            elif c == "/":
                p = prev.rstrip()
                if not p or p[-1] in "=(,:!&|?{};[+-*%<>~^" or re.search(r"\b(return|typeof|case|in|of)$", p):
                    j, cls = i + 1, False
                    while j < n and src[j] != "\n":
                        if src[j] == "\\": j += 2; continue
                        if src[j] == "[": cls = True
                        elif src[j] == "]": cls = False
                        elif src[j] == "/" and not cls: break
                        j += 1
                    prev = "x"; i = j + 1; continue
            if not c.isspace() or c == "\n":
                prev = (prev + c)[-12:]
        elif top in "'\"":
            if c == "\\": i += 2; continue
            if c == top or c == "\n": stack.pop(); prev = "x"
        elif top == "`":
            if c == "\\": i += 2; continue
            if c == "`": stack.pop(); prev = "x"
            elif src.startswith("${", i):
                stack.append("code"); depth.append(0); i += 2; prev = "("; continue
        i += 1
    return out

def py_comments(src):
    return [(t.start[0], t.string[1:]) for t in tokenize.generate_tokens(io.StringIO(src).readline) if t.type == tokenize.COMMENT]


PY_STMT = re.compile(r"(?:^|[;:]\s+|\s{2,})(?:[a-z_][\w.]*(?:\[[^\]]*\])?\s*(?:=|\+=|-=)\s*[\w\[\{\(\"'-][^#]*|(?:self\.)?[a-z_][\w.]*\([^()]*\)|return\s+\S+|raise\s+\w+\(.*\))\s*$")

def py_trailing(src):
    """(line, text) of comments that follow code on the same line."""
    out, lines = [], src.splitlines()
    for ln, text in py_comments(src):
        before = lines[ln - 1].split("#")[0] if ln - 1 < len(lines) else ""
        if before.strip():
            out.append((ln, text))
    return out


def scripts():
    return [f for f in sorted((ROOT / "dashboard" / "assets").glob("*.js")) if "lightweight" not in f.name]


def python_files():
    return [f for p in PACKAGES for f in sorted((ROOT / p).rglob("*.py"))]


class CodeInComments(unittest.TestCase):
    def test_no_statement_hides_in_a_script_comment(self):
        found = [f"{f.name}:{ln}: //{t.strip()[:120]}" for f in scripts()
                 for ln, t in js_comments(f.read_text(encoding="utf-8")) if JS_STMT.search(t)]
        self.assertEqual(found, [], "a comment holds what reads as code: move it out of the comment, or reword it")

    def test_no_statement_hides_in_a_python_comment(self):
        found = [f"{f.relative_to(ROOT)}:{ln}: #{t.strip()[:120]}" for f in python_files()
                 for ln, t in py_trailing(f.read_text(encoding="utf-8")) if PY_STMT.search(t)]
        self.assertEqual(found, [], "a comment holds what reads as code: move it out of the comment, or reword it")

    def test_the_scan_reads_every_comment(self):
        # the scanner walks strings, template literals with ${...} and regex literals; if it lost its place it would
        # see far fewer comments (460 in app.js on 13 Dec 2026)
        self.assertGreater(len(js_comments((ROOT / "dashboard/assets/app.js").read_text(encoding="utf-8"))), 300)
        self.assertGreater(sum(len(py_trailing(f.read_text(encoding="utf-8"))) for f in python_files()), 500)

    def test_it_catches_the_12_dec_line(self):
        self.assertTrue(any(JS_STMT.search(t) for _, t in js_comments(BUG_12_DEC)))

    def test_it_catches_python_statements_and_leaves_prose(self):
        caught = ["x = foo(1)  # keep the old one  y = bar(2)\n", "a = 1  # reset: self.cache = {}\n",
                  "f()  # then  log.info(\"x\")\n", "z = 2  # see below; return out\n"]
        prose = ["x = 1  # 1 = one lot\n", "y = 2  # (owner, 2 Dec 2026: keep it)\n",
                 "q = 3  # a ratio of 41 (QQQ ~ NDX/41)\n", "k = 4  # the 9:30 plan's factor\n", "m = 5  # e.g. fetch(url)\n"]
        for s in caught:
            self.assertTrue([t for _, t in py_trailing(s) if PY_STMT.search(t)], s)
        for s in prose:
            self.assertFalse([t for _, t in py_trailing(s) if PY_STMT.search(t)], s)

    def test_strings_and_regexes_are_not_comments(self):
        js = 'const u = "http://x//y"; const r = /\\/\\//; const t = `a ${b.map(n => /^(C)/.test(n)).join("//")} c`; // real\n'
        self.assertEqual([t.strip() for _, t in js_comments(js)], ["real"])


if __name__ == "__main__":
    unittest.main()
