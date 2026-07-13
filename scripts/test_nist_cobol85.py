#!/usr/bin/env python3
import argparse
import json
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT_DIR = ROOT / "build" / "nist-cobol85"
DEFAULT_DISCOVERY_SUITES = ("NC", "SM")
DEFAULT_EXTENSIONS = (".cob", ".cbl", ".cobol")

UNSUPPORTED_SCAN_RULES = (
    (re.compile(r"\bOPEN\b", re.IGNORECASE), "file I/O verb OPEN"),
    (re.compile(r"\bREAD\b", re.IGNORECASE), "file I/O verb READ"),
    (re.compile(r"\bWRITE\b", re.IGNORECASE), "file I/O verb WRITE"),
    (re.compile(r"\bREWRITE\b", re.IGNORECASE), "file I/O verb REWRITE"),
    (re.compile(r"\bDELETE\b", re.IGNORECASE), "file I/O verb DELETE"),
    (re.compile(r"\bSTART\b", re.IGNORECASE), "file I/O verb START"),
    (re.compile(r"\bUNLOCK\b", re.IGNORECASE), "file I/O verb UNLOCK"),
    (re.compile(r"\bSORT\b", re.IGNORECASE), "SORT statement"),
    (re.compile(r"\bMERGE\b", re.IGNORECASE), "MERGE statement"),
    (re.compile(r"\bREPORT\s+SECTION\b", re.IGNORECASE), "REPORT SECTION"),
    (re.compile(r"\bDECLARATIVES\b", re.IGNORECASE), "DECLARATIVES"),
    (re.compile(r"\bDEBUGGING\s+MODE\b", re.IGNORECASE), "DEBUGGING MODE"),
    (re.compile(r"\bUSE\s+FOR\s+DEBUGGING\b", re.IGNORECASE), "debug hooks"),
    (
        re.compile(r"\bCOMMUNICATION\s+SECTION\b", re.IGNORECASE),
        "COMMUNICATION SECTION",
    ),
    (re.compile(r"\bGENERATE\b", re.IGNORECASE), "REPORT WRITER GENERATE"),
    (re.compile(r"\bINITIATE\b", re.IGNORECASE), "REPORT WRITER INITIATE"),
    (re.compile(r"\bTERMINATE\b", re.IGNORECASE), "REPORT WRITER TERMINATE"),
)

MAIN_PATTERN = re.compile(r"\bint\s+main\s*\(")


def run_command(cmd, *, cwd=ROOT, stdin_text=None):
    started = time.perf_counter()
    completed = subprocess.run(
        cmd,
        cwd=cwd,
        input=stdin_text,
        text=True,
        capture_output=True,
        check=False,
    )
    elapsed_ms = (time.perf_counter() - started) * 1000.0
    return completed, elapsed_ms


def command_string(cmd):
    return " ".join(shlex.quote(part) for part in cmd)


def read_text(path):
    return path.read_text(encoding="utf-8", errors="replace")


def ensure_dirs(out_dir):
    for rel in ("bin", "generated", "reference", "preprocessed"):
        (out_dir / rel).mkdir(parents=True, exist_ok=True)


def load_manifest(path):
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("cases"), list):
        return data["cases"]
    raise ValueError("manifest must be a JSON list or an object with a cases array")


def discover_cases(suite_dir, suites, extensions):
    cases = []
    extensions = {item.lower() for item in extensions}
    for suite_name in suites:
        suite_path = suite_dir / suite_name
        if not suite_path.is_dir():
            continue
        for path in sorted(suite_path.rglob("*")):
            if not path.is_file():
                continue
            if path.suffix.lower() not in extensions:
                continue
            rel = path.relative_to(suite_dir).as_posix()
            cases.append(
                {
                    "id": rel.replace("/", "__"),
                    "source": rel,
                    "support_sources": [],
                    "args": [],
                    "stdin": "",
                    "free_form": False,
                    "origin": "discovered",
                }
            )
    return cases


def normalise_case(case):
    source = case.get("source")
    if not source:
        raise ValueError("case is missing source")
    rel_source = Path(source).as_posix()
    case_id = case.get("id") or rel_source.replace("/", "__")
    return {
        "id": case_id,
        "source": rel_source,
        "support_sources": [Path(item).as_posix() for item in case.get("support_sources", [])],
        "args": list(case.get("args", [])),
        "stdin": case.get("stdin", ""),
        "free_form": bool(case.get("free_form", False)),
        "gnucobol_flags": list(case.get("gnucobol_flags", [])),
        "gcc_flags": list(case.get("gcc_flags", [])),
        "allow_unsupported": bool(case.get("allow_unsupported", False)),
        "origin": case.get("origin", "manifest"),
    }


