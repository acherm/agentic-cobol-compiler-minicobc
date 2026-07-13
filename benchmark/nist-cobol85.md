# NIST / COBOL85 Differential Harness

This workspace now includes a first-pass runner for testing `minicobc` against a local extracted `cobol85` tree from the GnuCOBOL test infrastructure.

The goal is not to run the upstream suite unchanged. The goal is to reuse parts of that corpus as a differential harness:

- compile the same source with GnuCOBOL and `minicobc`
- run both produced binaries
- compare observable stdout

That fits `minicobc` much better than trying to claim full COBOL85 conformance.

## What this runner does

- builds `minicobc`
- selects cases either from an explicit JSON manifest or by recursive discovery
- optionally skips obvious non-subset cases before compile
- builds a GnuCOBOL reference executable
- translates the same source with `minicobc`, builds the generated C with `gcc`, and runs it
- writes:
  - `build/nist-cobol85/results.json`
  - `build/nist-cobol85/report.md`

There is also a preparation step that turns the original `newcob.val` archive into:

- extracted module trees like `NC/`, `SM/`, `IC/`, `IF/`
- normalized `copybooks/` for `minicobc`
- a generated manifest at `benchmark/nist-cobol85-cases.json`

## What this runner does not do

- it does not execute the upstream `tests/cobol85/Makefile`
- it does not attempt the full NIST suite
- it does not model multi-module program groups unless you provide them explicitly in a manifest
- it does not implement a full fixed-format to free-format converter

The default discovery path is intentionally conservative.

## Default discovery mode

Without a manifest, the runner recursively scans the local suite under:

- `NC`
- `SM`

for files with extensions:

- `.cob`
- `.cbl`
- `.cobol`

and then skips obvious cases containing broad unsupported areas such as:

- file I/O verbs like `OPEN`, `READ`, `WRITE`
- `SORT` / `MERGE`
- `REPORT SECTION`
- `DECLARATIVES`
- debugging hooks

That keeps the first pass focused on the most plausible reusable subset.

## Commands

Prepare the real corpus from a local extracted `cobol85` directory that already contains `newcob.val`:

```bash
./scripts/prepare-nist-cobol85.sh \
  --suite-dir /path/to/cobol85 \
  --manifest-out benchmark/nist-cobol85-cases.json \
  --clean
```

Then run the differential probe on the generated manifest:

```bash
./scripts/test-nist-cobol85.sh \
  --suite-dir /path/to/cobol85 \
  --manifest benchmark/nist-cobol85-cases.json
```

Discover conservative starter cases from a local extracted tree:

```bash
./scripts/test-nist-cobol85.sh --suite-dir /path/to/cobol85
```

Limit the first run to a small sample:

```bash
./scripts/test-nist-cobol85.sh --suite-dir /path/to/cobol85 --max-cases 20
```

Turn off the pre-scan and let compile failures speak for themselves:

```bash
./scripts/test-nist-cobol85.sh --suite-dir /path/to/cobol85 --no-unsupported-scan
```

## Explicit manifest mode

For multi-file `CALL` tests or hand-curated runnable cases, provide a JSON manifest.

Example structure:

```json
{
  "cases": [
    {
      "id": "nc/example",
      "source": "NC/MAINTEST.CBL",
      "support_sources": ["NC/HELPER.CBL"],
      "args": [],
      "stdin": "",
      "free_form": false,
      "gnucobol_flags": [],
      "gcc_flags": [],
      "allow_unsupported": false
    }
  ]
}
```

Fields:

- `source`: main runnable source relative to the local suite root
- `support_sources`: additional COBOL source files linked into the same executable
- `args`: argv passed to both built binaries
- `stdin`: stdin text passed to both built binaries
- `free_form`: adds `-free` to the GnuCOBOL reference compile
- `gnucobol_flags`: extra `cobc` flags
- `gcc_flags`: extra `gcc` flags for the generated C link
- `allow_unsupported`: bypass the conservative pre-scan for that case

Run with a manifest:

```bash
./scripts/test-nist-cobol85.sh \
  --suite-dir /path/to/cobol85 \
  --manifest /path/to/nist-cases.json
```

## Current real-corpus shape in this workspace

Using the checked-out `OCamlPro/gnucobol` `gitside-gnucobol-3.x` tree plus the downloaded `newcob.val.tar.gz`, the preparation step currently emits:

- `95` `NC` top-level programs
- `13` `SM` top-level programs
- `25` `IC` top-level programs
- `45` `IF` top-level programs
- `22` `SUBRTN` helpers
- `4` `SUBPRG` helpers
- `51` copybooks

The first full probe is intentionally harsh but informative:

- most extracted top-level tests are skipped early because they depend on file-I/O/report machinery that `minicobc` does not implement
- a small residue of fixed-format cases now reaches `minicobc` after normalization and exposes genuine front-end gaps such as unsupported `GO TO`, unsupported intrinsic functions, and COPY-handling issues

That means the useful immediate value of the NIST corpus is:

- a real external source corpus instead of hand-written toy cases
- a reproducible way to measure which parts are outside the subset
- a focused queue of concrete survivors that can be promoted into true pass/run benchmarks as compiler support grows

## Interpreting results

Typical non-pass statuses are:

- `skipped_unsupported_scan`: obvious non-subset case filtered before compile
- `reference_compile_failed`: GnuCOBOL did not build the selected case as provided
- `minicobc_translate_failed`: `minicobc` rejected the source
- `missing_entrypoint`: translation succeeded but the emitted top-level C had no `main`
- `minicobc_gcc_failed`: generated C did not link
- `stdout_mismatch`: both binaries ran but behaved differently

This is useful because it separates:

- cases outside the current subset
- harness selection mistakes
- real compiler regressions
