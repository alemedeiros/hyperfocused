"""Recursive-descent LaTeX-subset parser, AST emitters, and currency guard."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from pathlib import Path

from hyperfocused.models import Finding, Severity
from hyperfocused.parse.ir import (
    Accent,
    BigOp,
    Cases,
    Delim,
    Frac,
    Group,
    Ident,
    MathNode,
    MathText,
    Matrix,
    Num,
    Op,
    Script,
    Sqrt,
    Style,
    Sym,
)

# --- Symbol and Operator Tables (~80+ entries) ---

GREEK_LOWER: dict[str, tuple[str, str, str]] = {
    # latex_name: (html_unicode, typst_name, spoken_name)
    "alpha": ("α", "alpha", "alpha"),
    "beta": ("β", "beta", "beta"),
    "gamma": ("γ", "gamma", "gamma"),
    "delta": ("δ", "delta", "delta"),
    "epsilon": ("ϵ", "epsilon", "epsilon"),
    "varepsilon": ("ε", "epsilon.alt", "epsilon"),
    "zeta": ("ζ", "zeta", "zeta"),
    "eta": ("η", "eta", "eta"),
    "theta": ("θ", "theta", "theta"),
    "vartheta": ("ϑ", "theta.alt", "theta"),
    "iota": ("ι", "iota", "iota"),
    "kappa": ("κ", "kappa", "kappa"),
    "lambda": ("λ", "lambda", "lambda"),
    "mu": ("μ", "mu", "mu"),
    "nu": ("ν", "nu", "nu"),
    "xi": ("ξ", "xi", "xi"),
    "pi": ("π", "pi", "pi"),
    "varpi": ("ϖ", "pi.alt", "pi"),
    "rho": ("ρ", "rho", "rho"),
    "varrho": ("ϱ", "rho.alt", "rho"),
    "sigma": ("σ", "sigma", "sigma"),
    "varsigma": ("ς", "sigma.alt", "sigma"),
    "tau": ("τ", "tau", "tau"),
    "upsilon": ("υ", "upsilon", "upsilon"),
    "phi": ("ϕ", "phi", "phi"),
    "varphi": ("φ", "phi.alt", "phi"),
    "chi": ("χ", "chi", "chi"),
    "psi": ("ψ", "psi", "psi"),
    "omega": ("ω", "omega", "omega"),
}

GREEK_UPPER: dict[str, tuple[str, str, str]] = {
    "Gamma": ("Γ", "Gamma", "capital gamma"),
    "Delta": ("Δ", "Delta", "capital delta"),
    "Theta": ("Θ", "Theta", "capital theta"),
    "Lambda": ("Λ", "Lambda", "capital lambda"),
    "Xi": ("Ξ", "Xi", "capital xi"),
    "Pi": ("Π", "Pi", "capital pi"),
    "Sigma": ("Σ", "Sigma", "capital sigma"),
    "Upsilon": ("Υ", "Upsilon", "capital upsilon"),
    "Phi": ("Φ", "Phi", "capital phi"),
    "Psi": ("Ψ", "Psi", "capital psi"),
    "Omega": ("Ω", "Omega", "capital omega"),
}

COMMON_SYMS: dict[str, tuple[str, str, str]] = {
    "infty": ("∞", "infinity", "infinity"),
    "partial": ("∂", "diff", "partial"),
    "nabla": ("∇", "nabla", "nabla"),
    "forall": ("∀", "forall", "for all"),
    "exists": ("∃", "exists", "there exists"),
    "emptyset": ("∅", "emptyset", "empty set"),
    "varnothing": ("∅", "nothing", "empty set"),
    "ell": ("ℓ", "ell", "ell"),
    "hbar": ("ℏ", "planck.reduce", "h bar"),
    "dots": ("…", "dots.h", "dot dot dot"),
    "ldots": ("…", "dots.h", "dot dot dot"),
    "cdots": ("⋯", "dots.c", "dot dot dot"),
    "vdots": ("⋮", "dots.v", "vertical dots"),
    "ddots": ("⋱", "dots.down", "diagonal dots"),
    "prime": ("′", "prime", "prime"),
    "angle": ("∠", "angle", "angle"),
    "degree": ("°", "degree", "degrees"),
    "deg": ("°", "degree", "degrees"),
    "Re": ("ℜ", "Re", "real part"),
    "Im": ("ℑ", "Im", "imaginary part"),
    "aleph": ("ℵ", "aleph", "aleph"),
    "checkmark": ("✓", "checkmark", "check mark"),
}

SYM_TABLE: dict[str, tuple[str, str, str]] = {
    **GREEK_LOWER,
    **GREEK_UPPER,
    **COMMON_SYMS,
}

OP_TABLE: dict[str, tuple[str, str, str]] = {
    "cdot": ("·", "dot.op", "times"),
    "times": ("×", "times", "times"),
    "div": ("÷", "div", "divided by"),
    "pm": ("±", "plus.minus", "plus or minus"),
    "mp": ("∓", "minus.plus", "minus or plus"),
    "leq": ("≤", "<=", "less than or equal to"),
    "le": ("≤", "<=", "less than or equal to"),
    "geq": ("≥", ">=", "greater than or equal to"),
    "ge": ("≥", ">=", "greater than or equal to"),
    "neq": ("≠", "!=", "not equal to"),
    "ne": ("≠", "!=", "not equal to"),
    "approx": ("≈", "approx", "approximately equal to"),
    "equiv": ("≡", "equiv", "equivalent to"),
    "cong": ("≅", "tilde.equiv", "congruent to"),
    "sim": ("∼", "tilde.op", "similar to"),
    "simeq": ("≃", "tilde.eq", "asymptotically equal to"),
    "propto": ("∝", "prop", "proportional to"),
    "ll": ("≪", "lt.double", "much less than"),
    "gg": ("≫", "gt.double", "much greater than"),
    "to": ("→", "->", "to"),
    "rightarrow": ("→", "->", "to"),
    "leftarrow": ("←", "<-", "left arrow"),
    "leftrightarrow": ("↔", "<->", "left right arrow"),
    "longrightarrow": ("⟶", "arrow.r.long", "long right arrow"),
    "longleftarrow": ("⟵", "arrow.l.long", "long left arrow"),
    "longleftrightarrow": ("⟷", "arrow.l.r.long", "left right arrow"),
    "Rightarrow": ("⇒", "arrow.r.double", "implies"),
    "Leftarrow": ("⇐", "arrow.l.double", "is implied by"),
    "Leftrightarrow": ("⇔", "arrow.l.r.double", "if and only if"),
    "Longrightarrow": ("⟹", "arrow.r.double.long", "implies"),
    "Longleftarrow": ("⟸", "arrow.l.double.long", "is implied by"),
    "Longleftrightarrow": ("⟺", "arrow.l.r.double.long", "if and only if"),
    "mapsto": ("↦", "arrow.r.bar", "maps to"),
    "implies": ("⟹", "arrow.r.double.long", "implies"),
    "iff": ("⟺", "arrow.l.r.double.long", "if and only if"),
    "in": ("∈", "in", "in"),
    "notin": ("∉", "in.not", "not in"),
    "subset": ("⊂", "subset", "subset of"),
    "subseteq": ("⊆", "subset.eq", "subset of or equal to"),
    "supset": ("⊃", "supset", "superset of"),
    "supseteq": ("⊇", "supset.eq", "superset of or equal to"),
    "cup": ("∪", "union", "union"),
    "cap": ("∩", "sect", "intersection"),
    "setminus": ("∖", "without", "set minus"),
    "land": ("∧", "and", "and"),
    "lor": ("∨", "or", "or"),
    "neg": ("¬", "not", "not"),
    "circ": ("∘", "circle.small", "composed with"),
    "perp": ("⊥", "perp", "perpendicular to"),
    "parallel": ("∥", "parallel", "parallel to"),
    "ast": ("∗", "ast.op", "star"),
    "star": ("⋆", "star.op", "star"),
    "oplus": ("⊕", "plus.circle", "direct sum"),
    "otimes": ("⊗", "times.circle", "tensor product"),
    "mid": ("∣", "divides", "such that"),
}

BIG_OPS: dict[str, tuple[str, str, str]] = {
    "sum": ("∑", "sum", "sum"),
    "int": ("∫", "integral", "integral"),
    "iint": ("∬", "integral.double", "double integral"),
    "iiint": ("∭", "integral.triple", "triple integral"),
    "oint": ("∮", "integral.cont", "contour integral"),
    "prod": ("∏", "product", "product"),
    "lim": ("lim", "lim", "limit"),
    "bigcup": ("⋃", "union.big", "union"),
    "bigcap": ("⋂", "sect.big", "intersection"),
}

KNOWN_FUNCTIONS: dict[str, str] = {
    "sin": "sine",
    "cos": "cosine",
    "tan": "tangent",
    "cot": "cotangent",
    "sec": "secant",
    "csc": "cosecant",
    "arcsin": "arcsine",
    "arccos": "arccosine",
    "arctan": "arctangent",
    "sinh": "hyperbolic sine",
    "cosh": "hyperbolic cosine",
    "tanh": "hyperbolic tangent",
    "log": "log",
    "ln": "natural log",
    "exp": "exp",
    "det": "determinant",
    "dim": "dimension",
    "ker": "kernel",
    "max": "max",
    "min": "min",
    "sup": "supremum",
    "inf": "infimum",
    "gcd": "gcd",
    "mod": "mod",
}

STYLE_COMMANDS = frozenset({"mathrm", "mathbf", "mathcal", "operatorname"})
ACCENT_COMMANDS = frozenset({"hat", "bar", "vec", "tilde"})
SPACING_COMMANDS = frozenset({",", ";", ":", "!", " ", "quad", "qquad"})
DISPLAY_HINTS = frozenset({"limits", "nolimits", "displaystyle", "textstyle"})

ESCAPED_LITERAL_CHARS: dict[str, str] = {
    "%": "%",
    "$": "$",
    "_": "_",
    "#": "#",
    "&": "&",
}

DELIM_HTML: dict[str, str] = {
    "(": "(",
    ")": ")",
    "[": "[",
    "]": "]",
    "{": "{",
    "}": "}",
    "|": "|",
    "‖": "‖",
    "⟨": "⟨",
    "⟩": "⟩",
    "⌊": "⌊",
    "⌋": "⌋",
    "⌈": "⌈",
    "⌉": "⌉",
    ".": "",
    "/": "/",
    "\\": "\\",
}

DELIM_TYPST: dict[str, str] = {
    "(": "(",
    ")": ")",
    "[": "[",
    "]": "]",
    "{": "\\{",
    "}": "\\}",
    "|": "|",
    "‖": "norm",
    "⟨": "angle.l",
    "⟩": "angle.r",
    "⌊": "floor.l",
    "⌋": "floor.r",
    "⌈": "ceil.l",
    "⌉": "ceil.r",
    ".": "",
    "/": "/",
    "\\": "\\",
}

DELIM_SPOKEN_LEFT: dict[str, str] = {
    "(": "open paren",
    "[": "open bracket",
    "{": "open brace",
    "|": "absolute value of",
    "‖": "norm of",
    "⟨": "open angle bracket",
    "⌊": "floor of",
    "⌈": "ceiling of",
    ".": "",
}

DELIM_SPOKEN_RIGHT: dict[str, str] = {
    ")": "close paren",
    "]": "close bracket",
    "}": "close brace",
    "|": "end absolute value",
    "‖": "end norm",
    "⟩": "close angle bracket",
    "⌋": "end floor",
    "⌉": "end ceiling",
    ".": "",
}

DELIM_CMD_MAP: dict[str, str] = {
    "{": "{",
    "}": "}",
    "|": "‖",
    "langle": "⟨",
    "rangle": "⟩",
    "lfloor": "⌊",
    "rfloor": "⌋",
    "lceil": "⌈",
    "rceil": "⌉",
    "backslash": "\\",
    "lbrace": "{",
    "rbrace": "}",
    "vert": "|",
    "Vert": "‖",
}

ASCII_OP_SPOKEN: dict[str, str] = {
    "+": "plus",
    "-": "minus",
    "=": "equals",
    "<": "less than",
    ">": "greater than",
    "/": "divided by",
    "*": "times",
    ",": ",",
    ";": ";",
    ":": ":",
    "!": "factorial",
    "|": "bar",
    "'": "prime",
}

MATRIX_ENVS = frozenset({"pmatrix", "bmatrix"})
SUPPORTED_ENVS = MATRIX_ENVS | frozenset({"cases"})


@dataclass(frozen=True)
class LatexParseResult:
    """Result of parsing a LaTeX math expression."""

    ast: MathNode | None
    diagnostics: tuple[Finding, ...] = ()


# --- Recursive-descent Parser ---


class _LatexParser:
    def __init__(self, source: str, *, source_path: str = "", base_line: int = 0) -> None:
        self.src = source
        self.n = len(source)
        self.pos = 0
        self.source_path = source_path
        self.base_line = base_line
        self.diagnostics: list[Finding] = []

    def _cur_line_col(self) -> tuple[int, int]:
        before = self.src[: self.pos]
        nl = before.count("\n")
        last_nl = before.rfind("\n")
        col = self.pos - last_nl if last_nl >= 0 else self.pos + 1
        return self.base_line + nl, col

    def _emit(self, rule_id: str, message: str) -> None:
        line, col = self._cur_line_col()
        self.diagnostics.append(
            Finding(
                rule_id=rule_id,
                severity=Severity.ERROR,
                message=message,
                path=self.source_path,
                line=line,
                col=col,
                context=self.src,
            )
        )

    def _skip_ws(self) -> None:
        while self.pos < self.n and self.src[self.pos].isspace():
            self.pos += 1

    def _peek_char(self) -> str:
        return self.src[self.pos] if self.pos < self.n else ""

    def _peek_command(self) -> str | None:
        if self.pos >= self.n or self.src[self.pos] != "\\":
            return None
        j = self.pos + 1
        if j >= self.n:
            return None
        if self.src[j].isalpha():
            while j < self.n and self.src[j].isalpha():
                j += 1
            return self.src[self.pos + 1 : j]
        return self.src[j]

    def _read_command(self) -> str:
        assert self.src[self.pos] == "\\"
        self.pos += 1
        if self.pos >= self.n:
            return ""
        if self.src[self.pos].isalpha():
            start = self.pos
            while self.pos < self.n and self.src[self.pos].isalpha():
                self.pos += 1
            return self.src[start : self.pos]
        ch = self.src[self.pos]
        self.pos += 1
        return ch

    def _read_raw_braced(self) -> str:
        self._skip_ws()
        if self._peek_char() != "{":
            if self.pos < self.n:
                ch = self.src[self.pos]
                self.pos += 1
                return ch
            self._emit("HF-MATH-SYNTAX", "Expected '{' argument")
            return ""
        self.pos += 1  # consume '{'
        depth = 1
        start = self.pos
        while self.pos < self.n and depth > 0:
            ch = self.src[self.pos]
            if ch == "\\" and self.pos + 1 < self.n:
                self.pos += 2
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    text = self.src[start : self.pos]
                    self.pos += 1
                    return text
            self.pos += 1
        self._emit("HF-MATH-SYNTAX", "Unclosed '{' in math expression")
        return self.src[start : self.pos]

    def _read_braced_or_single_node(self) -> MathNode:
        self._skip_ws()
        if self._peek_char() == "{":
            self.pos += 1
            node = self.parse_expr(stop_at=frozenset({"}"}))
            self._skip_ws()
            if self._peek_char() == "}":
                self.pos += 1
            else:
                self._emit("HF-MATH-SYNTAX", "Unclosed '{' in math expression")
            return node
        atom = self._parse_atom()
        if atom is None:
            return Group(())
        return atom

    def _read_optional_bracket_node(self) -> MathNode | None:
        self._skip_ws()
        if self._peek_char() != "[":
            return None
        self.pos += 1
        node = self.parse_expr(stop_at=frozenset({"]"}))
        self._skip_ws()
        if self._peek_char() == "]":
            self.pos += 1
        else:
            self._emit("HF-MATH-SYNTAX", "Unclosed '[' in optional argument")
        return node

    def _read_delim(self) -> str:
        self._skip_ws()
        if self.pos >= self.n:
            self._emit("HF-MATH-SYNTAX", "Expected delimiter")
            return "."
        if self.src[self.pos] == "\\":
            cmd = self._read_command()
            if cmd in DELIM_CMD_MAP:
                return DELIM_CMD_MAP[cmd]
            self._emit("HF-MATH-UNSUPPORTED", f"Unsupported delimiter macro: \\{cmd}")
            return "."
        ch = self.src[self.pos]
        if ch in {"(", ")", "[", "]", "|", ".", "/"}:
            self.pos += 1
            return ch
        self._emit("HF-MATH-UNSUPPORTED", f"Unsupported delimiter: {ch!r}")
        return "."

    def _make_group(self, items: list[MathNode]) -> MathNode:
        if not items:
            return Group(())
        if len(items) == 1:
            return items[0]
        return Group(tuple(items))

    def _skip_layout_commands(self) -> None:
        while self.pos < self.n:
            self._skip_ws()
            cmd = self._peek_command()
            if cmd is not None and (cmd in SPACING_COMMANDS or cmd in DISPLAY_HINTS):
                self._read_command()
                continue
            break

    def _consume_scripts(self, base: MathNode) -> MathNode:
        sub: MathNode | None = None
        sup: MathNode | None = None
        while self.pos < self.n:
            self._skip_ws()
            cmd = self._peek_command()
            if cmd in DISPLAY_HINTS:
                self._read_command()
                continue
            ch = self._peek_char()
            if ch == "_":
                self.pos += 1
                sub = self._read_braced_or_single_node()
            elif ch == "^":
                self.pos += 1
                sup = self._read_braced_or_single_node()
            else:
                break
        if sub is not None or sup is not None:
            return Script(base=base, sub=sub, sup=sup)
        return base

    def _at_body_terminator(
        self,
        stop_at: frozenset[str],
        stop_on_right: bool,
        stop_on_end: bool,
        stop_on_cell: bool,
    ) -> bool:
        self._skip_layout_commands()
        if self.pos >= self.n:
            return True
        ch = self._peek_char()
        if ch in stop_at:
            return True
        if stop_on_cell and ch == "&":
            return True
        cmd = self._peek_command()
        if stop_on_right and cmd == "right":
            return True
        if stop_on_end and cmd == "end":
            return True
        return bool(stop_on_cell and cmd == "\\")

    def parse_expr(
        self,
        *,
        stop_at: frozenset[str] = frozenset(),
        stop_on_right: bool = False,
        stop_on_end: bool = False,
        stop_on_cell: bool = False,
    ) -> MathNode:
        items: list[MathNode] = []
        while not self._at_body_terminator(stop_at, stop_on_right, stop_on_end, stop_on_cell):
            node = self._parse_scripted_atom(
                stop_at=stop_at,
                stop_on_right=stop_on_right,
                stop_on_end=stop_on_end,
                stop_on_cell=stop_on_cell,
            )
            if node is None:
                break
            items.append(node)
        return self._make_group(items)

    def _parse_scripted_atom(
        self,
        *,
        stop_at: frozenset[str] = frozenset(),
        stop_on_right: bool = False,
        stop_on_end: bool = False,
        stop_on_cell: bool = False,
    ) -> MathNode | None:
        atom = self._parse_atom()
        if atom is None:
            return None
        if isinstance(atom, BigOp):
            return self._finish_bigop(
                atom.op,
                stop_at=stop_at,
                stop_on_right=stop_on_right,
                stop_on_end=stop_on_end,
                stop_on_cell=stop_on_cell,
            )
        return self._consume_scripts(atom)

    def _finish_bigop(
        self,
        op_name: str,
        *,
        stop_at: frozenset[str],
        stop_on_right: bool,
        stop_on_end: bool,
        stop_on_cell: bool,
    ) -> BigOp:
        lower: MathNode | None = None
        upper: MathNode | None = None
        while self.pos < self.n:
            self._skip_ws()
            cmd = self._peek_command()
            if cmd in DISPLAY_HINTS:
                self._read_command()
                continue
            ch = self._peek_char()
            if ch == "_":
                self.pos += 1
                lower = self._read_braced_or_single_node()
            elif ch == "^":
                self.pos += 1
                upper = self._read_braced_or_single_node()
            else:
                break

        body: MathNode | None = None
        self._skip_layout_commands()
        if not self._at_body_terminator(stop_at, stop_on_right, stop_on_end, stop_on_cell):
            nxt = self._peek_char()
            nxt_cmd = self._peek_command()
            is_stop_op = nxt in {"+", "-", "=", "<", ">", ",", ";", ":"}
            is_stop_cmd = nxt_cmd in OP_TABLE and nxt_cmd not in {"neg"}
            if not is_stop_op and not is_stop_cmd:
                body = self._parse_scripted_atom(
                    stop_at=stop_at,
                    stop_on_right=stop_on_right,
                    stop_on_end=stop_on_end,
                    stop_on_cell=stop_on_cell,
                )
        return BigOp(op=op_name, lower=lower, upper=upper, body=body)

    def _parse_atom(self) -> MathNode | None:
        self._skip_layout_commands()
        if self.pos >= self.n:
            return None

        ch = self.src[self.pos]

        if ch == "{":
            self.pos += 1
            inner = self.parse_expr(stop_at=frozenset({"}"}))
            self._skip_ws()
            if self._peek_char() == "}":
                self.pos += 1
            else:
                self._emit("HF-MATH-SYNTAX", "Unclosed '{' in math expression")
            return inner

        if ch == "\\":
            return self._parse_command()

        if ch.isdigit():
            start = self.pos
            while self.pos < self.n and self.src[self.pos].isdigit():
                self.pos += 1
            if (
                self.pos + 1 < self.n
                and self.src[self.pos] == "."
                and self.src[self.pos + 1].isdigit()
            ):
                self.pos += 1
                while self.pos < self.n and self.src[self.pos].isdigit():
                    self.pos += 1
            return Num(self.src[start : self.pos])

        if ch.isascii() and ch.isalpha():
            self.pos += 1
            return Ident(ch)

        if ch in {"+", "-", "=", "<", ">", "/", "*", ",", ";", ":", "!", "|", "'", "(", ")", "[", "]"}:
            self.pos += 1
            return Op(ch)

        if ch in {"}", "&"}:
            return None

        if ch in {"_", "^"}:
            self._emit("HF-MATH-SYNTAX", f"Unexpected script token '{ch}' without base")
            self.pos += 1
            return self._read_braced_or_single_node()

        # Non-ASCII unicode letters/symbols pass through as MathText or Sym
        if not ch.isascii():
            self.pos += 1
            return MathText(ch)

        self._emit("HF-MATH-SYNTAX", f"Unexpected character in math: {ch!r}")
        self.pos += 1
        return MathText(ch)

    def _parse_command(self) -> MathNode | None:
        cmd = self._read_command()
        if not cmd:
            self._emit("HF-MATH-SYNTAX", "Dangling backslash in math expression")
            return None

        if cmd in SPACING_COMMANDS or cmd in DISPLAY_HINTS:
            return self._parse_atom()

        if cmd in {"frac", "dfrac"}:
            num = self._read_braced_or_single_node()
            den = self._read_braced_or_single_node()
            return Frac(num=num, den=den)

        if cmd == "sqrt":
            idx = self._read_optional_bracket_node()
            rad = self._read_braced_or_single_node()
            return Sqrt(radicand=rad, index=idx)

        if cmd in BIG_OPS:
            return BigOp(op=cmd)

        if cmd == "left":
            left_delim = self._read_delim()
            body = self.parse_expr(stop_on_right=True)
            self._skip_layout_commands()
            if self._peek_command() == "right":
                self._read_command()
                right_delim = self._read_delim()
            else:
                self._emit("HF-MATH-SYNTAX", "Missing matching \\right delimiter")
                right_delim = "."
            return Delim(left=left_delim, right=right_delim, body=body)

        if cmd == "right":
            self._emit("HF-MATH-SYNTAX", "Unmatched \\right delimiter")
            self._read_delim()
            return None

        if cmd == "text":
            raw = self._read_raw_braced()
            return MathText(raw)

        if cmd in STYLE_COMMANDS:
            if cmd == "operatorname":
                raw = self._read_raw_braced()
                return Style(style="operatorname", body=MathText(raw))
            body = self._read_braced_or_single_node()
            return Style(style=cmd, body=body)

        if cmd in ACCENT_COMMANDS:
            body = self._read_braced_or_single_node()
            return Accent(accent=cmd, body=body)

        if cmd == "begin":
            return self._parse_environment()

        if cmd == "end":
            env = self._read_raw_braced()
            self._emit("HF-MATH-SYNTAX", f"Unmatched \\end{{{env}}}")
            return None

        if cmd in SYM_TABLE:
            return Sym(cmd)

        if cmd in OP_TABLE:
            return Op(cmd)

        if cmd in KNOWN_FUNCTIONS:
            return Style(style="operatorname", body=MathText(cmd))

        if cmd in {"{", "}"}:
            return Op(cmd)

        if cmd == "|":
            return Op("‖")

        if cmd in ESCAPED_LITERAL_CHARS:
            return MathText(ESCAPED_LITERAL_CHARS[cmd])

        if cmd in DELIM_CMD_MAP:
            return Op(DELIM_CMD_MAP[cmd])

        self._emit("HF-MATH-UNSUPPORTED", f"Unsupported LaTeX macro: \\{cmd}")
        return None

    def _parse_environment(self) -> MathNode:
        env = self._read_raw_braced().strip()
        if env not in SUPPORTED_ENVS:
            self._emit("HF-MATH-UNSUPPORTED", f"Unsupported LaTeX environment: \\begin{{{env}}}")
            # Skip until matching \end{env} if present to avoid cascading noise
            end_marker = f"\\end{{{env}}}"
            idx = self.src.find(end_marker, self.pos)
            if idx >= 0:
                self.pos = idx + len(end_marker)
            return MathText(f"[{env}]")

        rows: list[list[MathNode]] = []
        while self.pos < self.n:
            self._skip_layout_commands()
            if self._peek_command() == "end":
                break
            row: list[MathNode] = []
            while self.pos < self.n:
                cell = self.parse_expr(stop_on_end=True, stop_on_cell=True)
                row.append(cell)
                self._skip_layout_commands()
                if self._peek_char() == "&":
                    self.pos += 1
                    continue
                break
            if row and not (len(row) == 1 and row[0] == Group(())):
                rows.append(row)
            self._skip_layout_commands()
            if self._peek_command() == "\\":
                self._read_command()
                continue
            if self._peek_command() == "end":
                break
            break

        if self._peek_command() == "end":
            self._read_command()
            end_env = self._read_raw_braced().strip()
            if end_env != env:
                self._emit(
                    "HF-MATH-SYNTAX",
                    f"Mismatched environment: \\begin{{{env}}} closed by \\end{{{end_env}}}",
                )
        else:
            self._emit("HF-MATH-SYNTAX", f"Unclosed environment: \\begin{{{env}}}")

        if env in MATRIX_ENVS:
            return Matrix(rows=tuple(tuple(r) for r in rows), delim=env)

        case_rows: list[tuple[MathNode, MathNode | None]] = []
        for r in rows:
            expr = r[0] if r else Group(())
            cond = r[1] if len(r) >= 2 else None
            case_rows.append((expr, cond))
        return Cases(rows=tuple(case_rows))


def parse_latex(
    source: str,
    *,
    source_path: Path | str | None = None,
    line: int = 0,
) -> LatexParseResult:
    """Parse a LaTeX math subset string into a MathNode AST and diagnostics."""
    src_path_str = str(source_path) if source_path is not None else ""
    parser = _LatexParser(source, source_path=src_path_str, base_line=line)
    ast = parser.parse_expr()
    if parser.diagnostics:
        return LatexParseResult(ast=None, diagnostics=tuple(parser.diagnostics))
    return LatexParseResult(ast=ast, diagnostics=())


def is_complex_math(node: MathNode | None) -> bool:
    """Return True if AST contains Frac, Sqrt, BigOp, Matrix, or Cases."""
    if node is None:
        return False
    if isinstance(node, (Frac, Sqrt, BigOp, Matrix, Cases)):
        return True
    if isinstance(node, Group):
        return any(is_complex_math(item) for item in node.items)
    if isinstance(node, Script):
        return (
            is_complex_math(node.base)
            or is_complex_math(node.sub)
            or is_complex_math(node.sup)
        )
    if isinstance(node, (Delim, Style, Accent)):
        return is_complex_math(node.body)
    return False


# --- Emitter 1: Semantic Zero-JS HTML ---

_ACCENT_COMBINING: dict[str, str] = {
    "hat": "\u0302",
    "bar": "\u0304",
    "vec": "\u20d7",
    "tilde": "\u0303",
}


def ast_to_html(node: MathNode | None) -> str:
    """Emit zero-JS semantic HTML for a MathNode AST (no raw backslashes)."""
    if node is None:
        return ""
    if isinstance(node, Num):
        return f'<span class="hf-num">{html.escape(node.value)}</span>'
    if isinstance(node, Ident):
        return f'<var class="hf-ident">{html.escape(node.name)}</var>'
    if isinstance(node, Sym):
        glyph = SYM_TABLE[node.name][0] if node.name in SYM_TABLE else node.name
        return f'<span class="hf-sym">{html.escape(glyph)}</span>'
    if isinstance(node, Op):
        if node.symbol in OP_TABLE:
            glyph = OP_TABLE[node.symbol][0]
            return f'<span class="hf-op">{html.escape(glyph)}</span>'
        glyph = "−" if node.symbol == "-" else node.symbol
        return f'<span class="hf-op">{html.escape(glyph)}</span>'
    if isinstance(node, Group):
        return "".join(ast_to_html(item) for item in node.items)
    if isinstance(node, Frac):
        return (
            '<span class="hf-frac">'
            f'<span class="hf-frac-num">{ast_to_html(node.num)}</span>'
            f'<span class="hf-frac-den">{ast_to_html(node.den)}</span>'
            "</span>"
        )
    if isinstance(node, Sqrt):
        idx_html = f'<sup class="hf-sqrt-idx">{ast_to_html(node.index)}</sup>' if node.index else ""
        return (
            f'<span class="hf-sqrt">{idx_html}'
            '<span class="hf-sqrt-rad">√</span>'
            f'<span class="hf-sqrt-body">{ast_to_html(node.radicand)}</span>'
            "</span>"
        )
    if isinstance(node, Script):
        base_html = ast_to_html(node.base)
        sub_html = f"<sub>{ast_to_html(node.sub)}</sub>" if node.sub is not None else ""
        sup_html = f"<sup>{ast_to_html(node.sup)}</sup>" if node.sup is not None else ""
        return f'<span class="hf-script">{base_html}{sub_html}{sup_html}</span>'
    if isinstance(node, BigOp):
        sym_glyph = BIG_OPS[node.op][0] if node.op in BIG_OPS else node.op
        lower_html = f'<span class="hf-bigop-sub">{ast_to_html(node.lower)}</span>' if node.lower else ""
        upper_html = f'<span class="hf-bigop-sup">{ast_to_html(node.upper)}</span>' if node.upper else ""
        body_html = f'<span class="hf-bigop-body">{ast_to_html(node.body)}</span>' if node.body else ""
        return (
            '<span class="hf-bigop">'
            f'<span class="hf-bigop-core">{upper_html}<span class="hf-bigop-sym">{html.escape(sym_glyph)}</span>{lower_html}</span>'
            f"{body_html}</span>"
        )
    if isinstance(node, Delim):
        left_g = DELIM_HTML.get(node.left, node.left)
        right_g = DELIM_HTML.get(node.right, node.right)
        l_span = f'<span class="hf-delim-l">{html.escape(left_g)}</span>' if left_g else ""
        r_span = f'<span class="hf-delim-r">{html.escape(right_g)}</span>' if right_g else ""
        return f'<span class="hf-delim">{l_span}{ast_to_html(node.body)}{r_span}</span>'
    if isinstance(node, MathText):
        return f'<span class="hf-math-text">{html.escape(node.text)}</span>'
    if isinstance(node, Style):
        inner = ast_to_html(node.body)
        if node.style == "mathbf":
            return f'<strong class="hf-math-bf">{inner}</strong>'
        if node.style == "mathcal":
            return f'<span class="hf-math-cal">{inner}</span>'
        if node.style == "operatorname":
            return f'<span class="hf-math-op">{inner}</span>'
        return f'<span class="hf-math-rm">{inner}</span>'
    if isinstance(node, Accent):
        comb = _ACCENT_COMBINING.get(node.accent, "")
        if isinstance(node.body, Ident):
            return f'<var class="hf-ident hf-accent hf-accent-{html.escape(node.accent)}">{html.escape(node.body.name + comb)}</var>'
        return f'<span class="hf-accent hf-accent-{html.escape(node.accent)}">{ast_to_html(node.body)}{html.escape(comb)}</span>'
    if isinstance(node, Matrix):
        row_htmls = []
        for row in node.rows:
            cells = "".join(f'<span class="hf-matrix-cell">{ast_to_html(c)}</span>' for c in row)
            row_htmls.append(f'<span class="hf-matrix-row">{cells}</span>')
        return f'<span class="hf-matrix hf-matrix-{html.escape(node.delim)}">{"".join(row_htmls)}</span>'
    if isinstance(node, Cases):
        row_htmls = []
        for expr, cond in node.rows:
            cond_html = f'<span class="hf-cases-cond">{ast_to_html(cond)}</span>' if cond is not None else ""
            row_htmls.append(
                f'<span class="hf-cases-row"><span class="hf-cases-expr">{ast_to_html(expr)}</span>{cond_html}</span>'
            )
        return (
            '<span class="hf-cases">'
            '<span class="hf-cases-brace">{</span>'
            f'<span class="hf-cases-rows">{"".join(row_htmls)}</span>'
            "</span>"
        )
    return ""


# --- Emitter 2: Typst Math Mode ---


def _typst_quote(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def _extract_plain_text(node: MathNode) -> str | None:
    if isinstance(node, MathText):
        return node.text
    if isinstance(node, Ident):
        return node.name
    if isinstance(node, Num):
        return node.value
    if isinstance(node, Group):
        parts: list[str] = []
        for item in node.items:
            p = _extract_plain_text(item)
            if p is None:
                return None
            parts.append(p)
        return "".join(parts)
    return None


def _typst_needs_parens(node: MathNode) -> bool:
    if isinstance(node, (Num, Ident, Sym, MathText)):
        return False
    if isinstance(node, Group) and len(node.items) == 1:
        return _typst_needs_parens(node.items[0])
    return True


def _typst_script_arg(node: MathNode) -> str:
    rendered = ast_to_typst(node)
    if _typst_needs_parens(node):
        return f"({rendered})"
    return rendered


def _typst_join_group(items: tuple[MathNode, ...]) -> str:
    if not items:
        return ""
    no_space_before = {",", ";", ":", "!", ")", "]"}
    no_space_after = {"(", "["}
    out: list[str] = []
    for i, item in enumerate(items):
        rendered = ast_to_typst(item)
        if i > 0 and rendered:
            prev = items[i - 1]
            prev_is_tight_op = isinstance(prev, Op) and prev.symbol in no_space_after
            cur_is_tight_op = isinstance(item, Op) and item.symbol in no_space_before
            if not prev_is_tight_op and not cur_is_tight_op:
                out.append(" ")
        out.append(rendered)
    return "".join(out)


def _typst_guard_comment(text: str) -> str:
    if "//" in text or "/*" in text or "*/" in text:
        return _typst_quote(text)
    return text


def ast_to_typst(node: MathNode | None) -> str:
    """Emit Typst math-mode source for a MathNode AST."""
    if node is None:
        return ""
    if isinstance(node, Num):
        return _typst_guard_comment(node.value)
    if isinstance(node, Ident):
        return _typst_guard_comment(node.name)
    if isinstance(node, Sym):
        return SYM_TABLE[node.name][1] if node.name in SYM_TABLE else _typst_quote(node.name)
    if isinstance(node, Op):
        if node.symbol in OP_TABLE:
            return OP_TABLE[node.symbol][1]
        if node.symbol in {"{", "}"}:
            return f"\\{node.symbol}"
        return _typst_guard_comment(node.symbol)
    if isinstance(node, Group):
        return _typst_join_group(node.items)
    if isinstance(node, Frac):
        return f"frac({ast_to_typst(node.num)}, {ast_to_typst(node.den)})"
    if isinstance(node, Sqrt):
        if node.index is not None:
            return f"root({ast_to_typst(node.index)}, {ast_to_typst(node.radicand)})"
        return f"sqrt({ast_to_typst(node.radicand)})"
    if isinstance(node, Script):
        base = ast_to_typst(node.base)
        if _typst_needs_parens(node.base) and not isinstance(node.base, (Delim, Accent, Style)):
            base = f"({base})"
        sub = f"_{_typst_script_arg(node.sub)}" if node.sub is not None else ""
        sup = f"^{_typst_script_arg(node.sup)}" if node.sup is not None else ""
        return f"{base}{sub}{sup}"
    if isinstance(node, BigOp):
        head = BIG_OPS[node.op][1] if node.op in BIG_OPS else node.op
        if node.lower is not None:
            head += f"_{_typst_script_arg(node.lower)}"
        if node.upper is not None:
            head += f"^{_typst_script_arg(node.upper)}"
        if node.body is not None:
            head += f" {ast_to_typst(node.body)}"
        return head
    if isinstance(node, Delim):
        left_t = DELIM_TYPST.get(node.left, node.left)
        right_t = DELIM_TYPST.get(node.right, node.right)
        body_t = ast_to_typst(node.body)
        if node.left == "." and node.right == ".":
            return body_t
        if node.left == ".":
            return f"{body_t} {right_t}"
        if node.right == ".":
            return f"{left_t} {body_t}"
        if node.left == "‖" and node.right == "‖":
            return f"norm({body_t})"
        return f"lr({left_t} {body_t} {right_t})"
    if isinstance(node, MathText):
        if not node.text:
            return '""'
        return f"upright({_typst_quote(node.text)})"
    if isinstance(node, Style):
        plain = _extract_plain_text(node.body)
        if node.style == "operatorname":
            if plain and plain in KNOWN_FUNCTIONS:
                return plain
            return f"op({_typst_quote(plain or ast_to_typst(node.body))})"
        if node.style == "mathrm":
            if plain is not None:
                return f"upright({_typst_quote(plain)})"
            return f"upright({ast_to_typst(node.body)})"
        if node.style == "mathbf":
            return f"bold({ast_to_typst(node.body)})"
        if node.style == "mathcal":
            return f"cal({ast_to_typst(node.body)})"
        return ast_to_typst(node.body)
    if isinstance(node, Accent):
        fn_map = {
            "hat": "hat",
            "bar": "overline",
            "vec": "arrow",
            "tilde": "tilde",
        }
        fn = fn_map.get(node.accent, node.accent)
        return f"{fn}({ast_to_typst(node.body)})"
    if isinstance(node, Matrix):
        delim_map = {
            "pmatrix": '"("',
            "bmatrix": '"["',
            "Bmatrix": '"{"',
            "vmatrix": '"|"',
            "Vmatrix": '"\u2016"',
            "matrix": "#none",
        }
        delim = delim_map.get(node.delim, '"("')
        row_strs = [", ".join(ast_to_typst(c) for c in row) for row in node.rows]
        return f"mat(delim: {delim}, {'; '.join(row_strs)})"
    if isinstance(node, Cases):
        row_strs = []
        for expr, cond in node.rows:
            e_str = ast_to_typst(expr)
            if cond is not None:
                row_strs.append(f"{e_str} & {ast_to_typst(cond)}")
            else:
                row_strs.append(e_str)
        return f"cases({', '.join(row_strs)})"
    return ""


# --- Emitter 3: Spoken Screen-Reader Alt Text ---


def _is_atomic_spoken(node: MathNode) -> bool:
    if isinstance(node, (Num, Ident, Sym, MathText)):
        return True
    if isinstance(node, Group) and len(node.items) == 1:
        return _is_atomic_spoken(node.items[0])
    return bool(isinstance(node, Style) and _is_atomic_spoken(node.body))


def _spoken_inner(node: MathNode | None) -> str:
    if node is None:
        return ""
    if isinstance(node, Num):
        return node.value
    if isinstance(node, Ident):
        return node.name
    if isinstance(node, Sym):
        return SYM_TABLE[node.name][2] if node.name in SYM_TABLE else node.name
    if isinstance(node, Op):
        if node.symbol in OP_TABLE:
            return OP_TABLE[node.symbol][2]
        return ASCII_OP_SPOKEN.get(node.symbol, node.symbol)
    if isinstance(node, Group):
        parts = [_spoken_inner(item) for item in node.items]
        return " ".join(p for p in parts if p)
    if isinstance(node, Frac):
        num_s = _spoken_inner(node.num) or "numerator"
        den_s = _spoken_inner(node.den) or "denominator"
        if not _is_atomic_spoken(node.num):
            num_s = f"the quantity {num_s}"
        if not _is_atomic_spoken(node.den):
            den_s = f"the quantity {den_s}"
        return f"{num_s} over {den_s}"
    if isinstance(node, Sqrt):
        rad_s = _spoken_inner(node.radicand)
        if node.index is None:
            return f"square root of {rad_s}"
        if isinstance(node.index, Num) and node.index.value == "3":
            return f"cube root of {rad_s}"
        idx_s = _spoken_inner(node.index)
        if isinstance(node.index, Num):
            return f"{idx_s}th root of {rad_s}"
        return f"root index {idx_s} of {rad_s}"
    if isinstance(node, Script):
        base_s = _spoken_inner(node.base)
        parts = [base_s] if base_s else []
        if node.sub is not None:
            sub_s = _spoken_inner(node.sub)
            if sub_s:
                parts.append(f"sub {sub_s}")
        if node.sup is not None:
            if isinstance(node.sup, Num) and node.sup.value == "2":
                parts.append("squared")
            elif isinstance(node.sup, Num) and node.sup.value == "3":
                parts.append("cubed")
            else:
                sup_s = _spoken_inner(node.sup)
                if sup_s:
                    parts.append(f"to the power of {sup_s}")
        return " ".join(parts)
    if isinstance(node, BigOp):
        name = BIG_OPS[node.op][2] if node.op in BIG_OPS else node.op
        parts = [name]
        if node.op == "lim":
            if node.lower is not None:
                parts.append(f"as {_spoken_inner(node.lower)}")
        else:
            if node.lower is not None:
                parts.append(f"from {_spoken_inner(node.lower)}")
            if node.upper is not None:
                parts.append(f"to {_spoken_inner(node.upper)}")
        if node.body is not None:
            parts.append(f"of {_spoken_inner(node.body)}")
        return " ".join(parts)
    if isinstance(node, Delim):
        body_s = _spoken_inner(node.body)
        l_s = DELIM_SPOKEN_LEFT.get(node.left, "")
        r_s = DELIM_SPOKEN_RIGHT.get(node.right, "")
        return " ".join(p for p in (l_s, body_s, r_s) if p)
    if isinstance(node, MathText):
        return node.text.strip()
    if isinstance(node, Style):
        plain = _extract_plain_text(node.body)
        if node.style == "operatorname":
            if plain and plain in KNOWN_FUNCTIONS:
                return KNOWN_FUNCTIONS[plain]
            if plain is not None:
                return plain
        if node.style == "mathrm" and plain is not None:
            return plain
        return _spoken_inner(node.body)
    if isinstance(node, Accent):
        body_s = _spoken_inner(node.body)
        if node.accent == "vec":
            return f"vector {body_s}"
        return f"{body_s} {node.accent}"
    if isinstance(node, Matrix):
        n_rows = len(node.rows)
        n_cols = max((len(r) for r in node.rows), default=0)
        row_phrases = []
        for idx, row in enumerate(node.rows, start=1):
            entries = ", ".join(_spoken_inner(c) for c in row)
            row_phrases.append(f"row {idx}: {entries}")
        return f"{n_rows} by {n_cols} matrix: {'; '.join(row_phrases)}"
    if isinstance(node, Cases):
        phrases = []
        for expr, cond in node.rows:
            e_s = _spoken_inner(expr)
            if cond is not None:
                c_s = _spoken_inner(cond)
                phrases.append(f"{e_s} {c_s}")
            else:
                phrases.append(e_s)
        return f"piecewise: {'; '.join(phrases)}"
    return ""


def ast_to_spoken_alt(node: MathNode | None) -> str:
    """Emit readable, non-empty English screen-reader alt text for a MathNode AST."""
    text = re.sub(r"\s+", " ", _spoken_inner(node)).strip()
    text = re.sub(r"\s+([,;:])", r"\1", text)
    return text or "math expression"


# --- Currency Guard (multi-locale currency prefixes and multilingual connector stopwords) ---

_CURRENCY_PREFIX_RE = re.compile(r"(?:R\$|US\$|€|£)", re.IGNORECASE)
_CURRENCY_RANGE_RE = re.compile(
    r"^\s*(?:R\$|US\$|€|£|\$)?\d[\d.,]*\s*[–—-]\s*(?:(?:R\$|US\$|€|£|\$)?\d[\d.,]*)?\s*$",
    re.IGNORECASE,
)
_CURRENCY_WORDS_RE = re.compile(
    r"^\s*(?:R\$|US\$|€|£|\$)?\d[\d.,]*\s+(?:"
    r"(?:and|to|or|vs\.?|per|for|from|at|in|of|ou|BRL|USD|EUR)\b"
    r"|(?:e|a)\s+"
    r")",
    re.IGNORECASE,
)
_CURRENCY_CODE_RE = re.compile(r"\d[\d.,]*\s+(?:BRL|USD|EUR)\b", re.IGNORECASE)


def is_probable_currency_span(s: str) -> bool:
    """Return True if a candidate `$...$` span is likely currency text rather than math."""
    if not s:
        return False
    return bool(
        _CURRENCY_PREFIX_RE.search(s)
        or _CURRENCY_RANGE_RE.match(s)
        or _CURRENCY_WORDS_RE.match(s)
        or _CURRENCY_CODE_RE.search(s)
    )
