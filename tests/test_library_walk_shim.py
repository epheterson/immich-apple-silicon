"""Immich 4.0's library scan on macOS: @immich/walkrs walkOrdered() cannot open
subfolders there, and Immich trashes every file the scan misses."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

SHIM = Path(__file__).parent.parent / "immich_accelerator" / "hooks" / "library_walk_shim.js"

# walk() reports unordered batches; walkOrdered() is the broken one.
FAKE = """
export class Matcher {}
export async function* walk(options) {
  yield { files: options.files.slice(0, 2), errors: [] };
  yield { files: options.files.slice(1), errors: options.errors ?? [] };
}
export function walkOrdered() { throw new Error('the real walkOrdered ran'); }
"""

APP = """
import { readFileSync } from 'node:fs';
import { Matcher, walk, walkOrdered } from '@immich/walkrs';
const out = { matcher: typeof Matcher, walk: typeof walk, files: [], modified: [], errors: [], batches: 0 };
try {
  for await (const b of walkOrdered(JSON.parse(readFileSync(0, 'utf8')))) {
    out.batches++;
    for (const k of ['files', 'modified', 'errors']) out[k].push(...b[k]);
  }
} catch (error) {
  out.thrown = error.message;
  out.name = error.name;
}
console.log('RESULT' + JSON.stringify(out));
"""


def _walk(
    tmp_path: Path, files: list[Path], errors: list | None = None, paths: list | None = None
) -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node not installed")
    probe = "process.exit(typeof require('module').registerHooks === 'function' ? 0 : 1)"
    if subprocess.run([node, "-e", probe]).returncode != 0:
        pytest.skip("this node has no module.registerHooks")
    app = tmp_path / "app"
    pkg = app / "node_modules" / "@immich" / "walkrs"
    pkg.mkdir(parents=True)
    (pkg / "package.json").write_text(
        '{"name": "@immich/walkrs", "type": "module", "exports": "./index.js"}'
    )
    (pkg / "index.js").write_text(FAKE)
    (app / "package.json").write_text('{"type": "module"}')
    (app / "app.js").write_text(APP)
    proc = subprocess.run(
        [node, "--require", str(SHIM), "app.js"], input=json.dumps({
            "paths": [str(tmp_path)] if paths is None else paths,
            "files": [str(f) for f in files],
            "errors": errors,
        }),
        capture_output=True, text=True, timeout=60, cwd=app,
    )
    line = [x for x in proc.stdout.splitlines() if x.startswith("RESULT")]
    assert line, f"app produced no result:\n{proc.stdout}\n{proc.stderr}"
    return json.loads(line[0][len("RESULT"):])


def test_walk_ordered_is_rebuilt_from_walk(tmp_path):
    """Each file once, in UTF-8 byte order (an emoji sorts after U+FF5E, which
    JavaScript's own string order gets wrong), with its modified time."""
    names = ["b.jpg", "a/2.jpg", "a-b/1.jpg", "\U0001f600.jpg", "\uff5e.jpg"]
    files = [tmp_path / "lib" / n for n in names]
    for f in files:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"")
    out = _walk(tmp_path, files)
    assert out["files"] == sorted((str(f) for f in files), key=lambda p: p.encode())
    assert len(out["modified"]) == len(files)
    for path, ms in zip(out["files"], out["modified"]):
        assert abs(ms - Path(path).stat().st_mtime_ns / 1e6) <= 1
    assert out["errors"] == [] and "thrown" not in out
    assert out["matcher"] == out["walk"] == "function"


def test_large_libraries_come_in_batches(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    files = [lib / f"{i}.jpg" for i in range(2500)]
    for f in files:
        f.write_bytes(b"")
    out = _walk(tmp_path, files)
    assert len(out["files"]) == 2500
    assert out["batches"] == 3


def test_file_gone_before_stat_is_reported_not_fatal(tmp_path):
    here = tmp_path / "here.jpg"
    here.write_bytes(b"")
    out = _walk(tmp_path, [here, tmp_path / "gone.jpg"])
    assert out["files"] == [str(here)]
    assert [e["path"] for e in out["errors"]] == [str(tmp_path / "gone.jpg")]
    assert "thrown" not in out


@pytest.mark.parametrize(
    "errors, paths, says",
    [
        ([{"message": "/lib/x: Permission denied"}], None, "/lib/x: Permission denied"),
        (None, [], "no import folder"),
    ],
)
def test_scan_stops_rather_than_hide_what_it_cannot_read(tmp_path, errors, paths, says):
    """Immich trashes whatever the list lacks, so no list may be handed over."""
    here = tmp_path / "here.jpg"
    here.write_bytes(b"")
    out = _walk(tmp_path, [here], errors=errors, paths=paths)
    assert says in out["thrown"]
    assert out["name"] == "UnrecoverableError"  # or the retry shim never gives up
    assert out["files"] == [] and out["batches"] == 0


def test_a_stat_failure_that_is_not_absence_stops_the_scan(tmp_path):
    out = _walk(tmp_path, [tmp_path / ("x" * 300)])  # ENAMETOOLONG
    assert "stopped" in out["thrown"]
    assert out["files"] == []


def test_worker_preloads_the_shim():
    from immich_accelerator.__main__ import _preload_worker_shims

    env: dict = {}
    _preload_worker_shims(env)
    assert str(SHIM) in env["NODE_OPTIONS"]