def validate_case_paths(case, suite_dir):
    missing = []
    for rel_path in [case["source"], *case["support_sources"]]:
        if not (suite_dir / rel_path).is_file():
            missing.append(rel_path)
    return missing


def scan_unsupported(case, suite_dir):
    if case["allow_unsupported"]:
        return None
    for rel_path in [case["source"], *case["support_sources"]]:
        text = read_text(suite_dir / rel_path)
        for pattern, label in UNSUPPORTED_SCAN_RULES:
            if pattern.search(text):
                return f"{label} in {rel_path}"
    return None


def build_minicobc(out_dir):
    binary = out_dir / "bin" / "minicobc"
    cmd = [
        "cobc",
        "-x",
        "-free",
        "-Wall",
        "src/minicobc.cob",
        "-o",
        str(binary),
    ]
    completed, elapsed_ms = run_command(cmd)
    if completed.returncode != 0:
        raise RuntimeError(
            "failed to build minicobc\n"
            f"command: {command_string(cmd)}\n"
            f"stderr:\n{completed.stderr}"
        )
    return binary, elapsed_ms


def generated_has_main(path):
    return bool(MAIN_PATTERN.search(read_text(path)))


def ensure_parent_dir(path):
    path.parent.mkdir(parents=True, exist_ok=True)


def canonicalize_fixed_text(text):
    output = []
    for raw_line in text.splitlines():
        padded = raw_line.ljust(80)
        indicator = padded[6:7]
        body = padded[7:72].rstrip()
        if indicator in ("*", "/"):
            continue
        if indicator == "-":
            body = body.lstrip()
        stripped = body.lstrip()
        if output and output[-1].strip().upper() == "DISPLAY" and stripped:
            output[-1] = f"{output[-1]} {stripped}"
            continue
        if stripped.startswith('"') and output and output[-1] and not output[-1].endswith("."):
            output[-1] = f"{output[-1]} {stripped}"
            continue
        output.append(body)
    return "\n".join(output).rstrip() + "\n"


def source_for_minicobc(rel_path, suite_dir, out_dir, free_form):
    source_path = suite_dir / rel_path
    if free_form:
        return source_path
    target = out_dir / "preprocessed" / rel_path
    if target.suffix.lower() not in (".cob", ".cbl", ".cobol", ".sub"):
        target = target.with_suffix(target.suffix + ".cob")
    ensure_parent_dir(target)
    copybooks_dir = suite_dir / "copybooks"
    pre_copybooks_dir = out_dir / "preprocessed" / "copybooks"
    if copybooks_dir.is_dir() and not pre_copybooks_dir.exists():
        shutil.copytree(copybooks_dir, pre_copybooks_dir)
    target.write_text(
        canonicalize_fixed_text(read_text(source_path)),
        encoding="utf-8",
    )
    return target


def translate_with_minicobc(case, suite_dir, minicobc_binary, out_dir):
    generated_paths = []
    source_paths = [case["source"], *case["support_sources"]]
    for index, rel_path in enumerate(source_paths):
        stem = case["id"]
        if index > 0:
            stem = f"{stem}__support{index}"
        generated_c = out_dir / "generated" / f"{stem}.c"
        ensure_parent_dir(generated_c)
        if generated_c.exists():
            generated_c.unlink()
        source_path = source_for_minicobc(
            rel_path, suite_dir, out_dir, case["free_form"]
        )
        cmd = [str(minicobc_binary), str(source_path), str(generated_c)]
        completed, elapsed_ms = run_command(cmd)
        if completed.returncode != 0:
            return {
                "ok": False,
                "phase": "translate",
                "case_source": rel_path,
                "command": command_string(cmd),
                "stdout": completed.stdout,
                "stderr": completed.stderr,
                "translate_ms": elapsed_ms,
            }
        generated_paths.append(generated_c)

    main_generated = generated_paths[0]
    if not generated_has_main(main_generated):
        return {
            "ok": False,
            "phase": "missing_main",
            "case_source": case["source"],
            "stderr": "translated top-level unit has no C main entrypoint",
        }

    binary = out_dir / "bin" / case["id"]
    ensure_parent_dir(binary)
    if binary.exists():
        binary.unlink()
    gcc_cmd = ["gcc", "-std=c11", *case["gcc_flags"], *map(str, generated_paths), "-o", str(binary)]
    gcc_cp, gcc_ms = run_command(gcc_cmd)
    if gcc_cp.returncode != 0:
        return {
            "ok": False,
            "phase": "gcc",
            "command": command_string(gcc_cmd),
            "stdout": gcc_cp.stdout,
            "stderr": gcc_cp.stderr,
            "generated": [str(path) for path in generated_paths],
            "gcc_ms": gcc_ms,
        }

    return {
        "ok": True,
        "binary": binary,
        "generated": generated_paths,
        "generated_main_has_entrypoint": True,
    }


