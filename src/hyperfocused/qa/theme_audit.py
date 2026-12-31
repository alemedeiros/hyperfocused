"""`hyperfocused audit-theme` — WCAG 2.2, APCA-W3, callout, and Galliussi spacing auditor."""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from collections.abc import Sequence
from importlib import resources
from pathlib import Path
from typing import Any

from hyperfocused.manifest import find_manifest, load_manifest
from hyperfocused.models import AuditReport, CalloutSpec, ExitCode, Finding, Severity
from hyperfocused.presets.schema import Preset, PresetError, list_presets, load_preset
from hyperfocused.qa.wcag import apca_lc, galliussi_ok, parse_hex, wcag_ratio

_CALLOUT_TEXT_MIN_WCAG = 4.5
_CALLOUT_TEXT_MIN_APCA = 60.0
_CALLOUT_BORDER_MIN_WCAG = 3.0
_CALLOUT_BORDER_MIN_APCA = 30.0


def add_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "audit-theme",
        help="Audit preset palettes, contrast rules, callouts, and typography spacing.",
    )
    parser.add_argument(
        "slugs",
        nargs="*",
        help="Preset slugs to audit (default: all built-in presets plus project overrides).",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Treat warnings as failures.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Emit machine-readable JSON output.",
    )
    parser.add_argument(
        "--manifest",
        default=argparse.SUPPRESS,
        help="Path to hyperfocused.toml manifest.",
    )


def _resolve_color(token: str, palette: dict[str, str]) -> str:
    raw = token.strip()
    if raw in palette:
        return palette[raw]
    parse_hex(raw)
    return raw


def _load_alerts_toml() -> list[CalloutSpec]:
    alerts_res = resources.files("hyperfocused.presets").joinpath("alerts.toml")
    data = tomllib.loads(alerts_res.read_text(encoding="utf-8"))
    raw_callouts = data.get("callout", [])
    if not isinstance(raw_callouts, list):
        raise PresetError("alerts.toml [[callout]] must be an array of tables")
    return [
        CalloutSpec(
            kind=str(item["kind"]).upper(),
            label=str(item.get("label", "")),
            fg=str(item.get("fg", "#111111")),
            bg=str(item.get("bg", "#f5f5f5")),
            border=str(item.get("border", "#666666")),
            icon=str(item.get("icon", "info")),
            title_match=str(item.get("title_match", "")),
            block_role=str(item.get("block_role", "")),
            safety_triangle=bool(item.get("safety_triangle", False)),
            sticky=bool(item.get("sticky", False)),
            border_width_pt=float(item.get("border_width_pt", 1.0)),
            badge_fg=str(item.get("badge_fg", "")),
            badge_bg=str(item.get("badge_bg", "")),
        )
        for item in raw_callouts
    ]


def _audit_pair(
    *,
    scope: str,
    label: str,
    fg_hex: str,
    bg_hex: str,
    min_wcag: float,
    min_apca: float,
    is_non_text: bool,
    findings: list[Finding],
) -> dict[str, Any]:
    ratio = wcag_ratio(fg_hex, bg_hex)
    lc = apca_lc(fg_hex, bg_hex)
    abs_lc = abs(lc)
    passed = True

    if ratio + 1e-9 < min_wcag:
        passed = False
        findings.append(
            Finding(
                rule_id="HF-THEME-WCAG",
                severity=Severity.ERROR,
                message=(
                    f"{scope} [{label}] WCAG {ratio:.2f}:1 < {min_wcag:.2f}:1 "
                    f"({fg_hex} on {bg_hex})"
                ),
                path=scope,
                context=label,
            )
        )
    if abs_lc + 1e-9 < min_apca:
        passed = False
        findings.append(
            Finding(
                rule_id="HF-THEME-APCA",
                severity=Severity.ERROR,
                message=(
                    f"{scope} [{label}] APCA |Lc|={abs_lc:.1f} < {min_apca:.1f} "
                    f"(Lc={lc:.1f}, {fg_hex} on {bg_hex})"
                ),
                path=scope,
                context=label,
            )
        )

    return {
        "label": label,
        "fg": fg_hex,
        "bg": bg_hex,
        "wcag": round(ratio, 3),
        "apca_lc": round(lc, 2),
        "min_wcag": min_wcag,
        "min_apca": min_apca,
        "is_non_text": is_non_text,
        "ok": passed,
    }


