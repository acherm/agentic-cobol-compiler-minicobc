#!/usr/bin/env python3
import argparse
import json
import shutil
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MODULES = ("NC", "SM", "IC", "IF")


def parse_args():
    parser = argparse.ArgumentParser(
        description="Extract selected NIST COBOL85 modules from newcob.val and emit a runnable manifest."
    )
    parser.add_argument(
        "--suite-dir",
        required=True,
        type=Path,
        help="Path to the cobol85 directory containing newcob.val.",
    )
    parser.add_argument(
        "--module",
        dest="modules",
        action="append",
        default=[],
        help="Two-letter module prefix to extract into the runnable manifest. Default: NC, SM, IC, IF.",
    )
    parser.add_argument(
        "--manifest-out",
        type=Path,
        default=ROOT / "benchmark" / "nist-cobol85-cases.json",
        help="Path to write the generated manifest JSON.",
    )
    parser.add_argument(
        "--clean",
        action="store_true",
        help="Remove previously extracted selected-module directories before extraction.",
    )
    return parser.parse_args()


def header_parts(line):
    return [item.strip() for item in line.rstrip().split(",")]


def block_iter(path):
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        current_header = None
        current_lines = []
        for line in handle:
            if line.startswith("*HEADER,"):
                if current_header is not None:
                    yield current_header, current_lines
                current_header = header_parts(line)
                current_lines = []
                continue
            if current_header is None:
                continue
            if line.startswith("*END"):
                yield current_header, current_lines
                current_header = None
                current_lines = []
                continue
            current_lines.append(line)
        if current_header is not None:
            yield current_header, current_lines


def ensure_parent(path):
    path.parent.mkdir(parents=True, exist_ok=True)


def write_text(path, text):
    ensure_parent(path)
    path.write_text(text, encoding="utf-8")


def block_text(lines):
    text = "".join(lines)
    if text and not text.endswith("\n"):
        text += "\n"
    return text


def canonicalize_fixed_text(text):
    output = []
    for raw_line in text.splitlines():
        padded = raw_line.ljust(80)
        indicator = padded[6:7]
        body = padded[7:72].rstrip()
        if indicator in ("*", "/"):
            continue
        if indicator == "D":
            body = body
        elif indicator == "-":
            body = body.lstrip()
        stripped = body.lstrip()
        if output and output[-1].strip().upper() == "DISPLAY" and stripped:
            output[-1] = f"{output[-1]} {stripped}"
            continue
        if stripped.startswith('"') and output and output[-1] and not output[-1].endswith("."):
            output[-1] = f"{output[-1]} {stripped}"
            continue
        if body:
            output.append(body)
        else:
            output.append("")
    return "\n".join(output).rstrip() + "\n"


def extract_copybook_targets(suite_dir, prog, text):
    targets = []
    normalized = canonicalize_fixed_text(text)
    if prog == "ALTL1":
        targets.append(suite_dir / "copyalt" / "ALTLB")
        write_text(suite_dir / "copybooks" / "ALTLB", normalized)
    else:
        targets.append(suite_dir / "copy" / prog)
        write_text(suite_dir / "copybooks" / prog, normalized)
    for target in targets:
        if target.exists():
            existing = target.read_text(encoding="utf-8", errors="replace")
            if existing == text:
                continue
        write_text(target, text)


def clean_selected_dirs(suite_dir, modules):
    for module in modules:
        target = suite_dir / module
        if target.exists():
            shutil.rmtree(target)


def main():
    args = parse_args()
    suite_dir = args.suite_dir.resolve()
    newcob_path = suite_dir / "newcob.val"
    if not newcob_path.is_file():
        print(f"missing {newcob_path}", file=sys.stderr)
        return 1

    modules = tuple(dict.fromkeys(args.modules or list(DEFAULT_MODULES)))
    selected = set(modules)

    if args.clean:
        clean_selected_dirs(suite_dir, selected)
        for extra in ("copy", "copyalt", "copybooks"):
            target = suite_dir / extra
            if target.exists():
                shutil.rmtree(target)

    helper_paths = {}
    helper_counts = {"SUBRTN": 0, "SUBPRG": 0}
    top_level_cases = {}
    stats = {
        "headers_seen": 0,
        "blocks_written": 0,
        "top_level_programs": 0,
        "copybooks": 0,
        "data_files": 0,
    }

    for header, lines in block_iter(newcob_path):
        stats["headers_seen"] += 1
        if len(header) < 3:
            continue

        kind = header[1]
        prog = header[2]
        subtype = header[3] if len(header) > 3 else ""
        subname = header[4] if len(header) > 4 else ""
        module = prog[:2]
        text = block_text(lines)

        if kind == "CLBRY":
            extract_copybook_targets(suite_dir, prog, text)
            stats["copybooks"] += 1
            continue

        if kind == "DATA*":
            if module in selected:
                write_text(suite_dir / module / f"{prog}.DAT", text)
                stats["data_files"] += 1
                stats["blocks_written"] += 1
            continue

        if kind != "COBOL":
            continue

        if subtype == "SUBRTN":
            if module in selected:
                rel = f"{module}/lib/{subname}.CBL"
                write_text(suite_dir / rel, text)
                helper_paths.setdefault(prog, []).append(rel)
                helper_counts["SUBRTN"] += 1
                stats["blocks_written"] += 1
            continue

        if subtype == "SUBPRG":
            if module in selected:
                rel = f"{module}/{subname}.SUB"
                write_text(suite_dir / rel, text)
                helper_paths.setdefault(prog, []).append(rel)
                helper_counts["SUBPRG"] += 1
                stats["blocks_written"] += 1
            continue

        if module not in selected or prog == "EXEC85":
            continue

        rel = f"{module}/{prog}.CBL"
        write_text(suite_dir / rel, text)
        top_level_cases[prog] = {
            "id": f"{module}/{prog}",
            "source": rel,
            "support_sources": [],
            "args": [],
            "stdin": "",
            "free_form": False,
            "origin": "prepared-from-newcob.val",
        }
        stats["top_level_programs"] += 1
        stats["blocks_written"] += 1

    for prog, helpers in helper_paths.items():
        if prog in top_level_cases:
            top_level_cases[prog]["support_sources"] = sorted(helpers)

    manifest = {
        "suite_dir_hint": str(suite_dir),
        "modules": list(modules),
        "cases": [
            top_level_cases[key]
            for key in sorted(top_level_cases)
        ],
    }
    manifest_out = args.manifest_out.resolve()
    ensure_parent(manifest_out)
    manifest_out.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    print(f"wrote {manifest_out}")
    print(
        "prepared "
        f"{stats['top_level_programs']} top-level programs, "
        f"{helper_counts['SUBRTN']} SUBRTN helpers, "
        f"{helper_counts['SUBPRG']} SUBPRG helpers, "
        f"{stats['copybooks']} copybooks"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
