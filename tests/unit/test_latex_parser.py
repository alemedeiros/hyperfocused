"""Unit tests for the recursive-descent LaTeX-subset parser and emitters."""

from __future__ import annotations

import unittest
from pathlib import Path

from hyperfocused.models import Severity
from hyperfocused.parse.ir import (
    Accent,
    BigOp,
    Cases,
    Delim,
    Frac,
    Group,
    Ident,
    MathText,
    Matrix,
    Num,
    Op,
    Script,
    Sqrt,
    Style,
    Sym,
)
from hyperfocused.parse.latex import (
    COMMON_SYMS,
    GREEK_LOWER,
    GREEK_UPPER,
    OP_TABLE,
    ast_to_html,
    ast_to_spoken_alt,
    ast_to_typst,
    is_complex_math,
    is_probable_currency_span,
    parse_latex,
)


class TestLatexParserAndEmitters(unittest.TestCase):
    def test_table_driven_emitters(self) -> None:
        cases: list[tuple[str, str, str, str]] = [
            # (latex, expected_html_substr, expected_typst, expected_alt)
            ("ab", '<var class="hf-ident">a</var><var class="hf-ident">b</var>', "a b", "a b"),
            ("x^2", "<sup>", "x^2", "x squared"),
            ("x^3", "<sup>", "x^3", "x cubed"),
            ("x_{i}^{n+1}", "<sub>", "x_i^(n + 1)", "x sub i to the power of n plus 1"),
            (r"\frac{a}{b}", "hf-frac", "frac(a, b)", "a over b"),
            (
                r"\dfrac{x+1}{y-2}",
                "hf-frac",
                "frac(x + 1, y - 2)",
                "the quantity x plus 1 over the quantity y minus 2",
            ),
            (r"\sqrt{x}", "hf-sqrt", "sqrt(x)", "square root of x"),
            (r"\sqrt[3]{x}", "hf-sqrt-idx", "root(3, x)", "cube root of x"),
            (r"\sqrt[n]{x+1}", "hf-sqrt-idx", "root(n, x + 1)", "root index n of x plus 1"),
            (r"\alpha \leq \beta", "α", "alpha <= beta", "alpha less than or equal to beta"),
            (r"a \geq b \neq c", "≥", "a >= b != c", "a greater than or equal to b not equal to c"),
            (r"a \cdot b \times c \pm d", "·", "a dot.op b times c plus.minus d", "a times b times c plus or minus d"),
            (r"x \approx \infty", "∞", "x approx infinity", "x approximately equal to infinity"),
            (r"\partial f \to 0", "∂", "diff f -> 0", "partial f to 0"),
            (r"A \longleftrightarrow B", "⟷", "A arrow.l.r.long B", "A left right arrow B"),
            (r"A \longrightarrow B", "⟶", "A arrow.r.long B", "A long right arrow B"),
            (r"A \longleftarrow B", "⟵", "A arrow.l.long B", "A long left arrow B"),
            (r"A \Longleftrightarrow B", "⟺", "A arrow.l.r.double.long B", "A if and only if B"),
            (r"A \Longrightarrow B", "⟹", "A arrow.r.double.long B", "A implies B"),
            (r"A \Longleftarrow B", "⟸", "A arrow.l.double.long B", "A is implied by B"),
            (r"A \iff B", "⟺", "A arrow.l.r.double.long B", "A if and only if B"),
            (r"A \implies B", "⟹", "A arrow.r.double.long B", "A implies B"),
            (
                r"\sum_{i=1}^{n} i^2",
                "∑",
                "sum_(i = 1)^n i^2",
                "sum from i equals 1 to n of i squared",
            ),
            (
                r"\int_{0}^{\infty} e^{-x}",
                "∫",
                "integral_0^infinity e^(- x)",
                "integral from 0 to infinity of e to the power of minus x",
            ),
            (
                r"\prod_{k=1}^{m} k",
                "∏",
                "product_(k = 1)^m k",
                "product from k equals 1 to m of k",
            ),
            (
                r"\lim_{x \to 0} \frac{\sin x}{x}",
                "hf-bigop",
                "lim_(x -> 0) frac(sin x, x)",
                "limit as x to 0 of the quantity sine x over x",
            ),
            (r"\left( x + 1 \right)", "hf-delim", "lr(( x + 1 ))", "open paren x plus 1 close paren"),
            (r"\left. \frac{a}{b} \right|", "hf-delim", "frac(a, b) |", "a over b end absolute value"),
            (r"\left\{ x \right.", "hf-delim", "\\{ x", "open brace x"),
            (r"\text{total cost}", "hf-math-text", 'upright("total cost")', "total cost"),
            (r"x_{\text{max}}", "hf-math-text", 'x_upright("max")', "x sub max"),
            (r"\mathrm{kg}", "hf-math-rm", 'upright("kg")', "kg"),
            (r"\mathbf{v}", "hf-math-bf", "bold(v)", "v"),
            (r"\mathcal{L}", "hf-math-cal", "cal(L)", "L"),
            (r"\operatorname{argmax} f", "hf-math-op", 'op("argmax") f', "argmax f"),
            (r"\hat{y}", "hf-accent-hat", "hat(y)", "y hat"),
            (r"\bar{x}", "hf-accent-bar", "overline(x)", "x bar"),
            (r"\vec{v}", "hf-accent-vec", "arrow(v)", "vector v"),
            (r"\tilde{p}", "hf-accent-tilde", "tilde(p)", "p tilde"),
            (
                r"\begin{pmatrix} a & b \\ c & d \end{pmatrix}",
                "hf-matrix-pmatrix",
                'mat(delim: "(", a, b; c, d)',
                "2 by 2 matrix: row 1: a, b; row 2: c, d",
            ),
            (
                r"\begin{bmatrix} 1 & 2 \\ 3 & 4 \end{bmatrix}",
                "hf-matrix-bmatrix",
                'mat(delim: "[", 1, 2; 3, 4)',
                "2 by 2 matrix: row 1: 1, 2; row 2: 3, 4",
            ),
            (
                r"\begin{cases} x & x \geq 0 \\ -x & x < 0 \end{cases}",
                "hf-cases",
                "cases(x & x >= 0, - x & x < 0)",
                "piecewise: x x greater than or equal to 0; minus x x less than 0",
            ),
        ]
        for latex, html_sub, expected_typst, expected_alt in cases:
            with self.subTest(latex=latex):
                res = parse_latex(latex, source_path="test.md", line=10)
                self.assertEqual(res.diagnostics, (), msg=f"unexpected diagnostics for {latex}")
                self.assertIsNotNone(res.ast)
                html_out = ast_to_html(res.ast)
                typst_out = ast_to_typst(res.ast)
                alt_out = ast_to_spoken_alt(res.ast)
                self.assertIn(html_sub, html_out)
                self.assertNotIn("\\", html_out)
                self.assertEqual(typst_out, expected_typst)
                self.assertEqual(alt_out, expected_alt)
                self.assertTrue(alt_out.strip())

    def test_all_15_ast_variants_produced(self) -> None:
        samples = [
            "42",
            "x",
            r"\alpha",
            r"+",
            r"a + b",
            r"\frac{1}{2}",
            r"\sqrt[3]{8}",
            r"x_1^2",
            r"\sum_{i=1}^n i",
            r"\left( x \right)",
            r"\text{hi}",
            r"\mathbf{A}",
            r"\hat{x}",
            r"\begin{pmatrix} 1 & 2 \\ 3 & 4 \end{pmatrix}",
            r"\begin{cases} 1 & x > 0 \\ 0 & x \leq 0 \end{cases}",
        ]
        seen: set[type] = set()

        def walk(node: object) -> None:
            if node is None:
                return
            seen.add(type(node))
            if isinstance(node, Group):
                for item in node.items:
                    walk(item)
            elif isinstance(node, Frac):
                walk(node.num)
                walk(node.den)
            elif isinstance(node, Sqrt):
                walk(node.index)
                walk(node.radicand)
            elif isinstance(node, Script):
                walk(node.base)
                walk(node.sub)
                walk(node.sup)
            elif isinstance(node, BigOp):
                walk(node.lower)
                walk(node.upper)
                walk(node.body)
            elif isinstance(node, (Delim, Style, Accent)):
                walk(node.body)
            elif isinstance(node, Matrix):
                for row in node.rows:
                    for cell in row:
                        walk(cell)
            elif isinstance(node, Cases):
                for expr, cond in node.rows:
                    walk(expr)
                    walk(cond)

        for sample in samples:
            res = parse_latex(sample)
            self.assertEqual(res.diagnostics, ())
            walk(res.ast)

        expected = {
            Num,
            Ident,
            Sym,
            Op,
            Group,
            Frac,
            Sqrt,
            Script,
            BigOp,
            Delim,
            MathText,
            Style,
            Accent,
            Matrix,
            Cases,
        }
        self.assertEqual(seen, expected)

    def test_symbol_table_coverage(self) -> None:
        total = len(GREEK_LOWER) + len(GREEK_UPPER) + len(COMMON_SYMS) + len(OP_TABLE)
        self.assertGreaterEqual(total, 70)

    def test_unsupported_macro_emits_error_finding(self) -> None:
        res = parse_latex(r"\alpha + \bogusmacro{x}", source_path=Path("doc.md"), line=42)
        self.assertIsNone(res.ast)
        self.assertEqual(len(res.diagnostics), 1)
        f = res.diagnostics[0]
        self.assertEqual(f.rule_id, "HF-MATH-UNSUPPORTED")
        self.assertEqual(f.severity, Severity.ERROR)
        self.assertEqual(f.path, "doc.md")
        self.assertEqual(f.line, 42)
        self.assertIn(r"\bogusmacro", f.message)

    def test_unsupported_environment_emits_error_finding(self) -> None:
        res = parse_latex(r"\begin{align} x &= 1 \end{align}", source_path="eq.md", line=7)
        self.assertIsNone(res.ast)
        self.assertEqual(res.diagnostics[0].rule_id, "HF-MATH-UNSUPPORTED")
        self.assertEqual(res.diagnostics[0].severity, Severity.ERROR)
        self.assertEqual(res.diagnostics[0].line, 7)

    def test_html_escapes_text_and_typst_quotes_safely(self) -> None:
        node = MathText('<script>"a"\\b</script>')
        html_out = ast_to_html(node)
        self.assertNotIn("<script>", html_out)
        self.assertIn("&lt;script&gt;", html_out)
        typst_out = ast_to_typst(node)
        self.assertEqual(typst_out, r'upright("<script>\"a\"\\b</script>")')

    def test_spoken_alt_never_empty(self) -> None:
        self.assertTrue(ast_to_spoken_alt(None).strip())
        self.assertTrue(ast_to_spoken_alt(Group(())).strip())

    def test_is_complex_math(self) -> None:
        for simple in ("x", "ab", "x^2 + 1", r"\alpha + \beta"):
            self.assertFalse(is_complex_math(parse_latex(simple).ast), msg=simple)
        for complex_expr in (
            r"\frac{1}{2}",
            r"\sqrt{x}",
            r"\sum_{i=1}^n i",
            r"\begin{pmatrix} 1 & 2 \end{pmatrix}",
            r"\begin{cases} 1 & x > 0 \end{cases}",
            r"x + \frac{1}{y}",
        ):
            self.assertTrue(is_complex_math(parse_latex(complex_expr).ast), msg=complex_expr)

    def test_currency_guard(self) -> None:
        currency_samples = [
            "R$ 100",
            "US$50",
            "€25",
            "£10",
            "$50–$60",
            "50–",
            "50–60",
            "50 and ",
            "50 and 60",
            "10 to 20",
            "10 or 20",
            "10 vs 20",
            "10 per unit",
            "10 for two",
            "10 from here",
            "10 at noon",
            "10 in cash",
            "10 of them",
            "50 e ",
            "50 e 60",
            "50 a 60",
            "50 ou 60",
            "50 BRL",
            "100 USD",
            "90 EUR",
        ]
        for s in currency_samples:
            with self.subTest(currency=s):
                self.assertTrue(is_probable_currency_span(s))

        math_samples = [
            "x + 1",
            "a = b",
            "ab",
            "2x",
            "2 e",
            r"\frac{1}{2}",
            "E = mc^2",
            "3.14",
            "10 + 20",
            "x_1",
        ]
        for s in math_samples:
            with self.subTest(math=s):
                self.assertFalse(is_probable_currency_span(s))


if __name__ == "__main__":
    unittest.main()