def _audit_callout(scope: str, callout: CalloutSpec, findings: list[Finding]) -> dict[str, Any]:
    results: list[dict[str, Any]] = []
    kind = callout.kind
    try:
        fg_hex = _resolve_color(callout.fg, {})
        bg_hex = _resolve_color(callout.bg, {})
        border_hex = _resolve_color(callout.border, {})
    except ValueError as exc:
        findings.append(
            Finding(
                rule_id="HF-THEME-COLOR",
                severity=Severity.ERROR,
                message=f"{scope} callout {kind}: {exc}",
                path=scope,
                context=kind,
            )
        )
        return {"kind": kind, "pairs": results, "ok": False}

    results.append(
        _audit_pair(
            scope=scope,
            label=f"callout:{kind} fg/bg",
            fg_hex=fg_hex,
            bg_hex=bg_hex,
            min_wcag=_CALLOUT_TEXT_MIN_WCAG,
            min_apca=_CALLOUT_TEXT_MIN_APCA,
            is_non_text=False,
            findings=findings,
        )
    )
    results.append(
        _audit_pair(
            scope=scope,
            label=f"callout:{kind} border/bg",
            fg_hex=border_hex,
            bg_hex=bg_hex,
            min_wcag=_CALLOUT_BORDER_MIN_WCAG,
            min_apca=_CALLOUT_BORDER_MIN_APCA,
            is_non_text=True,
            findings=findings,
        )
    )
    if callout.badge_fg or callout.badge_bg:
        if not (callout.badge_fg and callout.badge_bg):
            findings.append(
                Finding(
                    rule_id="HF-THEME-COLOR",
                    severity=Severity.ERROR,
                    message=f"{scope} callout {kind}: badge_fg and badge_bg must both be set",
                    path=scope,
                    context=kind,
                )
            )
        else:
            try:
                bfg = _resolve_color(callout.badge_fg, {})
                bbg = _resolve_color(callout.badge_bg, {})
            except ValueError as exc:
                findings.append(
                    Finding(
                        rule_id="HF-THEME-COLOR",
                        severity=Severity.ERROR,
                        message=f"{scope} callout {kind} badge: {exc}",
                        path=scope,
                        context=kind,
                    )
                )
            else:
                results.append(
                    _audit_pair(
                        scope=scope,
                        label=f"callout:{kind} badge_fg/badge_bg",
                        fg_hex=bfg,
                        bg_hex=bbg,
                        min_wcag=_CALLOUT_TEXT_MIN_WCAG,
                        min_apca=_CALLOUT_TEXT_MIN_APCA,
                        is_non_text=False,
                        findings=findings,
                    )
                )

    return {"kind": kind, "pairs": results, "ok": all(p["ok"] for p in results)}


def _audit_preset(preset: Preset, findings: list[Finding]) -> dict[str, Any]:
    scope = f"preset:{preset.slug}"
    pair_results: list[dict[str, Any]] = []

    for rule in preset.contrast:
        label = rule.label or f"{rule.fg}/{rule.bg}"
        try:
            fg_hex = _resolve_color(rule.fg, preset.palette)
            bg_hex = _resolve_color(rule.bg, preset.palette)
        except ValueError as exc:
            findings.append(
                Finding(
                    rule_id="HF-THEME-COLOR",
                    severity=Severity.ERROR,
                    message=f"{scope} [{label}]: {exc}",
                    path=scope,
                    context=label,
                )
            )
            continue
        pair_results.append(
            _audit_pair(
                scope=scope,
                label=label,
                fg_hex=fg_hex,
                bg_hex=bg_hex,
                min_wcag=rule.min_wcag,
                min_apca=rule.min_apca,
                is_non_text=rule.is_non_text,
                findings=findings,
            )
        )

    callout_results = [_audit_callout(scope, c, findings) for c in preset.callouts]

    letter_em = preset.typography.letter_em
    word_em = preset.typography.word_em
    spacing_ok = galliussi_ok(letter_em, word_em)
    if not spacing_ok:
        findings.append(
            Finding(
                rule_id="HF-THEME-GALLIUSSI",
                severity=Severity.ERROR,
                message=(
                    f"{scope} fails Galliussi spacing ratio: "
                    f"word_em={word_em:.3f} < 3.5 * letter_em={letter_em:.3f} "
                    f"({3.5 * letter_em:.3f})"
                ),
                path=scope,
                context="typography",
            )
        )

    return {
        "slug": preset.slug,
        "contrast": pair_results,
        "callouts": callout_results,
        "galliussi": {
            "letter_em": letter_em,
            "word_em": word_em,
            "ratio": round(word_em / letter_em, 3) if letter_em > 0 else None,
            "ok": spacing_ok,
        },
        "ok": (
            spacing_ok
            and all(p["ok"] for p in pair_results)
            and all(c["ok"] for c in callout_results)
        ),
    }