def compile_reference(case, suite_dir, out_dir):
    binary = out_dir / "reference" / case["id"]
    ensure_parent_dir(binary)
    if binary.exists():
        binary.unlink()
    cmd = ["cobc", "-x"]
    if case["free_form"]:
        cmd.append("-free")
    cmd.extend(case["gnucobol_flags"])
    include_dirs = []
    for rel_path in [case["source"], *case["support_sources"]]:
        parent = (suite_dir / rel_path).parent
        if parent not in include_dirs:
            include_dirs.append(parent)
    for shared_name in ("copy", "copyalt"):
        shared_dir = suite_dir / shared_name
        if shared_dir.is_dir() and shared_dir not in include_dirs:
            include_dirs.append(shared_dir)
    if suite_dir not in include_dirs:
        include_dirs.append(suite_dir)
    for include_dir in include_dirs:
        cmd.extend(["-I", str(include_dir)])
    cmd.extend(str(suite_dir / rel_path) for rel_path in [case["source"], *case["support_sources"]])
    cmd.extend(["-o", str(binary)])
    completed, elapsed_ms = run_command(cmd)
    if completed.returncode != 0:
        return {
            "ok": False,
            "command": command_string(cmd),
            "stdout": completed.stdout,
            "stderr": completed.stderr,
            "build_ms": elapsed_ms,
        }
    return {"ok": True, "binary": binary, "build_ms": elapsed_ms}


def run_binary(binary, args, stdin_text):
    cmd = [str(binary), *args]
    completed, elapsed_ms = run_command(cmd, stdin_text=stdin_text)
    return {
        "command": command_string(cmd),
        "returncode": completed.returncode,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
        "run_ms": elapsed_ms,
    }


def execute_case(case, suite_dir, minicobc_binary, out_dir, unsupported_scan_enabled):
    result = {
        "id": case["id"],
        "source": case["source"],
        "support_sources": case["support_sources"],
        "args": case["args"],
        "origin": case["origin"],
    }

    missing = validate_case_paths(case, suite_dir)
    if missing:
        result.update({"status": "invalid_case", "reason": f"missing paths: {', '.join(missing)}"})
        return result

    if unsupported_scan_enabled:
        reason = scan_unsupported(case, suite_dir)
        if reason is not None:
            result.update({"status": "skipped_unsupported_scan", "reason": reason})
            return result

    reference = compile_reference(case, suite_dir, out_dir)
    if not reference["ok"]:
        result.update(
            {
                "status": "reference_compile_failed",
                "reason": reference["stderr"].strip() or "reference compile failed",
                "details": reference,
            }
        )
        return result

    generated = translate_with_minicobc(case, suite_dir, minicobc_binary, out_dir)
    if not generated["ok"]:
        if generated["phase"] == "missing_main":
            result.update({"status": "missing_entrypoint", "reason": generated["stderr"]})
        elif generated["phase"] == "translate":
            result.update(
                {
                    "status": "minicobc_translate_failed",
                    "reason": generated["stderr"].strip() or "minicobc translation failed",
                    "details": generated,
                }
            )
        else:
            result.update(
                {
                    "status": "minicobc_gcc_failed",
                    "reason": generated["stderr"].strip() or "generated C build failed",
                    "details": generated,
                }
            )
        return result

    reference_run = run_binary(reference["binary"], case["args"], case["stdin"])
    if reference_run["returncode"] != 0:
        result.update(
            {
                "status": "reference_run_failed",
                "reason": f"reference binary exited {reference_run['returncode']}",
                "details": reference_run,
            }
        )
        return result

    minicobc_run = run_binary(generated["binary"], case["args"], case["stdin"])
    if minicobc_run["returncode"] != 0:
        result.update(
            {
                "status": "minicobc_run_failed",
                "reason": f"minicobc binary exited {minicobc_run['returncode']}",
                "details": minicobc_run,
            }
        )
        return result

    if minicobc_run["stdout"] != reference_run["stdout"]:
        result.update(
            {
                "status": "stdout_mismatch",
                "reason": "minicobc and GnuCOBOL produced different stdout",
                "details": {
                    "minicobc_stdout": minicobc_run["stdout"],
                    "reference_stdout": reference_run["stdout"],
                },
            }
        )
        return result

    result.update(
        {
            "status": "pass",
            "reference_build_ms": reference["build_ms"],
            "reference_run_ms": reference_run["run_ms"],
            "minicobc_run_ms": minicobc_run["run_ms"],
        }
    )
    return result


