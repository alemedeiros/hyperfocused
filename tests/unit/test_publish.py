"""Unit tests for illustrate (svg2png/verify) and publish (local/drive/git)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import stat
import struct
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from hyperfocused import cli
from hyperfocused.illustrate.cli_cmd import render_svg_to_png, verify_images
from hyperfocused.models import ExitCode, Severity
from hyperfocused.publish.git_export import check_markdown_links, export_git
from hyperfocused.publish.local import publish_local
from tests._support import skip_unless_binary


def _make_png(width: int, height: int, *, pad: int = 0) -> bytes:
    """Build a minimal valid PNG header + IHDR + optional trailing padding."""
    sig = b"\x89PNG\r\n\x1a\n"
    ihdr_data = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    ihdr = struct.pack(">I", len(ihdr_data)) + b"IHDR" + ihdr_data + b"\x00\x00\x00\x00"
    iend = struct.pack(">I", 0) + b"IEND" + b"\x00\x00\x00\x00"
    return sig + ihdr + (b"\x00" * pad) + iend


def _make_jpeg(width: int, height: int, *, sof_marker: int = 0xC0) -> bytes:
    """Build a minimal valid JPEG byte stream containing SOF0 or SOF2."""
    soi = b"\xff\xd8"
    app0_body = b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    app0 = b"\xff\xe0" + struct.pack(">H", len(app0_body) + 2) + app0_body
    # SOF segment: precision (1) + height (2) + width (2) + components (1) + 3 bytes
    sof_body = struct.pack(">BHHBBBB", 8, height, width, 1, 1, 0x11, 0)
    sof = bytes([0xFF, sof_marker]) + struct.pack(">H", len(sof_body) + 2) + sof_body
    eoi = b"\xff\xd9"
    return soi + app0 + sof + eoi


def _fake_local_path() -> str:
    return "/" + "Users" + "/" + "sample" + "/private/secret.txt"


def _fake_email() -> str:
    return "alice" + "@" + "contoso" + ".org"


def _fake_drive_id() -> str:
    return "1AbC" + ("dEfG" * 7)


def _snapshot_tree(root: Path) -> dict[str, tuple[str, int, bytes | None]]:
    """Capture relative path -> (kind, inode, content_bytes) for exact rollback checks."""
    snap: dict[str, tuple[str, int, bytes | None]] = {}
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        current = Path(dirpath)
        for name in sorted(dirnames):
            p = current / name
            st = os.lstat(p)
            rel = str(p.relative_to(root))
            snap[rel] = ("dir", st.st_ino, None)
        for name in sorted(filenames):
            p = current / name
            st = os.lstat(p)
            rel = str(p.relative_to(root))
            data = p.read_bytes() if stat.S_ISREG(st.st_mode) else None
            snap[rel] = ("file", st.st_ino, data)
    return snap


def _write_manifest(root: Path, slug: str = "demo-proj") -> Path:
    path = root / "hyperfocused.toml"
    path.write_text(
        f'schema_version = 1\n\n[project]\nslug = "{slug}"\ntitle = "Demo Project"\n',
        encoding="utf-8",
    )
    return path


class TestPublishLocal(unittest.TestCase):
    def _build_project(self, root: Path) -> tuple[Path, Path, Path]:
        _write_manifest(root)
        docs = root / "docs"
        assets = root / "assets"
        docs.mkdir()
        assets.mkdir()
        guide = docs / "guide.md"
        img = assets / "diagram.png"
        pdf = root / "booklet.pdf"
        guide.write_text(
            "# Guide\n\n![Diagram](../assets/diagram.png)\n\n"
            "[Ref][ref1]\n\n"
            "[ref1]: ../assets/diagram.png\n\n"
            '<img src="../assets/diagram.png" alt="ok">\n',
            encoding="utf-8",
        )
        img.write_bytes(_make_png(120, 80))
        pdf.write_bytes(b"%PDF-1.4\n%fake\n")
        return guide, img, pdf

    def test_local_tuck_preserves_inode_and_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            guide, img, pdf = self._build_project(root)
            guide_ino = os.lstat(guide).st_ino
            img_ino = os.lstat(img).st_ino
            pdf_ino = os.lstat(pdf).st_ino

            code1, rep1 = publish_local(root, target="local")
            self.assertEqual(code1, ExitCode.OK)
            self.assertTrue(rep1.ok)
            self.assertEqual(rep1.metrics["status"], "PUBLISHED")

            archived_guide = root / "_markdown_source" / "docs" / "guide.md"
            archived_img = root / "_markdown_source" / "assets" / "diagram.png"
            self.assertTrue(archived_guide.is_file())
            self.assertTrue(archived_img.is_file())
            self.assertFalse(guide.exists())
            self.assertFalse(img.exists())
            self.assertTrue(pdf.is_file())
            self.assertEqual(os.lstat(archived_guide).st_ino, guide_ino)
            self.assertEqual(os.lstat(archived_img).st_ino, img_ino)
            self.assertEqual(os.lstat(pdf).st_ino, pdf_ino)

            # Second run is a clean idempotent SKIP
            code2, rep2 = publish_local(root, target="local")
            self.assertEqual(code2, ExitCode.OK)
            self.assertTrue(rep2.ok)
            self.assertEqual(rep2.metrics["status"], "SKIP")
            self.assertEqual(os.lstat(archived_guide).st_ino, guide_ino)

    def test_dry_run_makes_zero_mutations(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._build_project(root)
            before = _snapshot_tree(root)

            code, rep = publish_local(root, target="local", dry_run=True)
            self.assertEqual(code, ExitCode.OK)
            self.assertEqual(rep.metrics["status"], "DRY_RUN")
            self.assertGreater(rep.metrics["planned_moves"], 0)
            self.assertEqual(_snapshot_tree(root), before)

    def test_symlink_hard_fail(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._build_project(root)
            os.symlink("booklet.pdf", root / "docs" / "evil-link.md")
            before = _snapshot_tree(root)

            code, rep = publish_local(root, target="local")
            self.assertEqual(code, ExitCode.FAIL)
            self.assertFalse(rep.ok)
            self.assertTrue(any(f.rule_id == "HF-PUBLISH-SYMLINK" for f in rep.findings))
            self.assertEqual(_snapshot_tree(root), before)

    def test_mixed_partial_state_hard_fails_without_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._build_project(root)
            # Simulate partial prior run: assets already archived, docs still at root
            arch_assets = root / "_markdown_source" / "assets"
            arch_assets.mkdir(parents=True)
            os.rename(root / "assets" / "diagram.png", arch_assets / "diagram.png")
            (root / "assets").rmdir()
            before = _snapshot_tree(root)

            code, rep = publish_local(root, target="local")
            self.assertEqual(code, ExitCode.FAIL)
            self.assertTrue(any(f.rule_id == "HF-PUBLISH-PARTIAL" for f in rep.findings))
            self.assertEqual(_snapshot_tree(root), before)

    def test_conflict_both_exist_hard_fails_without_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._build_project(root)
            dup = root / "_markdown_source" / "docs"
            dup.mkdir(parents=True)
            (dup / "guide.md").write_text("# Duplicate\n", encoding="utf-8")
            before = _snapshot_tree(root)

            code, rep = publish_local(root, target="local")
            self.assertEqual(code, ExitCode.FAIL)
            self.assertTrue(any(f.rule_id == "HF-PUBLISH-CONFLICT" for f in rep.findings))
            self.assertEqual(_snapshot_tree(root), before)

    def test_injected_mid_move_failure_rolls_back_entire_tree(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            self._build_project(root)
            extra = root / "notes"
            extra.mkdir()
            (extra / "a.md").write_text("# A\n", encoding="utf-8")
            before = _snapshot_tree(root)

            calls = 0

            def failing_rename(src: Path, dst: Path) -> None:
                nonlocal calls
                calls += 1
                if calls == 2:
                    raise OSError("injected disk failure")
                os.rename(src, dst)

            code, rep = publish_local(root, target="local", _rename_fn=failing_rename)
            self.assertEqual(code, ExitCode.FAIL)
            self.assertEqual(rep.metrics["status"], "ROLLED_BACK")
            self.assertEqual(rep.metrics["rolled_back"], 1)
            self.assertEqual(_snapshot_tree(root), before)

    def test_pii_leak_blocks_publish(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            guide, _, _ = self._build_project(root)
            guide.write_text(
                f"# Leaky\n\nPath: {_fake_local_path()}\nMail: {_fake_email()}\n",
                encoding="utf-8",
            )
            before = _snapshot_tree(root)

            code, rep = publish_local(root, target="local")
            self.assertEqual(code, ExitCode.FAIL)
            rule_ids = {f.rule_id for f in rep.findings}
            self.assertIn("HF-PII-PATH", rule_ids)
            self.assertIn("HF-PII-EMAIL", rule_ids)
            self.assertEqual(_snapshot_tree(root), before)

    def test_link_containment_catches_escapes_and_schemes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            archive_root = Path(td) / "_markdown_source"
            md = archive_root / "docs" / "guide.md"
            text = "\n".join(
                [
                    "[escape](../../outside.txt)",
                    "[enc](%2e%2e/%2e%2e/outside.txt)",
                    "[file](file" + ":///etc/passwd)",
                    "[file_short](file" + ":/etc/passwd)",
                    "[![alt](ok.png)](../../nested-escape.md)",
                    "[![bad_img](../../nested-img.png)](ok.html)",
                    "[nul](foo%00bar.md)",
                    "[ref]: ../../secret.md",
                    '<a href="../../bad.html">x</a>',
                    "[ok](../assets/img.png#fig1)",
                    "```md",
                    "[ignored](../../in-code.md)",
                    "```",
                    "Inline `[ignored](../../inline.md)` stays safe.",
                ]
            )
            findings = check_markdown_links(
                md,
                text,
                effective_base_dir=md.parent,
                containment_root=archive_root,
            )
            self.assertEqual(len(findings), 9)
            rule_ids = [f.rule_id for f in findings]
            self.assertEqual(rule_ids.count("HF-LINK-ESCAPE"), 6)
            self.assertEqual(rule_ids.count("HF-LINK-FILE-URI"), 2)
            self.assertEqual(rule_ids.count("HF-LINK-CONTROL"), 1)

    def test_destination_safety_refuses_root_home_and_git(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            git_sub = Path(td) / ".git" / "sub"
            git_sub.mkdir(parents=True)
            for bad in (Path("/"), Path.home(), git_sub):
                code, rep = publish_local(bad, target="local")
                self.assertEqual(code, ExitCode.USAGE)
                self.assertTrue(any(f.rule_id == "HF-PUBLISH-DEST" for f in rep.findings))


class TestPublishDrive(unittest.TestCase):
    def test_nested_protected_items_stay_in_place(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_manifest(root)
            nested = root / "chapter"
            meta = nested / "metadata"
            meta.mkdir(parents=True)
            gdoc = nested / "spec.gdoc"
            gsheet = nested / "data.gsheet"
            meta_file = meta / "info.json"
            sibling_md = nested / "notes.md"
            sibling_img = nested / "fig.png"

            gdoc.write_text(json.dumps({"doc_id": _fake_drive_id()}), encoding="utf-8")
            gsheet.write_text(json.dumps({"doc_id": _fake_drive_id()}), encoding="utf-8")
            meta_file.write_text("{}", encoding="utf-8")
            sibling_md.write_text("# Notes\n\n![Fig](fig.png)\n", encoding="utf-8")
            sibling_img.write_bytes(_make_png(64, 64))

            code, rep = publish_local(root, target="drive")
            self.assertEqual(code, ExitCode.OK)
            self.assertTrue(rep.ok)

            # Protected items never moved
            self.assertTrue(gdoc.is_file())
            self.assertTrue(gsheet.is_file())
            self.assertTrue(meta_file.is_file())
            # Unprotected siblings moved into mirrored _markdown_source/chapter/
            self.assertFalse(sibling_md.exists())
            self.assertFalse(sibling_img.exists())
            self.assertTrue((root / "_markdown_source" / "chapter" / "notes.md").is_file())
            self.assertTrue((root / "_markdown_source" / "chapter" / "fig.png").is_file())

            # Idempotent 2nd run
            code2, rep2 = publish_local(root, target="drive")
            self.assertEqual(code2, ExitCode.OK)
            self.assertEqual(rep2.metrics["status"], "SKIP")

    def test_verify_stubs_rejects_flag_doc_id_without_invoking_gdrive(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bin_dir = Path(td) / "fakebin"
            bin_dir.mkdir()
            marker = Path(td) / "gdrive-was-called"
            fake_gdrive = bin_dir / "gdrive"
            fake_gdrive.write_text(
                f"#!/bin/sh\necho called > '{marker}'\nexit 0\n",
                encoding="utf-8",
            )
            fake_gdrive.chmod(0o755)

            _write_manifest(root)
            (root / "bad.gdoc").write_text(json.dumps({"doc_id": "--flag"}), encoding="utf-8")

            with mock.patch.dict(os.environ, {"PATH": str(bin_dir)}):
                code, rep = publish_local(root, target="drive", verify_stubs=True)
            self.assertEqual(code, ExitCode.FAIL)
            self.assertTrue(any(f.rule_id == "HF-DRIVE-STUB-ID" for f in rep.findings))
            self.assertFalse(marker.exists())

    def test_verify_stubs_missing_gdrive_skips_and_warns(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_manifest(root)
            (root / "ok.gdoc").write_text(
                json.dumps({"doc_id": _fake_drive_id()}),
                encoding="utf-8",
            )
            (root / "note.md").write_text("# Clean\n", encoding="utf-8")

            with mock.patch.dict(os.environ, {"PATH": ""}):
                code, rep = publish_local(root, target="drive", verify_stubs=True)
            self.assertEqual(code, ExitCode.OK)
            self.assertTrue(
                any(
                    f.rule_id == "HF-DRIVE-NO-CLI" and f.severity == Severity.WARNING
                    for f in rep.findings
                )
            )

    def test_verify_stubs_invokes_gdrive_with_double_dash(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bin_dir = Path(td) / "fakebin"
            bin_dir.mkdir()
            args_log = Path(td) / "args.txt"
            fake_gdrive = bin_dir / "gdrive"
            fake_gdrive.write_text(
                f"#!/bin/sh\nprintf '%s\\n' \"$@\" > '{args_log}'\necho '{{}}'\nexit 0\n",
                encoding="utf-8",
            )
            fake_gdrive.chmod(0o755)

            doc_id = _fake_drive_id()
            _write_manifest(root)
            (root / "ok.gdoc").write_text(json.dumps({"doc_id": doc_id}), encoding="utf-8")
            (root / "note.md").write_text("# Clean\n", encoding="utf-8")

            with mock.patch.dict(os.environ, {"PATH": str(bin_dir)}):
                code, _rep = publish_local(root, target="drive", verify_stubs=True)
            self.assertEqual(code, ExitCode.OK)
            self.assertEqual(
                args_log.read_text(encoding="utf-8").splitlines(),
                ["readonly", "info", "--json", "--", doc_id],
            )

    def test_verify_stubs_respects_custom_verifier_env(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bin_dir = Path(td) / "fakebin"
            bin_dir.mkdir()
            args_log = Path(td) / "custom_args.txt"
            fake_bin = bin_dir / "custom-drive-cli"
            fake_bin.write_text(
                f"#!/bin/sh\nprintf '%s\\n' \"$@\" > '{args_log}'\necho '{{}}'\nexit 0\n",
                encoding="utf-8",
            )
            fake_bin.chmod(0o755)

            doc_id = _fake_drive_id()
            _write_manifest(root)
            (root / "ok.gdoc").write_text(json.dumps({"doc_id": doc_id}), encoding="utf-8")
            (root / "note.md").write_text("# Clean\n", encoding="utf-8")

            with mock.patch.dict(
                os.environ,
                {"PATH": str(bin_dir), "HYPERFOCUSED_DRIVE_VERIFIER": "custom-drive-cli"},
            ):
                code, rep = publish_local(root, target="drive", verify_stubs=True)
            self.assertEqual(code, ExitCode.OK)
            self.assertEqual(rep.metrics["drive_stubs"]["stubs_verified"], 1)
            self.assertEqual(
                args_log.read_text(encoding="utf-8").splitlines(),
                ["readonly", "info", "--json", "--", doc_id],
            )


class TestGitExport(unittest.TestCase):
    def test_clean_copy_strips_drive_stubs_and_verifies_sha256(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = base / "project"
            dst = base / "export"
            src.mkdir()
            _write_manifest(src)
            (src / "docs").mkdir()
            (src / "assets").mkdir()
            (src / "metadata").mkdir()
            (src / "_markdown_source").mkdir()

            md = src / "docs" / "guide.md"
            img = src / "assets" / "fig.png"
            pdf = src / "book.pdf"
            md.write_text("# Export\n\n![Fig](../assets/fig.png)\n", encoding="utf-8")
            img.write_bytes(_make_png(200, 100))
            pdf.write_bytes(b"%PDF-1.4\n")
            (src / "doc.gdoc").write_text("{}", encoding="utf-8")
            (src / "sheet.gsheet").write_text("{}", encoding="utf-8")
            (src / "metadata" / "state.json").write_text("{}", encoding="utf-8")
            (src / "_markdown_source" / "old.md").write_text("# Old\n", encoding="utf-8")

            code, rep = export_git(src, dst, include_pdfs=False)
            self.assertEqual(code, ExitCode.OK)
            self.assertTrue(rep.ok)
            self.assertEqual(rep.metrics["sha256_verified"], rep.metrics["copied_files"])

            # Verify SHA-256 equality and untouched source
            exported_md = dst / "docs" / "guide.md"
            exported_img = dst / "assets" / "fig.png"
            self.assertEqual(
                hashlib.sha256(md.read_bytes()).hexdigest(),
                hashlib.sha256(exported_md.read_bytes()).hexdigest(),
            )
            self.assertEqual(
                hashlib.sha256(img.read_bytes()).hexdigest(),
                hashlib.sha256(exported_img.read_bytes()).hexdigest(),
            )
            self.assertTrue((src / "doc.gdoc").is_file())
            self.assertFalse((dst / "doc.gdoc").exists())
            self.assertFalse((dst / "sheet.gsheet").exists())
            self.assertFalse((dst / "metadata").exists())
            self.assertFalse((dst / "_markdown_source").exists())
            self.assertFalse((dst / "book.pdf").exists())

            # With include_pdfs=True
            dst_pdf = base / "export_pdf"
            code2, _ = export_git(src, dst_pdf, include_pdfs=True)
            self.assertEqual(code2, ExitCode.OK)
            self.assertTrue((dst_pdf / "book.pdf").is_file())

    def test_git_export_rejects_symlink_and_dest_eq_root(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = base / "project"
            src.mkdir()
            _write_manifest(src)
            code_eq, rep_eq = export_git(src, src)
            self.assertEqual(code_eq, ExitCode.USAGE)
            self.assertTrue(any(f.rule_id == "HF-GIT-DEST" for f in rep_eq.findings))

            os.symlink("hyperfocused.toml", src / "link.md")
            code_sym, rep_sym = export_git(src, base / "out")
            self.assertEqual(code_sym, ExitCode.FAIL)
            self.assertTrue(any(f.rule_id == "HF-PUBLISH-SYMLINK" for f in rep_sym.findings))

    def test_git_export_blocks_pii_without_writing_dest(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = base / "project"
            dst = base / "export"
            src.mkdir()
            _write_manifest(src)
            (src / "leak.md").write_text(f"leak: {_fake_local_path()}\n", encoding="utf-8")

            code, rep = export_git(src, dst)
            self.assertEqual(code, ExitCode.FAIL)
            self.assertTrue(
                any(
                    f.rule_id == "HF-PII-PATH" and f.severity == Severity.ERROR
                    for f in rep.findings
                )
            )
            self.assertFalse(dst.exists())

    def test_git_export_advisory_uuid_and_drive_are_warning_non_blocking(self) -> None:
        uuid_parts = ("12345678", "1234", "4234", "8234", "123456789012")
        fake_uuid = "-".join(uuid_parts)
        fake_drive = "https://" + "docs.google.com" + "/document/d/" + ("1" + "AbCdEf" * 5)
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            src = base / "project"
            dst = base / "export"
            src.mkdir()
            _write_manifest(src)
            (src / "notes.md").write_text(
                f"# Notes\n\nID: {fake_uuid}\nRef: {fake_drive}\n",
                encoding="utf-8",
            )

            code, rep = export_git(src, dst)
            self.assertEqual(code, ExitCode.OK)
            self.assertTrue(rep.ok)
            by_rule = {f.rule_id: f.severity for f in rep.findings}
            self.assertEqual(by_rule.get("HF-PII-UUID"), Severity.WARNING)
            self.assertEqual(by_rule.get("HF-PII-DRIVE"), Severity.WARNING)
            self.assertTrue((dst / "notes.md").is_file())

    def test_symlinked_root_dest_and_subdir_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            real_src = base / "real_src"
            real_src.mkdir()
            _write_manifest(real_src)
            (real_src / "docs").mkdir()
            (real_src / "docs" / "guide.md").write_text("# Ok\n", encoding="utf-8")

            src_link = base / "src_link"
            os.symlink(real_src, src_link)

            code_loc, rep_loc = publish_local(src_link, target="local")
            self.assertEqual(code_loc, ExitCode.FAIL)
            self.assertTrue(any(f.rule_id == "HF-PUBLISH-SYMLINK" for f in rep_loc.findings))

            code_git_src, rep_git_src = export_git(src_link, base / "out1")
            self.assertEqual(code_git_src, ExitCode.FAIL)
            self.assertTrue(any(f.rule_id == "HF-PUBLISH-SYMLINK" for f in rep_git_src.findings))

            outside = base / "outside"
            outside.mkdir()
            dst_link = base / "dst_link"
            os.symlink(outside, dst_link)
            code_git_dst, rep_git_dst = export_git(real_src, dst_link)
            self.assertEqual(code_git_dst, ExitCode.FAIL)
            self.assertTrue(any(f.rule_id == "HF-PUBLISH-SYMLINK" for f in rep_git_dst.findings))
            self.assertEqual(list(outside.iterdir()), [])

            # Symlinked subdirectory inside existing dest_dir must fail with zero writes outside
            dst_sub = base / "dst_sub"
            dst_sub.mkdir()
            os.symlink(outside, dst_sub / "docs")
            code_sub, rep_sub = export_git(real_src, dst_sub)
            self.assertEqual(code_sub, ExitCode.FAIL)
            self.assertTrue(any(f.rule_id == "HF-PUBLISH-SYMLINK" for f in rep_sub.findings))
            self.assertEqual(list(outside.iterdir()), [])

    def test_cli_git_target_discovers_manifest_from_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            proj = base / "proj"
            proj.mkdir()
            outside = base / "outside_export"
            (proj / "hyperfocused.toml").write_text(
                'schema_version = 1\n\n[project]\nslug = "demo"\ntitle = "Demo"\n\n'
                '[lint]\nextra_pii_patterns = ["SECRET_CANARY_TOKEN"]\n',
                encoding="utf-8",
            )
            (proj / "note.md").write_text("Contains SECRET_CANARY_TOKEN\n", encoding="utf-8")

            prev_cwd = Path.cwd()
            buf = io.StringIO()
            try:
                os.chdir(proj)
                with redirect_stdout(buf), redirect_stderr(io.StringIO()):
                    rc = cli.main(["--json", "publish", "--target", "git", "--dest", str(outside)])
            finally:
                os.chdir(prev_cwd)
            self.assertEqual(rc, ExitCode.FAIL)
            payload = json.loads(buf.getvalue())
            self.assertTrue(any(f["rule_id"] == "HF-PII-EXTRA" for f in payload["findings"]))
            self.assertFalse(outside.exists())


class TestIllustrate(unittest.TestCase):
    def test_svg2png_blocks_xinclude_and_entity(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            xi_svg = root / "xi.svg"
            xi_svg.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" '
                'xmlns:xi="http://www.w3.org/2001/XInclude">'
                '<xi:include href="file' + ':///etc/passwd"/></svg>',
                encoding="utf-8",
            )
            ent_svg = root / "ent.svg"
            ent_svg.write_text(
                '<!DOCTYPE svg [<!ENTITY xxe "boom">]>'
                '<svg xmlns="http://www.w3.org/2000/svg"><text>&xxe;</text></svg>',
                encoding="utf-8",
            )
            out_png = root / "out.png"

            for bad in (xi_svg, ent_svg):
                code, rep = render_svg_to_png(bad, out_png)
                self.assertEqual(code, ExitCode.FAIL)
                self.assertTrue(any(f.rule_id == "HF-SVG-UNSAFE" for f in rep.findings))
                self.assertFalse(out_png.exists())

    def test_svg2png_rejects_symlink_input_and_output(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            real_svg = root / "real.svg"
            real_svg.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" width="40" height="20">'
                '<rect width="40" height="20" fill="#123456"/></svg>',
                encoding="utf-8",
            )
            sym_svg = root / "sym.svg"
            os.symlink(real_svg, sym_svg)
            out_png = root / "out.png"

            code_in, rep_in = render_svg_to_png(sym_svg, out_png)
            self.assertEqual(code_in, ExitCode.FAIL)
            self.assertTrue(any(f.rule_id == "HF-ILLUS-INPUT" for f in rep_in.findings))
            self.assertFalse(out_png.exists())

            target_png = root / "target.png"
            target_png.write_bytes(b"keep")
            sym_out = root / "sym.png"
            os.symlink(target_png, sym_out)
            code_out, rep_out = render_svg_to_png(real_svg, sym_out)
            self.assertEqual(code_out, ExitCode.FAIL)
            self.assertTrue(any(f.rule_id == "HF-ILLUS-SYMLINK" for f in rep_out.findings))
            self.assertEqual(target_png.read_bytes(), b"keep")

    def test_svg2png_missing_rsvg_returns_missing_dep(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            svg = root / "ok.svg"
            svg.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" width="100" height="50">'
                '<rect width="100" height="50" fill="#123456"/></svg>',
                encoding="utf-8",
            )
            with mock.patch.dict(os.environ, {"PATH": ""}):
                code, rep = render_svg_to_png(svg, root / "out.png")
            self.assertEqual(code, ExitCode.MISSING_DEP)
            self.assertFalse(rep.ok)

    @skip_unless_binary("rsvg-convert")
    def test_svg2png_renders_valid_png(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            svg = root / "card.svg"
            out_png = root / "card.png"
            svg.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="100">'
                '<rect width="200" height="100" fill="#224466"/></svg>',
                encoding="utf-8",
            )
            code, rep = render_svg_to_png(svg, out_png, width=400)
            self.assertEqual(code, ExitCode.OK)
            self.assertTrue(out_png.is_file())
            self.assertEqual(rep.metrics["width"], 400)
            self.assertEqual(rep.metrics["height"], 200)

    def test_verify_png_jpeg_headers_and_dual_pair(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            concept = root / "fig1_concept.jpg"
            computed = root / "fig1_computed.png"
            prog = root / "fig2_concept.jpeg"
            prog_comp = root / "fig2_computed.png"
            corrupt = root / "bad.png"
            empty = root / "empty.png"
            symlink = root / "sym.png"

            concept.write_bytes(_make_jpeg(800, 600, sof_marker=0xC0))
            computed.write_bytes(_make_png(1200, 600, pad=16))
            prog.write_bytes(_make_jpeg(1024, 512, sof_marker=0xC2))
            prog_comp.write_bytes(_make_png(1024, 512))
            corrupt.write_bytes(b"not an image")
            empty.write_bytes(b"")
            os.symlink(computed, symlink)

            code_ok, rep_ok = verify_images(
                [concept, computed, prog, prog_comp],
                dual_pair=True,
                min_width=800,
                max_bytes=1024,
            )
            self.assertEqual(code_ok, ExitCode.OK)
            self.assertEqual(rep_ok.metrics["dual_pairs"], 2)

            code_unpaired, rep_unpaired = verify_images([concept], dual_pair=True)
            self.assertEqual(code_unpaired, ExitCode.FAIL)
            self.assertTrue(any(f.rule_id == "HF-ILLUS-DUAL-PAIR" for f in rep_unpaired.findings))

            code_bad, rep_bad = verify_images([corrupt, empty, symlink])
            self.assertEqual(code_bad, ExitCode.FAIL)
            self.assertEqual(len(rep_bad.findings), 3)

            code_small, _ = verify_images([concept], min_width=1000)
            self.assertEqual(code_small, ExitCode.FAIL)

            code_big, _ = verify_images([computed], max_bytes=10)
            self.assertEqual(code_big, ExitCode.FAIL)

    def test_cli_json_dispatch_both_positions(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            _write_manifest(root)
            (root / "note.md").write_text("# Hello\n", encoding="utf-8")

            buf1 = io.StringIO()
            with redirect_stdout(buf1), redirect_stderr(io.StringIO()):
                rc1 = cli.main(
                    ["--json", "publish", "--target", "local", "--dest", str(root), "--dry-run"]
                )
            self.assertEqual(rc1, ExitCode.OK)
            self.assertTrue(json.loads(buf1.getvalue())["ok"])

            buf2 = io.StringIO()
            with redirect_stdout(buf2), redirect_stderr(io.StringIO()):
                rc2 = cli.main(
                    ["publish", "--target", "local", "--dest", str(root), "--dry-run", "--json"]
                )
            self.assertEqual(rc2, ExitCode.OK)
            self.assertTrue(json.loads(buf2.getvalue())["ok"])


if __name__ == "__main__":
    unittest.main()