def audit_themes(
    slugs: Sequence[str] = (),
    *,
    profiles_dir: Path | None = None,
    extra_callouts: Sequence[CalloutSpec] = (),
    include_alerts: bool = True,
    strict: bool = False,
) -> AuditReport:
    """Audit requested presets (default: all), alerts.toml, and optional custom callouts."""
    findings: list[Finding] = []
    target_slugs = list(slugs) if slugs else list_presets(profiles_dir=profiles_dir)

    preset_reports: list[dict[str, Any]] = []
    for slug in target_slugs:
        try:
            preset = load_preset(slug, profiles_dir=profiles_dir)
        except PresetError as exc:
            findings.append(
                Finding(
                    rule_id="HF-THEME-LOAD",
                    severity=Severity.ERROR,
                    message=f"Failed to load preset {slug!r}: {exc}",
                    path=f"preset:{slug}",
                )
            )
            continue
        preset_reports.append(_audit_preset(preset, findings))

    alerts_reports: list[dict[str, Any]] = []
    if include_alerts:
        try:
            alerts = _load_alerts_toml()
        except (OSError, tomllib.TOMLDecodeError, PresetError) as exc:
            findings.append(
                Finding(
                    rule_id="HF-THEME-LOAD",
                    severity=Severity.ERROR,
                    message=f"Failed to load alerts.toml: {exc}",
                    path="alerts.toml",
                )
            )
        else:
            alerts_reports = [_audit_callout("alerts.toml", c, findings) for c in alerts]

    custom_reports = [_audit_callout("manifest:callouts", c, findings) for c in extra_callouts]

    has_error = any(f.severity == Severity.ERROR for f in findings)
    has_warning = any(f.severity == Severity.WARNING for f in findings)
    ok = not has_error and (not strict or not has_warning)

    return AuditReport(
        tool="audit-theme",
        ok=ok,
        findings=findings,
        metrics={
            "presets_checked": len(preset_reports),
            "alerts_checked": len(alerts_reports),
            "custom_callouts_checked": len(custom_reports),
            "presets": preset_reports,
            "alerts": alerts_reports,
            "custom_callouts": custom_reports,
        },
    )


def run(args: argparse.Namespace) -> int:
    manifest_arg = getattr(args, "manifest", None)
    manifest_path = Path(manifest_arg) if manifest_arg else find_manifest(Path.cwd())
    profiles_dir: Path | None = None
    extra_callouts: list[CalloutSpec] = []

    if manifest_path is not None and manifest_path.is_file():
        manifest = load_manifest(manifest_path)
        candidate = manifest.root_dir / manifest.profiles_dir
        if candidate.is_dir():
            profiles_dir = candidate
        extra_callouts = list(manifest.callouts)

    report = audit_themes(
        getattr(args, "slugs", ()),
        profiles_dir=profiles_dir,
        extra_callouts=extra_callouts,
        include_alerts=True,
        strict=bool(getattr(args, "strict", False)),
    )

    if getattr(args, "json", False):
        print(json.dumps(report.to_dict(), indent=2))
    else:
        status = "OK" if report.ok else "FAIL"
        print(
            f"audit-theme: {status} "
            f"(presets={report.metrics['presets_checked']}, "
            f"alerts={report.metrics['alerts_checked']}, "
            f"custom_callouts={report.metrics['custom_callouts_checked']}, "
            f"findings={len(report.findings)})"
        )
        for finding in report.findings:
            sys.stderr.write(
                f"  [{finding.severity.value.upper()}] {finding.rule_id}: {finding.message}\n"
            )

    return int(ExitCode.OK if report.ok else ExitCode.FAIL)