def summarise(results):
    counts = {}
    for item in results:
        counts[item["status"]] = counts.get(item["status"], 0) + 1
    return {
        "total": len(results),
        "pass": counts.get("pass", 0),
        "counts": counts,
    }


def render_report(results, summary, args, minicobc_build_ms):
    lines = []
    lines.append("# NIST COBOL85 Differential Report")
    lines.append("")
    lines.append(f"- suite dir: `{args.suite_dir}`")
    if args.manifest:
        lines.append(f"- manifest: `{args.manifest}`")
    else:
        lines.append(f"- discovery suites: `{', '.join(args.suites)}`")
    lines.append(f"- unsupported-scan: `{'on' if not args.no_unsupported_scan else 'off'}`")
    lines.append(f"- minicobc build time: `{minicobc_build_ms:.2f} ms`")
    lines.append("")
    lines.append("## Summary")
    lines.append("")
    lines.append(f"- total: `{summary['total']}`")
    lines.append(f"- pass: `{summary['pass']}`")
    for status in sorted(summary["counts"]):
        if status == "pass":
            continue
        lines.append(f"- {status}: `{summary['counts'][status]}`")

    failures = [item for item in results if item["status"] != "pass"]
    if failures:
        lines.append("")
        lines.append("## Non-Pass Cases")
        lines.append("")
        lines.append("| status | case | reason |")
        lines.append("| --- | --- | --- |")
        for item in failures:
            reason = item.get("reason", "").replace("\n", " ").strip()
            lines.append(f"| {item['status']} | `{item['id']}` | {reason} |")

    passes = [item["id"] for item in results if item["status"] == "pass"]
    if passes:
        lines.append("")
        lines.append("## Passing Cases")
        lines.append("")
        for case_id in passes:
            lines.append(f"- `{case_id}`")

    return "\n".join(lines) + "\n"


def parse_args():
    parser = argparse.ArgumentParser(
        description="Run a first-pass differential MiniCOBC test against a local NIST/COBOL85 tree."
    )
    parser.add_argument(
        "--suite-dir",
        required=True,
        type=Path,
        help="Path to an extracted tests/cobol85 tree or compatible local mirror.",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        help="Optional JSON manifest listing explicit runnable cases.",
    )
    parser.add_argument(
        "--suite",
        dest="suites",
        action="append",
        default=[],
        help="Suite directory to discover when no manifest is supplied. Default: NC and SM.",
    )
    parser.add_argument(
        "--extension",
        dest="extensions",
        action="append",
        default=[],
        help="Case-insensitive source extension to discover. Default: .cob, .cbl, .cobol.",
    )
    parser.add_argument(
        "--max-cases",
        type=int,
        default=0,
        help="Limit the number of selected cases after manifest/discovery expansion.",
    )
    parser.add_argument(
        "--no-unsupported-scan",
        action="store_true",
        help="Do not skip obvious file-I/O/report/debug cases before compile.",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=DEFAULT_OUT_DIR,
        help="Output directory for generated artifacts and reports.",
    )
    return parser.parse_args()


def main():
    args = parse_args()
    suite_dir = args.suite_dir.resolve()
    out_dir = args.out_dir.resolve()
    ensure_dirs(out_dir)

    if args.manifest:
        raw_cases = load_manifest(args.manifest.resolve())
    else:
        suites = args.suites or list(DEFAULT_DISCOVERY_SUITES)
        extensions = args.extensions or list(DEFAULT_EXTENSIONS)
        raw_cases = discover_cases(suite_dir, suites, extensions)
        args.suites = suites

    cases = [normalise_case(case) for case in raw_cases]
    if args.max_cases > 0:
        cases = cases[: args.max_cases]

    if not cases:
        print("no cases selected", file=sys.stderr)
        return 1

    minicobc_binary, minicobc_build_ms = build_minicobc(out_dir)
    results = [
        execute_case(
            case,
            suite_dir,
            minicobc_binary,
            out_dir,
            unsupported_scan_enabled=not args.no_unsupported_scan,
        )
        for case in cases
    ]
    summary = summarise(results)
    payload = {
        "suite_dir": str(suite_dir),
        "manifest": str(args.manifest.resolve()) if args.manifest else None,
        "selected_cases": len(cases),
        "minicobc_build_ms": minicobc_build_ms,
        "summary": summary,
        "results": results,
    }
    results_path = out_dir / "results.json"
    report_path = out_dir / "report.md"
    results_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    report_path.write_text(
        render_report(results, summary, args, minicobc_build_ms),
        encoding="utf-8",
    )

    print(f"wrote {results_path}")
    print(f"wrote {report_path}")
    print(f"pass {summary['pass']}/{summary['total']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
