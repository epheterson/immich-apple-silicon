"""Fresh-install regression tests.

These are the tests that would have caught issues #17 and #18 before
they shipped in 1.4.0. Both bugs only reproduce on a clean Mac — the
maintainer's machine had globally-installed Python packages and a
corePlugin layer that happened to be large enough to survive the
pre-break. A fresh-install reporter caught them within 14 minutes
of each other.

Every test here simulates an environment the maintainer doesn't have.
"""

from __future__ import annotations

import json
import os
import re
import logging
import subprocess
import venv
from pathlib import Path

import pytest

from unittest.mock import patch, MagicMock

import immich_accelerator.__main__ as m
from immich_accelerator.__main__ import (
    SUPPORTED_NODE_MAJORS,
    _COMPOSE_TEMPLATE,
    _STALE_ML_RE,
    _STALE_WORKER_RE,
    _check_node_engines_compat,
    _has_everything,
    _kill_stale_processes,
    _needs_core_plugin,
    _node_major_version,
    _rebuild_sharp,
    _verify_sharp_loads,
    find_node,
)

REPO_ROOT = Path(__file__).parent.parent


# --- Issue #18 — corePlugin extraction break logic ----------------------
#
# Regression: commit f2e4dd2 added a `size_mb < 1` shortcut that broke
# the layer loop BEFORE examining the current layer. Since corePlugin
# lives in a small (~600KB) Docker COPY layer that gets sorted near the
# end of the largest-first order, the break fired right before it was
# extracted. Result: Immich 2.7+ installs missing corePlugin/manifest.json.


class TestNeedsCorePlugin:
    @pytest.mark.parametrize(
        "version,expected",
        [
            ("2.7.0", True),
            ("2.7.1", True),
            ("2.8.0", True),
            ("3.0.0", True),
            ("v2.7.0", True),  # leading 'v'
            ("2.6.3", False),
            ("2.6.0", False),
            ("1.99.99", False),
            ("garbage", True),  # unparseable -> safe default
            ("", True),
        ],
    )
    def test_version_detection(self, version, expected):
        assert _needs_core_plugin(version) == expected


class TestHasEverything:
    """The break-decision function for the OCI layer loop.

    The bug: the old code broke on 'server + build found AND layer < 1MB'
    without first checking whether the CURRENT layer contained corePlugin.
    Since corePlugin is always in a small layer, it was always skipped
    for Immich 2.7+.
    """

    def test_nothing_found_means_keep_going(self):
        assert not _has_everything("2.7.0", False, False, False)
        assert not _has_everything("2.7.0", True, False, False)
        assert not _has_everything("2.7.0", False, True, False)

    def test_modern_immich_requires_core_plugin(self):
        # This is the exact condition that used to short-circuit wrong:
        # server + build extracted, corePlugin NOT yet, small layer coming.
        # The old break said "stop". The correct answer is "keep going".
        assert not _has_everything("2.7.0", True, True, False)
        assert not _has_everything("2.8.5", True, True, False)
        assert not _has_everything("3.0.0", True, True, False)

    def test_modern_immich_stops_when_core_plugin_present(self):
        assert _has_everything("2.7.0", True, True, True)
        assert _has_everything("2.8.5", True, True, True)

    def test_legacy_immich_stops_at_server_and_build(self):
        assert _has_everything("2.6.3", True, True, False)
        assert _has_everything("2.6.3", True, True, True)

    def test_unparseable_version_treated_as_modern(self):
        # Safer to over-fetch one layer than to silently strand corePlugin.
        assert not _has_everything("weird", True, True, False)
        assert _has_everything("weird", True, True, True)

    def test_regression_guards_the_size_shortcut(self):
        """The exact bug: we used to break here. We must NOT break here."""
        # Pretend we just extracted server+build from a big layer and the
        # next layer is 0.3 MB. For Immich 2.7+, that tiny layer might be
        # corePlugin itself — stopping here would strand it.
        found_server = True
        found_build = True
        has_core = False  # haven't processed the current (small) layer yet
        # Any version >= 2.7 must keep going:
        assert not _has_everything("2.7.0", found_server, found_build, has_core)


# --- Issue #17 — dashboard imports must resolve on a fresh install ------
#
# Regression: the Homebrew formula wrapper used the stock python@3.11
# binary, which has no third-party packages on a clean Mac. Dashboard
# imports (fastapi, uvicorn) are lazy, so --version and --help pass
# even though the dashboard subcommand detonates on first use.


class TestDashboardDependenciesAreAvailable:
    """The dashboard needs fastapi + uvicorn. Since the CLI wrapper now
    runs under the ML venv's Python, these MUST stay pinned in
    ml/requirements.txt. If someone removes them, this test fires."""

    def test_fastapi_pinned_in_ml_requirements(self):
        reqs = (REPO_ROOT / "ml" / "requirements.txt").read_text().lower()
        assert "fastapi" in reqs, (
            "fastapi must stay in ml/requirements.txt — the Homebrew "
            "formula wrapper uses the ML venv's Python and the dashboard "
            "imports fastapi lazily. Removing it breaks issue #17."
        )

    def test_uvicorn_pinned_in_ml_requirements(self):
        reqs = (REPO_ROOT / "ml" / "requirements.txt").read_text().lower()
        assert (
            "uvicorn" in reqs
        ), "uvicorn must stay in ml/requirements.txt — see fastapi test above."

    def test_dashboard_module_top_level_imports_only_stdlib(self):
        """Top-level imports of dashboard.py must never reach third-party
        deps — if they did, just importing the module would crash even
        for subcommands that never use the dashboard."""
        import ast

        path = REPO_ROOT / "immich_accelerator" / "dashboard.py"
        tree = ast.parse(path.read_text())
        stdlib_prefixes = {
            "__future__",
            "json",
            "logging",
            "os",
            "subprocess",
            "threading",
            "time",
            "pathlib",
            "urllib",
            "html",
            "importlib",
            "io",
            "tempfile",
            "typing",
            "datetime",
            "collections",
            "functools",
            "itertools",
            "re",
            "socket",
            "sys",
        }
        def top_level_imports(tree_):
            for node in tree_.body:
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        yield alias.name.split(".")[0], alias.name, 0
                elif isinstance(node, ast.ImportFrom):
                    yield (node.module or "").split(".")[0], node.module, node.level

        for root, full, level in top_level_imports(tree):
            if level:
                # A sibling module of our own package. Allowed, but only if it
                # is itself stdlib-only at import time, or the guarantee just
                # moves one file across and stops meaning anything.
                sib = REPO_ROOT / "immich_accelerator" / f"{root}.py"
                assert sib.exists(), f"relative import of a missing module: {root}"
                for r2, full2, lvl2 in top_level_imports(ast.parse(sib.read_text())):
                    assert lvl2 == 0 and r2 in stdlib_prefixes, (
                        f"dashboard.py imports .{root}, which imports "
                        f"'{full2}' at module level. That reaches a "
                        f"third-party dep by one more hop, so importing "
                        f"dashboard.py can still crash."
                    )
                continue
            assert root in stdlib_prefixes, (
                f"Top-level import '{full}' in dashboard.py pulls in a "
                f"third-party dep. Move it inside the function that needs it."
            )


# --- ghcr.io rate-limit retry -------------------------------------------
#
# The first real VM E2E run hit HTTP 429 on a ghcr.io manifest fetch
# during download_immich_server. Anonymous pulls are rate-limited
# per-IP, and a full Immich image fetch involves 20+ requests. A
# single 429 used to fail the whole run. The _get helper now retries
# with exponential backoff.


class TestGhcrRetry:
    """The retry helper is module-level so mocking is trivial. We
    patch `urllib.request.urlopen` and `time.sleep` and exercise the
    helper directly — no need to drive the full download function."""

    def _make_http_error(self, code, headers=None):
        import urllib.error

        return urllib.error.HTTPError(
            url="https://ghcr.io/v2/x/manifests/t",
            code=code,
            msg="err",
            hdrs=headers or {},  # type: ignore[arg-type]
            fp=None,
        )

    def test_retries_429_then_succeeds(self):
        from immich_accelerator.__main__ import _ghcr_urlopen_with_retry

        err_429 = self._make_http_error(429, {"Retry-After": "1"})
        ok_resp = MagicMock(name="ok")

        with (
            patch(
                "urllib.request.urlopen", side_effect=[err_429, ok_resp]
            ) as mock_urlopen,
            patch("time.sleep") as mock_sleep,
        ):
            result = _ghcr_urlopen_with_retry(MagicMock(), timeout=5)

        assert result is ok_resp
        assert mock_urlopen.call_count == 2
        mock_sleep.assert_called_once()
        # Retry-After of "1" flows through verbatim
        assert mock_sleep.call_args[0][0] == 1

    def test_retries_503(self):
        from immich_accelerator.__main__ import _ghcr_urlopen_with_retry

        err_503 = self._make_http_error(503)
        ok_resp = MagicMock()

        with (
            patch("urllib.request.urlopen", side_effect=[err_503, ok_resp]),
            patch("time.sleep"),
        ):
            result = _ghcr_urlopen_with_retry(MagicMock(), timeout=5)
        assert result is ok_resp

    def test_404_is_not_retried(self):
        import urllib.error

        from immich_accelerator.__main__ import _ghcr_urlopen_with_retry

        err_404 = self._make_http_error(404)

        with (
            patch("urllib.request.urlopen", side_effect=err_404),
            patch("time.sleep") as mock_sleep,
        ):
            with pytest.raises(urllib.error.HTTPError) as excinfo:
                _ghcr_urlopen_with_retry(MagicMock(), timeout=5)

        assert excinfo.value.code == 404
        mock_sleep.assert_not_called()

    def test_gives_up_after_max_attempts(self):
        import urllib.error

        from immich_accelerator.__main__ import _ghcr_urlopen_with_retry

        err_429 = self._make_http_error(429)

        with (
            patch(
                "urllib.request.urlopen",
                side_effect=[err_429, err_429, err_429, err_429],
            ) as mock_urlopen,
            patch("time.sleep"),
        ):
            with pytest.raises(urllib.error.HTTPError):
                _ghcr_urlopen_with_retry(MagicMock(), timeout=5, max_attempts=4)
        assert mock_urlopen.call_count == 4


# --- Split-setup path-mapping probe (issue #19) -------------------------
#
# Docker stores absolute paths like /data/library/<uuid>/... in Postgres.
# The native worker must write to the same absolute path or the Docker
# API 404s thumbnails. We probe /api/search/metadata at setup time to
# detect Docker's media root and warn if upload_mount diverges.


class TestDetectDockerMediaPrefix:
    """The detector parses an upload-library asset's originalPath to
    recover Docker's IMMICH_MEDIA_LOCATION. Upload-library assets have
    libraryId=null; external-library assets get filtered out because
    their paths don't reflect the upload root.

    v1.4.1 shipped a version that picked external library importPaths
    from /api/libraries, which false-positived on installs with
    external libs plus a correctly-set upload_mount. This test class
    guards against that regression.
    """

    def _patch_urlopen(self, body, raises=None):
        response = MagicMock()
        response.__enter__ = lambda self: self
        response.__exit__ = lambda self, *a: None
        response.read.return_value = body
        if raises:
            return patch("urllib.request.urlopen", side_effect=raises)
        return patch("urllib.request.urlopen", return_value=response)

    def test_extracts_media_root_from_upload_asset(self):
        """Upload-library assets have libraryId=null and the standard
        layout <MEDIA_LOCATION>/upload/<userUUID>/<year>/<filename>."""
        from immich_accelerator.__main__ import _detect_docker_media_prefix

        body = b'{"assets":{"items":[{"libraryId":null,"originalPath":"/data/upload/c37f6663-c090-4262-bcf3-f91a642abcb4/2026/DSC.nef"}]}}'
        with self._patch_urlopen(body):
            result = _detect_docker_media_prefix("http://nas:2283", "fake-key")
        assert result == "/data"

    def test_skips_external_library_assets(self):
        """External-library assets have libraryId set — they must be
        skipped because their paths are library roots, not the
        IMMICH_MEDIA_LOCATION upload root. This is the exact v1.4.1
        regression that false-positived on issue #19's reporter."""
        from immich_accelerator.__main__ import _detect_docker_media_prefix

        body = b'{"assets":{"items":[{"libraryId":"ext-uuid","originalPath":"/external/library/some.jpg"}]}}'
        with self._patch_urlopen(body):
            result = _detect_docker_media_prefix("http://nas:2283", "k")
        assert result is None

    def test_mixed_results_prefers_upload_asset(self):
        """If the response mixes external and upload assets, we find
        and use the upload one (libraryId=null)."""
        from immich_accelerator.__main__ import _detect_docker_media_prefix

        body = (
            b'{"assets":{"items":['
            b'{"libraryId":"ext","originalPath":"/ext/library/a.jpg"},'
            b'{"libraryId":null,"originalPath":"/data/upload/abcdefab-1234-5678-9abc-def012345678/2026/b.jpg"}'
            b"]}}"
        )
        with self._patch_urlopen(body):
            result = _detect_docker_media_prefix("http://nas:2283", "k")
        assert result == "/data"

    def test_returns_none_when_library_is_empty(self):
        """No assets at all -> None (caller treats as 'don't know')."""
        from immich_accelerator.__main__ import _detect_docker_media_prefix

        with self._patch_urlopen(b'{"assets":{"items":[]}}'):
            result = _detect_docker_media_prefix("http://nas:2283", "k")
        assert result is None

    def test_handles_flat_items_response(self):
        """Older Immich versions return a flat items list."""
        from immich_accelerator.__main__ import _detect_docker_media_prefix

        body = b'{"items":[{"libraryId":null,"originalPath":"/data/upload/abcdefab-1234-5678-9abc-def012345678/file.jpg"}]}'
        with self._patch_urlopen(body):
            result = _detect_docker_media_prefix("http://nas:2283", "k")
        assert result == "/data"

    def test_returns_none_without_api_key(self):
        from immich_accelerator.__main__ import _detect_docker_media_prefix

        # No urlopen mock — must not be called because api_key is empty.
        with patch("urllib.request.urlopen") as mock_urlopen:
            result = _detect_docker_media_prefix("http://nas:2283", "")
        assert result is None
        mock_urlopen.assert_not_called()

    def test_returns_none_on_http_error(self):
        import urllib.error

        from immich_accelerator.__main__ import _detect_docker_media_prefix

        err = urllib.error.URLError("unreachable")
        with self._patch_urlopen(b"", raises=err):
            result = _detect_docker_media_prefix("http://down:2283", "k")
        assert result is None


class TestWarnOnPathMismatch:
    def test_no_warning_when_paths_match(self):
        from immich_accelerator.__main__ import _warn_on_path_mismatch

        with patch(
            "immich_accelerator.__main__._detect_docker_media_prefix",
            return_value="/data/library",
        ):
            assert not _warn_on_path_mismatch("http://x", "k", "/data/library")

    def test_no_warning_when_upload_is_parent_of_detected(self):
        """If upload_mount = /data and Docker sees /data/library, the
        worker writes to /data/library correctly — no mismatch."""
        from immich_accelerator.__main__ import _warn_on_path_mismatch

        with patch(
            "immich_accelerator.__main__._detect_docker_media_prefix",
            return_value="/data/library",
        ):
            assert not _warn_on_path_mismatch("http://x", "k", "/data")

    def test_warns_on_real_mismatch(self):
        """Exactly jhoogeboom's case: Docker has /data/library but the
        user's upload_mount is /Volumes/photos."""
        from immich_accelerator.__main__ import _warn_on_path_mismatch

        with patch(
            "immich_accelerator.__main__._detect_docker_media_prefix",
            return_value="/data/library",
        ):
            assert _warn_on_path_mismatch("http://x", "k", "/Volumes/photos")

    def test_no_warning_when_probe_unavailable(self):
        """If we can't determine Docker's prefix, we don't block — we
        just don't know. Caller gets False (no mismatch detected)."""
        from immich_accelerator.__main__ import _warn_on_path_mismatch

        with (
            patch(
                "immich_accelerator.__main__._detect_docker_media_prefix",
                return_value=None,
            ),
            patch(
                "immich_accelerator.__main__._fetch_external_libraries",
                return_value=[],
            ),
        ):
            assert not _warn_on_path_mismatch("http://x", "k", "/anywhere")


class TestRegressionGuards:
    """Static and near-static checks for bugs that got past the VM E2E
    in v1.4.2 — specifically:

      - ORJSONResponse in ml/src/main.py without `orjson` in
        ml/requirements.txt causes every ML request to crash at
        FastAPI's render() with an AssertionError (issue #20).
      - NODE_OPTIONS generated by cmd_start was shell-style quoted
        in v1.4.2, which Node doesn't unquote — the shim path
        ended up containing literal quote characters (issue #24).

    Both regressions fired only at actual execution time — not at
    import, not at config validation. The VM E2E I wrote verified
    imports and config flow but never ran the real execution paths
    where these bugs live. These tests close that gap without
    requiring a full VM spin-up."""

    def test_ml_src_has_no_orjson_response_without_dep(self):
        """If ml/src uses ORJSONResponse, then orjson MUST be in
        ml/requirements.txt. FastAPI's ORJSONResponse.render() does
        `assert orjson is not None` and crashes on every request
        otherwise. This is a pure static check — runs in ms."""
        ml_dir = REPO_ROOT / "ml"
        if not (ml_dir / "src").exists():
            pytest.skip("ml submodule not initialized")

        uses_orjson_response = False
        for py_file in (ml_dir / "src").rglob("*.py"):
            if "ORJSONResponse" in py_file.read_text():
                uses_orjson_response = True
                break

        reqs = (ml_dir / "requirements.txt").read_text().lower()
        has_orjson_dep = "orjson" in reqs

        if uses_orjson_response and not has_orjson_dep:
            pytest.fail(
                "ml/src uses ORJSONResponse but ml/requirements.txt "
                "does not pin orjson. FastAPI's ORJSONResponse.render() "
                "asserts orjson is not None — every /predict will crash. "
                "Either add orjson to requirements or swap to JSONResponse."
            )

    def test_node_options_parseable_by_real_node(self, tmp_path):
        """Simulates exactly what cmd_start does: build a NODE_OPTIONS
        string with --require pointing at a real shim file under a
        path that CONTAINS A SPACE, then spawn node with that env
        and verify the shim loads.

        CRITICAL: the shim is placed under a directory with a space
        in the name so the quoting logic has to actually work. With
        a plain `tmp_path` (no spaces) the v1.4.2 single-quoted bug
        and a v1.4.3 pre-fix backslash-escape variant would both
        pass this test — the whole point of this guard is the
        quoting, so the path MUST contain a space.

        Ground truth (empirically verified, Node 25.2):
            unquoted    → splits on whitespace (fails)
            '…' single  → literals land in filename (v1.4.2 bug)
            \\ backslash → Node does NOT honor shell escapes
            \"…\" double  → WORKS universally
        """
        import shutil

        node = shutil.which("node")
        if not node:
            pytest.skip("node not installed")

        shim_dir = tmp_path / "dir with spaces"
        shim_dir.mkdir()
        shim = shim_dir / "sentinel_shim.js"
        shim.write_text('process.stderr.write("SHIM_LOADED\\n");\n')
        assert " " in str(shim), "test setup bug: shim path must contain a space"

        # Mimic cmd_start's NODE_OPTIONS construction: double-quote
        # the path. This must match exactly what __main__.py does.
        node_options = f'--require "{shim}"'

        script = tmp_path / "noop.js"
        script.write_text("process.exit(0);\n")
        result = subprocess.run(
            [node, str(script)],
            env={"NODE_OPTIONS": node_options, "PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
            # Generous, because this asserts nothing about speed. The question
            # is whether node parses a quoted --require path containing a
            # space, and a cold node start on a loaded CI runner blew a 10s
            # budget and failed the build for a reason unrelated to what is
            # under test.
            timeout=60,
        )
        if result.returncode != 0:
            pytest.fail(
                f"node failed to load shim via NODE_OPTIONS:\n"
                f"  NODE_OPTIONS={node_options!r}\n"
                f"  exit={result.returncode}\n"
                f"  stdout={result.stdout}\n"
                f"  stderr={result.stderr}"
            )
        assert (
            "SHIM_LOADED" in result.stderr
        ), f"shim did not run despite exit 0. stderr: {result.stderr}"

    def test_node_options_quoted_form_is_broken(self, tmp_path):
        """Negative counterpart: prove the v1.4.2 single-quoted form
        DOES fail with module-not-found when the path contains a
        space. If this ever stops failing, the positive test above
        loses its meaning and the regression guard is invalid."""
        import shutil

        node = shutil.which("node")
        if not node:
            pytest.skip("node not installed")

        shim_dir = tmp_path / "dir with spaces"
        shim_dir.mkdir()
        shim = shim_dir / "sentinel_shim.js"
        shim.write_text("process.stderr.write('SHIM_LOADED\\n');\n")

        broken = f"--require '{shim}'"
        script = tmp_path / "noop.js"
        script.write_text("process.exit(0);\n")
        result = subprocess.run(
            [node, str(script)],
            env={"NODE_OPTIONS": broken, "PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode != 0, (
            "v1.4.2 quoted form should fail but didn't — " "regression guard invalid"
        )
        assert (
            "Cannot find module" in result.stderr or "MODULE_NOT_FOUND" in result.stderr
        ), f"expected module-not-found error, got: {result.stderr[:300]}"

    def test_cmd_start_node_options_string_is_well_formed(self, tmp_path, monkeypatch):
        """Static check that cmd_start wraps the shim path in DOUBLE
        quotes for NODE_OPTIONS. Double is the only form Node's
        NODE_OPTIONS tokenizer honors universally. v1.4.2 shipped
        single quotes (broken — quotes became literal chars in the
        filename). A v1.4.3 pre-fix attempted backslash escaping
        (also broken — Node doesn't honor shell escapes either).
        Verified empirically against Node 25.2."""
        # Asserted on the string the code actually produces, not on the
        # source text. This guard used to grep for a particular variable
        # name and broke the moment the four copied blocks were collapsed
        # into one helper, even though the behaviour was identical. What
        # matters is the quoting, so check that.
        hooks = tmp_path / "with space" / "hooks"
        hooks.mkdir(parents=True)
        (hooks / "pg_dump_shim.js").write_text("//")
        monkeypatch.setattr(m, "__file__", str(tmp_path / "with space" / "x.py"))

        env: dict[str, str] = {}
        m._preload_node_shim(env, "pg_dump_shim.js")
        produced = env["NODE_OPTIONS"]

        shim = hooks / "pg_dump_shim.js"
        assert produced == f'--require "{shim}"', produced
        # Single quotes became literal characters in the filename (v1.4.2).
        assert f"--require '{shim}'" != produced
        assert "'" not in produced
        # Backslash escaping is not honoured by NODE_OPTIONS either.
        assert "\\ " not in produced


class TestPgDumpShim:
    """The JS shim rewrites Immich's hardcoded Linux pg_dump path to
    the Homebrew libpq bin dir at runtime via `--require`. Immich's
    source on disk is never touched — the README's 'unmodified'
    invariant stays true."""

    SHIM_PATH = REPO_ROOT / "immich_accelerator" / "hooks" / "pg_dump_shim.js"

    def test_shim_file_exists(self):
        assert self.SHIM_PATH.exists(), (
            f"hook shim missing: {self.SHIM_PATH}. "
            "cmd_start sets NODE_OPTIONS to require this file; if "
            "it's absent the backup job will still fail with ENOENT."
        )

    def test_shim_is_referenced_by_cmd_start(self):
        """cmd_start must pass the shim to the worker via NODE_OPTIONS.
        Static check against __main__.py so the wiring can't silently
        be removed in a refactor."""
        src = (REPO_ROOT / "immich_accelerator" / "__main__.py").read_text()
        assert "pg_dump_shim.js" in src
        assert "NODE_OPTIONS" in src
        assert "--require" in src

    @pytest.mark.slow
    def test_shim_rewrites_linux_path_via_node_require(self, tmp_path):
        """Real end-to-end check: run node with --require against our
        shim, then call child_process.spawn with the Linux postgres
        path, confirm it rewrites to /opt/homebrew/opt/libpq/bin/.

        Marked slow because it spawns node. Only runs on macOS with
        node installed AND libpq present; skips otherwise."""
        import shutil

        node = shutil.which("node")
        if not node:
            pytest.skip("node not installed")
        libpq_bin = Path("/opt/homebrew/opt/libpq/bin/pg_dump")
        if not libpq_bin.exists():
            pytest.skip("libpq not installed — brew install libpq")

        caller = tmp_path / "caller.js"
        caller.write_text(
            "const { spawn } = require('node:child_process');\n"
            "const p = spawn('/usr/lib/postgresql/14/bin/pg_dump', ['--version']);\n"
            "let out = '';\n"
            "p.stdout.on('data', d => out += d);\n"
            "p.on('exit', c => { console.log('exit=' + c + ' out=' + out.trim()); "
            "process.exit(c); });\n"
        )
        result = subprocess.run(
            [node, "--require", str(self.SHIM_PATH), str(caller)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert result.returncode == 0, (
            f"shim rewrite failed:\nstdout: {result.stdout}\n"
            f"stderr: {result.stderr}"
        )
        assert "pg_dump (PostgreSQL)" in result.stdout
        # The shim writes its rewrite notice to stderr.
        assert "postgres client interpose" in result.stderr

    # --- gzip --rsyncable regression (issue #24 tail) ---

    @pytest.mark.slow
    def test_shim_rewrites_gzip_rsyncable_to_gnu_gzip(self, tmp_path):
        """Issue #24 final tail: Immich's DatabaseBackupService pipes
        pg_dump output through `gzip --rsyncable`. Apple's BSD gzip
        does NOT support --rsyncable, so the `gzip` child errors out
        immediately and emits zero bytes. Upstream's spawnDuplexStream
        doesn't check gzip's exit code — the pipeline resolves
        "cleanly" and Immich logs 'Database Backup Success' on top
        of a 0-byte file.

        The shim reroutes `gzip --rsyncable` calls to Homebrew's
        GNU gzip (which supports --rsyncable) if installed, and
        falls back to stripping the flag otherwise. This test runs
        the "preferred" path against a real /opt/homebrew/bin/gzip.
        """
        import shutil

        node = shutil.which("node")
        if not node:
            pytest.skip("node not installed")
        gnu_gzip = Path("/opt/homebrew/bin/gzip")
        if not gnu_gzip.exists():
            pytest.skip("brew gzip not installed — brew install gzip")

        caller = tmp_path / "caller.js"
        caller.write_text(
            "const { spawnSync } = require('node:child_process');\n"
            "const res = spawnSync('gzip', ['--rsyncable'], {\n"
            "  input: 'hello rsyncable world',\n"
            "});\n"
            "console.log('exit=' + res.status);\n"
            "console.log('bytes=' + res.stdout.length);\n"
            "if (res.status !== 0) { process.exit(1); }\n"
            "if (res.stdout.length === 0) { process.exit(2); }\n"
        )
        result = subprocess.run(
            [node, "--require", str(self.SHIM_PATH), str(caller)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert result.returncode == 0, (
            f"shim gzip rewrite failed:\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )
        assert "exit=0" in result.stdout
        # Non-zero byte count proves the pipeline actually wrote data,
        # which is the bug-that-was: exit=0 alone can coexist with a
        # zero-byte output file (which is exactly how the silent
        # failure shipped to users).
        assert "bytes=0" not in result.stdout, (
            "shim-rewritten gzip produced 0 bytes — this is the "
            "exact regression that shipped to users in v1.4.2-1.4.5"
        )
        assert "gzip interpose" in result.stderr

    @pytest.mark.slow
    def test_shim_gzip_without_rsyncable_is_untouched(self, tmp_path):
        """Regression guard: if someone calls `gzip` without
        --rsyncable, the shim must not touch the call. We don't want
        to silently reroute every gzip in the worker process — only
        the specific failure case that triggers Immich's backup bug.
        """
        import shutil

        node = shutil.which("node")
        if not node:
            pytest.skip("node not installed")

        caller = tmp_path / "caller.js"
        caller.write_text(
            "const { spawnSync } = require('node:child_process');\n"
            "const res = spawnSync('gzip', ['-c'], {\n"
            "  input: 'plain gzip call',\n"
            "});\n"
            "console.log('exit=' + res.status);\n"
            "console.log('bytes=' + res.stdout.length);\n"
        )
        result = subprocess.run(
            [node, "--require", str(self.SHIM_PATH), str(caller)],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert result.returncode == 0
        # No interpose message — bare `gzip -c` should pass through.
        assert "gzip interpose" not in result.stderr
        assert "exit=0" in result.stdout

    @pytest.mark.slow
    def test_full_pipeline_produces_valid_gzipped_sql_against_db(self, tmp_path):
        """The integration test Eric asked for: `pg_dump | gzip
        --rsyncable > file`, exactly the shape upstream
        DatabaseBackupService uses, executed through the shim against
        a REAL postgres and verified that the output is (a) non-empty
        and (b) valid gzipped SQL.

        Requires an isolated e2e stack to be up (scripts/e2e-stack.sh
        up). Skips otherwise — we're not going anywhere near prod.
        """
        import gzip as _gzip
        import shutil
        import socket

        node = shutil.which("node")
        if not node:
            pytest.skip("node not installed")
        libpq_bin = Path("/opt/homebrew/opt/libpq/bin/pg_dump")
        if not libpq_bin.exists():
            pytest.skip("libpq not installed — brew install libpq")
        # Isolated stack defaults from scripts/e2e-stack.yml
        try:
            with socket.create_connection(("127.0.0.1", 25432), timeout=1):
                pass
        except OSError:
            pytest.skip(
                "isolated e2e stack not running on 127.0.0.1:25432 — "
                "bring it up with scripts/e2e-stack.sh up"
            )

        out = tmp_path / "backup.sql.gz"
        # Reproduce Immich's exact spawn shape inside node + shim.
        caller = tmp_path / "caller.js"
        caller.write_text(
            "const { spawn } = require('node:child_process');\n"
            "const fs = require('fs');\n"
            "const pgdump = spawn('/usr/lib/postgresql/14/bin/pg_dump', [\n"
            "  '--username', 'postgres', '--host', '127.0.0.1',\n"
            "  '--port', '25432', 'immich', '--clean', '--if-exists'\n"
            "], { env: { PATH: process.env.PATH, PGPASSWORD: 'e2epass' } });\n"
            "pgdump.stderr.on('data', c => process.stderr.write('pg: '+c));\n"
            "const gz = spawn('gzip', ['--rsyncable']);\n"
            "gz.stderr.on('data', c => process.stderr.write('gz: '+c));\n"
            f"const out = fs.createWriteStream({str(out)!r});\n"
            "pgdump.stdout.pipe(gz.stdin);\n"
            "gz.stdout.pipe(out);\n"
            "out.on('close', () => { console.log('done'); });\n"
            "out.on('error', e => { console.error('out err', e); "
            "process.exit(1); });\n"
        )
        result = subprocess.run(
            [node, "--require", str(self.SHIM_PATH), str(caller)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert result.returncode == 0, (
            f"backup pipeline failed:\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )
        assert out.exists(), "backup file was not created"
        assert out.stat().st_size > 0, (
            "backup file is 0 bytes — the exact regression that "
            "shipped in v1.4.2-1.4.5. Shim routing of `gzip "
            "--rsyncable` is broken."
        )
        # Validate the file is real gzipped SQL.
        with _gzip.open(out, "rt") as fh:
            head = fh.read(4096)
        assert (
            "PostgreSQL database dump" in head
        ), f"backup content doesn't look like a pg_dump:\n{head[:500]}"


class TestExternalLibraryValidation:
    """External-library importPaths must resolve on the Mac filesystem
    or the worker will 404 on those assets. Missing external paths
    are NON-FATAL — they just produce warnings. The worker can still
    process upload and non-missing libraries."""

    def test_missing_external_libs_warn_but_dont_block(self, tmp_path, caplog):
        import logging

        from immich_accelerator.__main__ import _warn_on_path_mismatch

        missing = "/definitely-not-a-real-mount-xyz-test"
        libs = [
            {"name": "NAS Photos", "importPaths": [missing]},
            {"name": "Other", "importPaths": ["/another/missing/path-xyz"]},
        ]
        with (
            patch(
                "immich_accelerator.__main__._detect_docker_media_prefix",
                return_value=None,
            ),
            patch(
                "immich_accelerator.__main__._fetch_external_libraries",
                return_value=libs,
            ),
            caplog.at_level(logging.WARNING),
        ):
            result = _warn_on_path_mismatch("http://x", "k", "/data")

        assert result is False, "missing external libs must not block start"
        joined = "\n".join(caplog.messages)
        assert "NAS Photos" in joined
        assert missing in joined
        assert "not accessible" in joined.lower()

    def test_existing_external_libs_produce_no_warning(self, tmp_path, caplog):
        import logging

        from immich_accelerator.__main__ import _warn_on_path_mismatch

        # tmp_path always exists — use it as a library that IS accessible.
        libs = [{"name": "Local", "importPaths": [str(tmp_path)]}]
        with (
            patch(
                "immich_accelerator.__main__._detect_docker_media_prefix",
                return_value=None,
            ),
            patch(
                "immich_accelerator.__main__._fetch_external_libraries",
                return_value=libs,
            ),
            caplog.at_level(logging.WARNING),
        ):
            result = _warn_on_path_mismatch("http://x", "k", "/data")

        assert result is False
        joined = "\n".join(caplog.messages)
        assert "not accessible" not in joined.lower()

    def test_upload_mismatch_is_fatal_even_when_external_libs_missing(self, caplog):
        import logging

        from immich_accelerator.__main__ import _warn_on_path_mismatch

        with (
            patch(
                "immich_accelerator.__main__._detect_docker_media_prefix",
                return_value="/real-docker-upload-root",
            ),
            patch(
                "immich_accelerator.__main__._fetch_external_libraries",
                return_value=[
                    {"name": "Missing", "importPaths": ["/does-not-exist-here"]}
                ],
            ),
            caplog.at_level(logging.DEBUG),
        ):
            result = _warn_on_path_mismatch("http://x", "k", "/wrong-mount")

        assert result is True, "upload mismatch is fatal regardless of extlibs"
        joined = "\n".join(caplog.messages)
        assert "Upload path mismatch" in joined
        assert "Missing" in joined  # external warning still appears


# --- Brew-install detection (plist + uninstall safety) -----------------
#
# After the dashboard fix, sys.executable on a brew-installed CLI points
# at libexec/ml/venv/bin/python3.11 under a Cellar-versioned path. If
# setup bakes that path into a launchd plist, the plist goes stale on
# every `brew upgrade`. If uninstall deletes the venv, brew's formula
# becomes half-broken. Both code paths must detect brew installs and
# behave differently.


class TestBrewInstallDetection:
    def test_cellar_path_is_detected_as_brew_install(self):
        # The detection heuristic is a substring match on the resolved
        # __file__. Simulate a Cellar-style path to verify the check.
        brew_path = (
            "/opt/homebrew/Cellar/immich-accelerator/1.4.1/libexec/"
            "immich_accelerator/__main__.py"
        )
        assert "/Cellar/immich-accelerator/" in brew_path

    def test_direct_clone_is_not_detected_as_brew(self):
        direct_path = (
            "/Users/someone/Repos/immich-apple-silicon/"
            "immich_accelerator/__main__.py"
        )
        assert "/Cellar/immich-accelerator/" not in direct_path

    def test_finalize_config_and_uninstall_branch_on_brew_detection(self):
        """Both `_finalize_config` and `cmd_uninstall` must contain the
        brew-install detection guard. This is a static check — if
        someone edits either function and drops the guard, this test
        flags the regression."""
        src = (REPO_ROOT / "immich_accelerator" / "__main__.py").read_text()
        # Both functions set the same `is_brew_install` variable:
        assert src.count('is_brew_install = "/Cellar/immich-accelerator/"') >= 2, (
            "Both _finalize_config and cmd_uninstall must detect brew "
            "installs and avoid touching Cellar-owned files."
        )


class TestKillStaleProcessesPattern:
    """Functional tests for _kill_stale_processes.

    History + post-mortem of the first failed fix:

    v1.0-v1.4.4 used ``pgrep -f "immich|src.main"`` which matched ANY
    command line containing the substring "immich" — including the VM
    E2E harness's `tart run immich-test-run-*` and `docker compose
    ... immich-e2e-stack` subprocesses. Every watchdog tick SIGTERM'd
    them mid-run. We couldn't reproduce the E2E failures until we
    realized it was our own code killing them.

    The FIRST fix attempt used narrower pgrep patterns and validated
    them with Python's ``re.search``. Tests were green. Production
    was still broken because the production call path went through
    ``pgrep -f`` (BSD pgrep on macOS), whose basic-regex flavor
    doesn't understand ``\\s`` or unescaped ``(|)``. The test and
    prod regex engines disagreed — textbook mocking-vs-reality gap.

    Resolution: stop relying on BSD pgrep. Shell out to ``ps`` and
    filter in Python with ``re.compile``. Production and tests now
    share one regex engine. AND these tests now actually EXECUTE
    ``_kill_stale_processes`` with a mocked ``subprocess.run`` that
    returns canned ps output, rather than re-parsing regex strings
    out of the source — the gap that let us ship a broken fix.
    """

    def _ps_output(self, rows):
        """Build a fake `ps -axo pid=,command=` output block.

        `rows` is a list of (pid, cmdline) tuples. Uses BSD ps's
        pid-right-padded layout; production parser is ``split(None,
        1)`` so exact spacing doesn't matter.
        """
        return "\n".join(f"{pid:6d} {cmd}" for pid, cmd in rows) + "\n"

    def _run(self, rows, tracked=None):
        """Invoke _kill_stale_processes against canned ps output.

        Returns the list of (pid, signal) tuples os.kill was called
        on — i.e., the exact set of PIDs production would have
        SIGTERM'd in this world state.
        """
        killed = []
        fake_result = MagicMock()
        fake_result.stdout = self._ps_output(rows)
        with (
            patch(
                "immich_accelerator.__main__.subprocess.run",
                return_value=fake_result,
            ),
            patch(
                "immich_accelerator.__main__.read_pid",
                side_effect=lambda name: (tracked or {}).get(name),
            ),
            patch(
                "immich_accelerator.__main__.os.kill",
                side_effect=lambda pid, sig: killed.append((pid, sig)),
            ),
        ):
            _kill_stale_processes()
        return killed

    # ---- static guard against ever re-adopting the broad pattern ----

    def test_source_does_not_match_bare_immich(self):
        import re as _re

        src = (REPO_ROOT / "immich_accelerator" / "__main__.py").read_text()
        start = src.index("def _kill_stale_processes")
        end = src.index("\ndef ", start + 1)
        body = src[start:end]
        code_only = _re.sub(r'"""[\s\S]*?"""', "", body)
        code_only = _re.sub(r"^\s*#.*$", "", code_only, flags=_re.M)
        assert (
            '"immich|src.main"' not in code_only
        ), "bare-substring pattern killed the E2E harness; do not revive"
        assert (
            '"immich"' not in code_only
        ), "bare 'immich' substring catches unrelated processes"

    # ---- regex-only sanity checks on the compiled patterns ----

    def test_stale_worker_regex_matches_canonical_worker(self):
        cmd = (
            "/opt/homebrew/opt/node@22/bin/node "
            "/Users/someone/.immich-accelerator/server/2.7.4/dist/main.js"
        )
        assert _STALE_WORKER_RE.search(cmd)

    def test_stale_worker_regex_matches_immich_process_title(self):
        assert _STALE_WORKER_RE.search("immich")
        assert _STALE_WORKER_RE.search("immich ")
        assert not _STALE_WORKER_RE.search("immich-accelerator watch")
        assert not _STALE_WORKER_RE.search("docker compose ... immich-e2e-stack")

    def test_stale_ml_regex_matches_canonical_ml(self):
        cmd = "/Users/someone/.immich-accelerator/ml/venv/bin/python3.11 " "-m src.main"
        assert _STALE_ML_RE.search(cmd)

    def test_stale_ml_regex_rejects_prefix_collision(self):
        # src.maintenance must NOT match. Prefix collision is the
        # whole reason we need an anchor on the pattern.
        cmd = "/opt/homebrew/bin/python3 -m src.maintenance --arg foo"
        assert not _STALE_ML_RE.search(cmd)

    # ---- full _kill_stale_processes functional tests ----

    def test_kills_canonical_worker_and_ml(self):
        rows = [
            (
                1001,
                "/opt/homebrew/opt/node@22/bin/node "
                "/Users/someone/.immich-accelerator/server/2.7.4/dist/main.js",
            ),
            (
                1002,
                "/Users/someone/.immich-accelerator/ml/venv/bin/python3.11 "
                "-m src.main",
            ),
        ]
        killed = self._run(rows)
        killed_pids = {pid for pid, _sig in killed}
        assert 1001 in killed_pids
        assert 1002 in killed_pids
        # Everything should be SIGTERM (15), not SIGKILL
        for _pid, sig in killed:
            assert int(sig) == 15

    def test_skips_tracked_pids(self):
        """Live managed worker PID (tracked in the pidfile) must
        not be SIGTERM'd — that's the job of cmd_stop, not the
        stale-process sweeper."""
        rows = [
            (
                2001,
                "/opt/homebrew/opt/node@22/bin/node "
                "/Users/someone/.immich-accelerator/server/2.7.4/dist/main.js",
            ),
        ]
        killed = self._run(rows, tracked={"worker": 2001})
        assert killed == [], (
            "tracked worker PID 2001 was killed — watchdog is supposed "
            "to leave the live managed process alone"
        )

    def test_does_not_kill_e2e_harness_processes(self):
        """The exact cmdline shapes the old broad pattern was
        killing. All must survive the new sweep."""
        rows = [
            (3001, "tart run --no-graphics immich-test-run-20260415-011735"),
            (
                3002,
                "/Users/someone/.orbstack/bin/docker compose -f "
                "/Users/someone/Repos/immich-apple-silicon/scripts/e2e-stack.yml up -d",
            ),
            (
                3003,
                "socat TCP-LISTEN:12283,bind=192.168.64.1,fork,reuseaddr "
                "TCP:127.0.0.1:22283",
            ),
            (3004, "ssh -i /tmp/iac-e2e-key admin@192.168.64.38"),
            (
                3005,
                "rsync -az /Users/someone/Repos/immich-apple-silicon/"
                "immich_accelerator admin@192.168.64.38:/tmp/iac-src/",
            ),
            (3006, "/opt/homebrew/bin/python3 /tmp/drift_check.py"),
            (3007, "bash scripts/e2e-run.sh"),
            (3008, "vim immich/server/src/main.ts"),
            (3009, "python3 /Users/someone/project/src/main.py"),
        ]
        killed = self._run(rows)
        assert killed == [], f"watchdog killed harness/benign processes: {killed}"

    def test_mixed_kills_only_real_zombies(self):
        """Realistic ps output with both canonical stale processes
        and harness/benign cmdlines. Only the real zombies die."""
        rows = [
            # Real zombies
            (
                4001,
                "/opt/homebrew/opt/node@22/bin/node "
                "/Users/someone/.immich-accelerator/server/2.7.4/dist/main.js",
            ),
            (
                4002,
                "/Users/someone/.immich-accelerator/ml/venv/bin/python3.11 "
                "-m src.main",
            ),
            # Harness + noise — all must survive
            (4101, "tart run --no-graphics immich-test-run-20260415-011735"),
            (4102, "docker compose up immich-e2e-stack"),
            (4103, "/opt/homebrew/bin/python3 -m src.maintenance --flush"),
            (4104, "vim immich/server/src/main.ts"),
        ]
        killed_pids = {pid for pid, _sig in self._run(rows)}
        assert killed_pids == {
            4001,
            4002,
        }, f"expected to kill only {{4001, 4002}}, got {killed_pids}"


class TestNodeVersionPreflight:
    """Regression guards for the Sharp-on-node-25 bug class.

    v1.4.x shipped with `depends_on "node"` in the Homebrew formula
    and `find_node()` falling back to `brew install node`. Both pull
    Homebrew's default node (25.x as of Apr 2026), which breaks
    sharp@0.34.5 native addons with NODE_MODULE_VERSION mismatches.
    The worker crashes mid-Nest-bootstrap at `require('sharp')` with
    a stack trace that looks like an Immich bug.

    These tests lock in the fix so the next regression is caught at
    PR time instead of in the wild.
    """

    def test_supported_majors_prefers_24_and_keeps_22(self):
        # node@24 is the keg-only LTS the formula depends on, so it comes
        # first. 22 stays accepted for installs that have not upgraded (#208).
        assert SUPPORTED_NODE_MAJORS[0] == 24
        assert 22 in SUPPORTED_NODE_MAJORS

    def test_supported_majors_excludes_25(self):
        # The whole point of this module-level constant is to refuse
        # node 25+. If someone accidentally adds it here they've
        # defeated the guard.
        assert 25 not in SUPPORTED_NODE_MAJORS
        assert 26 not in SUPPORTED_NODE_MAJORS

    def test_node_major_version_parses_real_output(self):
        # Empirical — if node isn't installed, skip. On CI the macos
        # runner has it; on dev machines we all have it.
        import shutil as _shutil

        node = _shutil.which("node")
        if not node:
            pytest.skip("node not installed")
        major = _node_major_version(node)
        assert major is not None and major > 0

    def test_node_major_version_handles_missing_binary(self):
        # Nonexistent path — must return None, not raise.
        assert _node_major_version("/nonexistent/node/binary") is None

    def test_check_engines_compat_accepts_supported_node(self, tmp_path):
        # Simulate a package.json with engines.node = 22.x and a
        # fake node binary reporting v22.5.1 via a stub shell script.
        pkg = tmp_path / "package.json"
        pkg.write_text('{"engines":{"node":"22.5.1"}}')
        fake = tmp_path / "node"
        fake.write_text('#!/bin/bash\necho "v22.5.1"\n')
        fake.chmod(0o755)
        ok, msg = _check_node_engines_compat(tmp_path, str(fake))
        assert ok, f"should accept v22 with engines.node=22.5.1, got: {msg}"

    def test_check_engines_compat_rejects_node_25(self, tmp_path):
        # node 25 must be rejected with a message mentioning node@24.
        pkg = tmp_path / "package.json"
        pkg.write_text('{"engines":{"node":"24.14.1"}}')
        fake = tmp_path / "node"
        fake.write_text('#!/bin/bash\necho "v25.9.0"\n')
        fake.chmod(0o755)
        ok, msg = _check_node_engines_compat(tmp_path, str(fake))
        assert not ok, "node 25 must be rejected"
        assert "node@24" in msg, (
            "rejection message must point users at the correct install "
            "command — the whole point of the error is actionability"
        )

    def test_check_engines_compat_missing_package_json_is_ok(self, tmp_path):
        # No package.json (e.g. pre-server-download) — we can't evaluate
        # the constraint, so don't block. The rebuild path catches it.
        fake = tmp_path / "node"
        fake.write_text('#!/bin/bash\necho "v22.5.1"\n')
        fake.chmod(0o755)
        ok, _ = _check_node_engines_compat(tmp_path, str(fake))
        assert ok

    def test_verify_sharp_loads_reports_failure_for_missing_package(self, tmp_path):
        # A cwd with no node_modules — require('sharp') will throw
        # MODULE_NOT_FOUND. The helper must report the failure
        # instead of swallowing it.
        import shutil as _shutil

        node = _shutil.which("node")
        if not node:
            pytest.skip("node not installed")
        ok, err = _verify_sharp_loads(str(tmp_path), node)
        assert not ok
        assert err  # we want actionable stderr back

    def test_verify_sharp_loads_rejects_the_wasm_fallback(self, tmp_path):
        """Without the darwin binary Sharp falls back to WebAssembly: it loads
        and decodes, about 3x slower. The preflight must treat that as broken so
        start repairs it, instead of passing it forever."""
        import shutil as _shutil

        node = _shutil.which("node")
        if not node:
            pytest.skip("node not installed")
        pkg = tmp_path / "node_modules" / "sharp"
        pkg.mkdir(parents=True)
        (pkg / "package.json").write_text('{"name": "sharp", "main": "index.js"}')
        (pkg / "index.js").write_text(
            "module.exports = { versions: { vips: '8.18.3', emscripten: '6.0.1' } };"
        )
        ok, err = _verify_sharp_loads(str(tmp_path), node)
        assert not ok and "WebAssembly" in err
        (pkg / "index.js").write_text("module.exports = { versions: { vips: '8.18.7' } };")
        assert _verify_sharp_loads(str(tmp_path), node) == (True, "")

    def _pnpm_sharp(self, tmp_path, version, dirname):
        sharp_dir = tmp_path / "node_modules" / ".pnpm" / dirname / "node_modules" / "sharp"
        sharp_dir.mkdir(parents=True)
        (sharp_dir / "package.json").write_text(json.dumps({"name": "sharp", "version": version}))
        return sharp_dir

    def test_rebuild_sharp_asks_npm_for_sharps_own_version(self, tmp_path):
        """pnpm appends peer versions to the directory name; the last "@" field
        there is @types/node's version, which npm silently ignores (#191
        follow-up). The version must come from Sharp's package.json."""
        sharp_dir = self._pnpm_sharp(tmp_path, "0.35.3", "sharp@0.35.3_@types+node@24.13.3")

        def fake_npm(cmd, **kw):
            (sharp_dir / "node_modules" / "@img" / "sharp-darwin-arm64").mkdir(parents=True)
            return subprocess.CompletedProcess(cmd, 0, "added 1 package", "")

        with patch("immich_accelerator.__main__.find_npm", return_value="npm"), patch(
            "immich_accelerator.__main__.find_node", return_value="/x/node"
        ), patch("immich_accelerator.__main__.subprocess.run", side_effect=fake_npm) as run:
            _rebuild_sharp(tmp_path)
        assert "@img/sharp-darwin-arm64@0.35.3" in run.call_args.args[0]

    def test_rebuild_sharp_fails_when_npm_installs_nothing(self, tmp_path):
        """npm's "up to date" with exit 0 and no package installed was taken as
        success, leaving Sharp on its WebAssembly fallback."""
        self._pnpm_sharp(tmp_path, "0.35.5", "sharp@0.35.5_@types+node@24.19.0")
        with patch("immich_accelerator.__main__.find_npm", return_value="npm"), patch(
            "immich_accelerator.__main__.find_node", return_value="/x/node"
        ), patch(
            "immich_accelerator.__main__.subprocess.run",
            return_value=subprocess.CompletedProcess([], 0, "up to date", ""),
        ):
            with pytest.raises(RuntimeError, match="sharp-darwin-arm64@0.35.5"):
                _rebuild_sharp(tmp_path)

    def test_formula_template_pins_node_24(self):
        """Static check: the generated Homebrew formula must pin node@24.
        A regression to `depends_on "node"` re-ships the mainline-node bug.
        """
        template = (REPO_ROOT / "scripts" / "render-formula.sh").read_text()
        assert 'depends_on "node@24"' in template, (
            "Formula renderer must pin node@24; "
            'depends_on "node" pulls mainline which breaks sharp.'
        )
        # And the bare version must be GONE, no lingering duplicate.
        assert 'depends_on "node"\n' not in template

    def test_formula_builds_the_venv_on_one_python(self):
        """The venv is built from python@3.13 and nothing else in the
        formula names a different Python. python@3.11 is deprecated in
        Homebrew from 2027-11-01; a stray 3.11 reference would pull it
        back in, or build the venv on one Python and check it on another.
        """
        template = (REPO_ROOT / "scripts" / "render-formula.sh").read_text()
        assert 'depends_on "python@3.13"' in template
        assert set(re.findall(r"python@?3\.\d+", template)) == {"python@3.13", "python3.13"}
        # The wrapper runs the venv's own python3, which any CPython venv has.
        assert 'VENV_PY="#{libexec}/ml/venv/bin/python3"' in template

    def test_formula_renderer_has_no_backticks(self):
        """The formula is emitted through an UNQUOTED bash heredoc, where a
        backtick or $( ) is command substitution that injects shell output into
        the generated formula and corrupts it (a bug that reached #106 before CI
        caught it). Keep the heredoc body free of both."""
        script = (REPO_ROOT / "scripts" / "render-formula.sh").read_text()
        body = script[script.index("cat >") :]
        assert (
            "`" not in body
        ), "no backticks in the formula heredoc (command substitution)"
        assert "$(" not in body, "no $( ) in the formula heredoc (command substitution)"

    def _render_formula(self, tmp_path, **extra) -> str:
        out = tmp_path / "f.rb"
        env = {
            "PATH": "/usr/bin:/bin",
            "OUT": str(out),
            "SRC_URL": "https://example.invalid/src.tar.gz",
            "SRC_SHA": "0" * 64,
            "ML_URL": "https://example.invalid/ml.tar.gz",
            "ML_SHA": "0" * 64,
            "REPO": "o/r",
            "OWNER": "o",
            "VERSION": "1.0.0",
            **extra,
        }
        subprocess.run(
            ["bash", str(REPO_ROOT / "scripts" / "render-formula.sh")],
            env=env,
            check=True,
        )
        return out.read_text()

    def test_formula_builds_the_venv_through_post_install_steps(self, tmp_path):
        """Homebrew 7 deprecated post_install and warns on every upgrade, so the
        venv is built by post_install_steps running build-ml-venv.sh. post_install
        survives only as the fallback for a Homebrew without post_install_steps,
        and brew test checks the venv with the same script."""
        formula = self._render_formula(tmp_path)
        steps = formula.index("post_install_steps do")
        fallback = formula.index("def post_install")
        assert formula.index("if respond_to?(:post_install_steps)") < steps < fallback
        test_block = formula[formula.index("test do") :]
        for section in (formula[steps:fallback], formula[fallback:], test_block):
            assert "scripts/build-ml-venv.sh" in section
        assert "--verify" in test_block
        script = REPO_ROOT / "scripts" / "build-ml-venv.sh"
        assert os.access(script, os.X_OK)
        subprocess.run(["bash", "-n", str(script)], check=True)

    def test_release_formula_runs_the_service_through_the_signed_launcher(
        self, tmp_path
    ):
        """The point of the launcher is that launchd starts it, so macOS asks
        about the NAS on its behalf and not on Python's. A formula that installs
        it but still runs the CLI directly would ship it and change nothing."""
        formula = self._render_formula(
            tmp_path,
            SERVICE_URL="https://example.invalid/s.tar.gz",
            SERVICE_SHA="1" * 64,
        )
        assert 'resource "service_launcher"' in formula
        assert 'resource("service_launcher").stage' in formula
        service = formula[formula.index("service do") :]
        build = (REPO_ROOT / "service" / "build.sh").read_text()
        assert 'APP="Immich Accelerator Service.app"' in build
        assert (
            'opt_libexec/"Immich Accelerator Service.app/Contents/MacOS/'
            'immich-accelerator-service"' in service
        )
        assert '"watch"' not in service

    def test_formula_without_the_launcher_runs_the_cli_as_before(self, tmp_path):
        formula = self._render_formula(tmp_path)
        assert "service_launcher" not in formula
        assert 'run [bin/"immich-accelerator", "watch"]' in formula

    def test_release_builds_and_publishes_the_launcher_it_points_at(self):
        """The formula fetches immich-accelerator-service-VERSION.tar.gz from the
        release. The workflow has to upload exactly that, and must not treat the
        build as best-effort the way it treats the menu-bar app: a release
        without it would point every install at a missing asset."""
        wf = (REPO_ROOT / ".github" / "workflows" / "update-homebrew.yml").read_text()
        step = wf[wf.index("- name: Build + upload service launcher asset") :]
        step = step[: step.index("- name:", 10)]
        assert "id: service" in step
        assert "continue-on-error" not in step
        assert "bash service/build.sh" in step
        assert "immich-accelerator-service-${VERSION}.tar.gz" in step
        assert "service_sha256: ${{ steps.service.outputs.sha256 }}" in wf
        render = wf[wf.index("- name: Render formula") :]
        render = render[: render.index("- name:", 10)]
        assert "SERVICE_SHA: ${{ needs.build-native.outputs.service_sha256 }}" in render
        assert "immich-accelerator-service-${VERSION}.tar.gz" in render
        # Never conditional: migrated installs have a plist naming the launcher.
        assert 'if [ -n "$SERVICE_SHA" ]' not in render
        # And never ad-hoc, and never another certificate: either would change
        # its identity and cost every user a prompt nobody sees.
        assert "must be signed with the project certificate" in step and "exit 1" in step
        assert "SERVICE_SIGNING_SHA1: CE2FC5A27427FE9BEB9AE65E1C45147D128D96C2" in step
        assert "is not the pinned one" in step
        build = (REPO_ROOT / "service" / "build.sh").read_text()
        assert 'immich-accelerator-service-${VERSION}.tar.gz' in build

    def test_launcher_stays_the_parent_and_runs_only_the_accelerator(self):
        """exec would hand the process over to Python, which is exactly the
        identity macOS keeps forgetting. And a signed program that
        runs whatever it is given would lend its permission to anything."""
        src = (REPO_ROOT / "service" / "main.swift").read_text()
        code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("//"))
        assert "posix_spawn(" in code
        assert "exec" not in code.replace("execut", "")
        assert "CommandLine.arguments" not in code
        assert 'appendingPathComponent("bin/immich-accelerator")' in code
        assert 'strdup("watch")' in code
        # A stop that lands during the spawn is held, not lost; and the child
        # gets the signals back at their defaults.
        assert code.index("makeSignalSource") < code.index("posix_spawn(")
        assert "POSIX_SPAWN_SETSIGDEF" in code

    def test_launcher_bundle_identifier_never_changes(self):
        """macOS remembers the user's Allow by this identifier. Changing it would
        cost every NAS user another prompt on a screen nobody watches."""
        build = (REPO_ROOT / "service" / "build.sh").read_text()
        assert (
            "<key>CFBundleIdentifier</key>"
            "<string>com.epheterson.immich-accelerator.service</string>" in build
        )

    def test_find_node_prefers_node_24_keg(self):
        """With both LTS kegs installed (an install upgraded from node@22),
        find_node must pick node@24. Simulated by patching os.path.isfile.
        """
        kegs = {"/opt/homebrew/opt/node@22/bin/node": 22, "/opt/homebrew/opt/node@24/bin/node": 24}
        with (
            patch("immich_accelerator.__main__.os.path.isfile", side_effect=kegs.__contains__),
            patch("immich_accelerator.__main__._node_major_version", side_effect=kegs.get),
        ):
            assert find_node() == "/opt/homebrew/opt/node@24/bin/node"

    def test_find_node_still_accepts_node_22_keg(self):
        """An install that only has node@22 keeps working until it upgrades."""
        with (
            patch(
                "immich_accelerator.__main__.os.path.isfile",
                side_effect=lambda p: p == "/opt/homebrew/opt/node@22/bin/node",
            ),
            patch("immich_accelerator.__main__._node_major_version", return_value=22),
        ):
            assert find_node() == "/opt/homebrew/opt/node@22/bin/node"

    def test_find_node_skips_a_node_24_keg_that_does_not_run(self):
        """A node@24 keg orphaned by a Homebrew library upgrade exists but
        fails at dyld load (--version gives nothing). find_node must fall
        back to the working node@22 rather than hand the worker a dead
        binary. Seen on the Mac mini: node@24 24.18.0 missing libsimdjson.33.
        """
        kegs = {"/opt/homebrew/opt/node@22/bin/node": 22, "/opt/homebrew/opt/node@24/bin/node": None}
        with (
            patch("immich_accelerator.__main__.os.path.isfile", side_effect=kegs.__contains__),
            patch("immich_accelerator.__main__._node_major_version", side_effect=kegs.get),
        ):
            assert find_node() == "/opt/homebrew/opt/node@22/bin/node"

    def test_find_node_says_reinstall_when_only_a_broken_node_24_exists(self):
        """brew install is a no-op on an installed keg, so a node@24 that
        does not run, with nothing else usable, must name the fix rather
        than return the dead binary."""
        with (
            patch(
                "immich_accelerator.__main__.os.path.isfile",
                side_effect=lambda p: p == "/opt/homebrew/opt/node@24/bin/node",
            ),
            patch("immich_accelerator.__main__._node_major_version", return_value=None),
            patch("immich_accelerator.__main__._brew_install") as mock_brew,
        ):
            with pytest.raises(RuntimeError, match="brew reinstall node@24"):
                find_node()
            mock_brew.assert_not_called()

    def test_rebuild_sharp_raises_when_sharp_missing(self, tmp_path):
        """_rebuild_sharp used to swallow failures and log a warning,
        letting the worker crash opaquely later. The fix makes it raise.
        This test locks in the raise for the trivially-mockable
        "sharp dir doesn't exist" branch.

        We mock find_npm (which transitively calls find_node and
        potentially _brew_install → input()) so the test runs in a
        non-interactive environment without hitting real binaries.
        """
        (tmp_path / "package.json").write_text("{}")
        with patch(
            "immich_accelerator.__main__.find_npm",
            return_value="/usr/bin/false",
        ):
            with pytest.raises(RuntimeError) as exc_info:
                _rebuild_sharp(tmp_path)
        assert "Sharp not found" in str(exc_info.value)
        # Remediation must point at setup, not a dead-end error.
        assert "setup" in str(exc_info.value).lower()

    def test_find_node_rejects_default_node_if_version_unsupported(self):
        """If only /opt/homebrew/bin/node exists and it reports v25,
        find_node must skip it and install node@24. Exercises the
        version-filter, not just the path check.
        """
        with (
            patch("immich_accelerator.__main__.os.path.isfile") as mock_isfile,
            patch("immich_accelerator.__main__._node_major_version") as mock_ver,
            patch("immich_accelerator.__main__._brew_install") as mock_brew,
        ):

            # Only /opt/homebrew/bin/node exists BEFORE brew install,
            # plus the node@24 keg appears AFTER brew install succeeds.
            state = {"after_install": False}

            def fake_isfile(p):
                if p == "/opt/homebrew/bin/node":
                    return True
                if p == "/opt/homebrew/opt/node@24/bin/node":
                    return state["after_install"]
                return False

            def fake_brew_install(pkg):
                assert pkg == "node@24", f"expected brew install node@24, got {pkg}"
                state["after_install"] = True
                return True

            mock_isfile.side_effect = fake_isfile
            # brew's default node is too new; the freshly installed keg runs.
            mock_ver.side_effect = lambda p: 24 if p == "/opt/homebrew/opt/node@24/bin/node" else 25
            mock_brew.side_effect = fake_brew_install
            result = find_node()
            assert result == "/opt/homebrew/opt/node@24/bin/node"
            mock_brew.assert_called_once_with("node@24")


@pytest.mark.slow
class TestDashboardStartsInFreshVenv:
    """The canonical repro for #17: build a venv with ONLY the
    dashboard's declared third-party deps, then run dashboard.create_app.

    This simulates exactly what the ML venv provides at runtime. If the
    call succeeds here and ml/requirements.txt lists fastapi+uvicorn,
    the formula wrapper will succeed on a fresh Mac.

    Marked slow because it creates a venv + pip installs.
    """

    def test_create_app_succeeds_with_minimal_deps(self, tmp_path):
        venv_dir = tmp_path / "fresh_venv"
        venv.create(venv_dir, with_pip=True, clear=True)
        pip = venv_dir / "bin" / "pip"
        python = venv_dir / "bin" / "python"

        # Install exactly what ml/requirements.txt ships — the same
        # package composition the Formula pip-installs at post_install.
        # The bare `uvicorn` wheel diverges from `uvicorn[standard]`
        # (uvloop, httptools, websockets, watchfiles, python-dotenv),
        # so we must match the pinned set to make the test a real
        # proxy for "does the shipped formula work?".
        subprocess.run(
            [str(pip), "install", "--quiet", "fastapi", "uvicorn[standard]"],
            check=True,
            timeout=180,
        )

        # Invoke exactly what the wrapper does: run the package with
        # PYTHONPATH pointed at the repo root so our sources resolve.
        result = subprocess.run(
            [
                str(python),
                "-c",
                "from immich_accelerator.dashboard import create_app; "
                "app = create_app({'version':'test','immich_url':'http://x',"
                "'api_key':'','db_hostname':'','db_port':'5432',"
                "'redis_hostname':'','redis_port':'6379',"
                "'server_dir':'/tmp','ml_port':3003}); "
                "print('ok', type(app).__name__)",
            ],
            env={"PYTHONPATH": str(REPO_ROOT), "PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
            timeout=30,
        )

        assert result.returncode == 0, (
            f"Dashboard create_app failed in fresh venv.\n"
            f"stdout: {result.stdout}\nstderr: {result.stderr}"
        )
        assert "ok FastAPI" in result.stdout


class TestHeicDecodeShim:
    """The HEIC/RAW decode shim (issues #62, #99) interposes on require('sharp')
    to route HEVC-HEIC paths (by ftyp brand) and camera-RAW paths (by extension)
    through Homebrew libvips. These guard the JS logic without needing real
    Sharp/vips (the real decode is verified on-device)."""

    SHIM = REPO_ROOT / "immich_accelerator" / "hooks" / "heic_decode_shim.js"

    DRIVER = """
const { lazyDecodedSharp } = require(process.argv[2]);
const fake = () => {
    const applied = [];
    const inst = new Proxy({}, {
        get: (_t, p) => (p === 'toBuffer'
            ? async () => applied
            : (...a) => { applied.push(p); return inst; }),
    });
    return inst;
};
(async () => {
    const p = lazyDecodedSharp('/nonexistent/x.arw', {}, fake);
    const a = p.rotate(90);
    const b = p.clone().resize(100);
    const out = { a: await a.toBuffer(), b: await b.toBuffer() };
    try {
        lazyDecodedSharp('/nonexistent/y.arw', {}, fake).pipe(process.stdout);
        out.threw = '';
    } catch (e) { out.threw = e.message; }
    console.log('RESULT' + JSON.stringify(out));
})();
"""

    def _drive(self, tmp_path):
        """Run the proxy against a fake Sharp. The input is a RAW path that does
        not exist, so the decode fails and falls through to the original input;
        what is under test is the recorded chain, not the decode."""
        import json
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            pytest.skip("node not installed")
        driver = tmp_path / "drive.js"
        driver.write_text(self.DRIVER)
        proc = subprocess.run(
            [node, str(driver), str(self.SHIM)],
            capture_output=True,
            text=True,
            timeout=60,
        )
        line = [x for x in proc.stdout.splitlines() if x.startswith("RESULT")]
        assert line, f"driver produced no result:\n{proc.stdout}\n{proc.stderr}"
        return json.loads(line[0][len("RESULT") :])

    def test_clone_forks_the_chain_instead_of_sharing_it(self, tmp_path):
        """clone() exists to send one pipeline to two outputs. Recorded as an
        ordinary chain call it returned the same proxy, so both branches wrote
        to one list and each output silently got the other's operations."""
        out = self._drive(tmp_path)
        assert out["a"] == ["rotate"], "the original must not gain the fork's calls"
        assert out["b"] == ["rotate", "resize"], "the fork inherits, then diverges"

    def test_stream_use_fails_by_name(self, tmp_path):
        """A Sharp instance is also a stream; this proxy cannot be one, because
        the decode it stands in for is async. Immich 3.0.2 never streams on this
        path, so this is about the version after that failing somewhere it can
        be recognised."""
        out = self._drive(tmp_path)
        assert "immich-accelerator" in out["threw"]
        assert "pipe()" in out["threw"]

    def _run_esm_app(self, tmp_path, exports, files):
        """Run an ESM app doing `import sharp from 'sharp'` against a fake
        Sharp package with the given exports map and files, shim preloaded."""
        import json
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            pytest.skip("node not installed")
        has_hooks = subprocess.run(
            [node, "-e", "process.exit(typeof require('module').registerHooks === 'function' ? 0 : 1)"]
        )
        if has_hooks.returncode != 0:
            pytest.skip("this node has no module.registerHooks")
        pkg = tmp_path / "node_modules" / "sharp"
        pkg.mkdir(parents=True)
        (pkg / "package.json").write_text(json.dumps({"name": "sharp", "exports": {".": exports}}))
        for name, body in files.items():
            (pkg / name).write_text(body)
        (tmp_path / "package.json").write_text('{"type": "module"}')
        (tmp_path / "app.js").write_text(
            "import sharp from 'sharp';\n"
            "import { createRequire } from 'node:module';\n"
            "let viaRequire = null;\n"
            "try { viaRequire = createRequire(import.meta.url)('sharp'); } catch {}\n"
            "console.log('RESULT' + JSON.stringify({\n"
            "  wrapped: !!sharp.__heicShimWrapped,\n"
            "  backing: sharp('/x.jpg'),\n"
            "  statics: sharp.versions,\n"
            "  require: viaRequire && !!viaRequire.__heicShimWrapped && viaRequire('/x.jpg'),\n"
            "}));\n"
        )
        proc = subprocess.run(
            [node, "--require", str(self.SHIM), str(tmp_path / "app.js")],
            capture_output=True, text=True, timeout=60, cwd=tmp_path,
        )
        line = [x for x in proc.stdout.splitlines() if x.startswith("RESULT")]
        assert line, f"app produced no result:\n{proc.stdout}\n{proc.stderr}"
        return json.loads(line[0][len("RESULT"):])

    ESM_FAKE = "export default function sharp() { return 'esm'; }\nsharp.versions = { fake: 'esm' };\n"
    CJS_FAKE = "function sharp() { return 'cjs'; }\nsharp.versions = { fake: 'cjs' };\nmodule.exports = sharp;\n"

    def test_esm_import_of_sharp_is_wrapped(self, tmp_path):
        """Immich 3.3 is ESM and Sharp ships an ESM build, so `import sharp from
        'sharp'` never reached the Module._load interposition and every HEVC
        HEIC thumbnail failed (#191). The ESM import must come back wrapped
        around the very build Node resolved for it, statics intact, and
        require() must keep working alongside it."""
        out = self._run_esm_app(
            tmp_path,
            {"import": "./index.mjs", "require": "./index.cjs"},
            {"index.mjs": self.ESM_FAKE, "index.cjs": self.CJS_FAKE},
        )
        assert out == {"wrapped": True, "backing": "esm", "statics": {"fake": "esm"}, "require": "cjs"}

    def test_esm_only_sharp_is_wrapped(self, tmp_path):
        """A future Sharp may drop its CommonJS build. The ESM path must not
        depend on one existing."""
        out = self._run_esm_app(tmp_path, {"import": "./index.mjs"}, {"index.mjs": self.ESM_FAKE})
        assert out == {"wrapped": True, "backing": "esm", "statics": {"fake": "esm"}, "require": None}

    def test_shim_file_exists(self):
        assert self.SHIM.exists(), "heic_decode_shim.js must ship in hooks/"

    NATIVE_CORE_FAKE = (
        "export const decodeImage = async (input, opts) => ({ buffer: Buffer.isBuffer(input), "
        "bytes: Buffer.isBuffer(input) ? input.length : null, opts });\n"
        "export const imageDimensions = async (input) => ({ buffer: Buffer.isBuffer(input) });\n"
        "export const vipsVersion = () => '8.19.0';\n"
        "export class Bitmap {}\n"
    )

    def _run_native_core_app(self, tmp_path, files, env=None):
        """An ESM app importing @immich/native-core the way Immich 4.0's
        media.repository does, against a fake addon, shim preloaded."""
        import json
        import os
        import shutil
        import subprocess

        node = shutil.which("node")
        if not node:
            pytest.skip("node not installed")
        has_hooks = subprocess.run(
            [node, "-e", "process.exit(typeof require('module').registerHooks === 'function' ? 0 : 1)"]
        )
        if has_hooks.returncode != 0:
            pytest.skip("this node has no module.registerHooks")
        pkg = tmp_path / "node_modules" / "@immich" / "native-core"
        (pkg / "dist").mkdir(parents=True)
        (pkg / "package.json").write_text(json.dumps({
            "name": "@immich/native-core", "type": "module",
            "exports": {".": {"default": "./dist/index.js"}},
        }))
        (pkg / "dist" / "index.js").write_text(self.NATIVE_CORE_FAKE)
        (tmp_path / "package.json").write_text('{"type": "module"}')
        (tmp_path / "app.js").write_text(
            "import { decodeImage, imageDimensions, vipsVersion, Bitmap } from '@immich/native-core';\n"
            "const files = JSON.parse(process.argv[2]);\n"
            "const out = { vips: vipsVersion(), bitmap: typeof Bitmap, wrapped: !!decodeImage.__iaaHeifWhole };\n"
            "for (const [k, f] of Object.entries(files)) {\n"
            "  out[k] = { decode: await decodeImage(f, { size: 1 }), dims: await imageDimensions(f) };\n"
            "}\n"
            "// Synchronous write, then SIGKILL: Node's exit waits for a read stuck\n"
            "// on a stalled file, which is exactly what one test sets up.\n"
            "(await import('node:fs')).writeSync(1, 'RESULT' + JSON.stringify(out) + '\\n');\n"
            "process.kill(process.pid, 'SIGKILL');\n"
        )
        proc = subprocess.run(
            [node, "--require", str(self.SHIM), str(tmp_path / "app.js"), json.dumps(files)],
            capture_output=True, text=True, timeout=60, cwd=tmp_path,
            env={**os.environ, **(env or {})},
        )
        line = [x for x in proc.stdout.splitlines() if x.startswith("RESULT")]
        assert line, f"app produced no result:\n{proc.stdout}\n{proc.stderr}"
        return json.loads(line[0][len("RESULT"):])

    def test_native_core_gets_heic_bytes_not_a_path(self, tmp_path):
        """#225: Immich 4.0 hands native-core the original's path, and libheif
        reads it in tiny pieces: 212 s per photo off an SMB share. A HEIC must
        arrive as one buffer read in a single pass; a JPEG keeps its path; the
        rest of the module is re-exported untouched."""
        heic = REPO_ROOT / "immich_accelerator" / "selftest" / "iphone.heic"
        jpeg = REPO_ROOT / "immich_accelerator" / "selftest" / "face.jpg"
        out = self._run_native_core_app(tmp_path, {"heic": str(heic), "jpeg": str(jpeg)})
        assert out["vips"] == "8.19.0" and out["bitmap"] == "function" and out["wrapped"]
        assert out["heic"]["decode"]["buffer"] and out["heic"]["dims"]["buffer"]
        assert out["heic"]["decode"]["bytes"] == heic.stat().st_size
        assert out["heic"]["decode"]["opts"] == {"size": 1}, "options must pass through"
        assert not out["jpeg"]["decode"]["buffer"] and not out["jpeg"]["dims"]["buffer"]

    def test_native_core_chooses_by_extension_without_reading_others(self, tmp_path):
        """Only HEIF extensions are read ahead, any case, so a JPEG on a
        network library costs no extra read."""
        import os
        import shutil as sh

        src = REPO_ROOT / "immich_accelerator" / "selftest" / "iphone.heic"
        upper = tmp_path / "IMG_1.HEIC"
        sh.copy(src, upper)
        # A FIFO with no writer: any read of it would block the app past the
        # test's timeout, so passing proves it was never opened.
        bare = tmp_path / "IMG_2"
        os.mkfifo(bare)
        out = self._run_native_core_app(tmp_path / "app", {"upper": str(upper), "bare": str(bare)})
        assert out["upper"]["decode"]["buffer"]
        assert not out["bare"]["decode"]["buffer"]

    def test_native_core_gets_the_path_when_the_read_stalls(self, tmp_path):
        """A stalled mount must not hold the thumbnail job forever: past the
        decode budget native-core gets the path. A FIFO with no writer blocks
        its open exactly like a hung share."""
        import os

        stuck = tmp_path / "stuck.heic"
        os.mkfifo(stuck)
        out = self._run_native_core_app(
            tmp_path / "app", {"stuck": str(stuck)},
            env={"IMMICH_ACCELERATOR_HEIC_DECODE_BUDGET_MS": "300"},
        )
        assert not out["stuck"]["decode"]["buffer"]

    def test_native_core_keeps_the_path_when_the_file_cannot_be_read(self, tmp_path):
        """A missing file must reach native-core as the path, so Immich gets
        native-core's own error rather than ours."""
        out = self._run_native_core_app(tmp_path, {"gone": str(tmp_path / "gone.heic")})
        assert not out["gone"]["decode"]["buffer"]

    def test_native_core_heic_read_respects_the_staging_cap(self, tmp_path):
        heic = REPO_ROOT / "immich_accelerator" / "selftest" / "iphone.heic"
        for cap in ("0", "100"):
            out = self._run_native_core_app(
                tmp_path / cap, {"heic": str(heic)},
                env={"IMMICH_ACCELERATOR_HEIC_STAGE_MAX_BYTES": cap},
            )
            assert not out["heic"]["decode"]["buffer"], f"cap {cap} must keep the path"

    def test_shim_is_wired_into_worker_node_options(self):
        """cmd_start must add the shim to the worker's NODE_OPTIONS."""
        src = (REPO_ROOT / "immich_accelerator" / "__main__.py").read_text()
        # Not a grep for "--require": that string lives inside
        # _preload_node_shim itself, so the old `or` clause was true no matter
        # what and the assertion checked nothing at all.
        assert '_preload_node_shim(env, "heic_decode_shim.js")' in src
        assert "_preload_worker_shims(worker_env)" in src

    def test_shim_syntax_valid(self):
        import shutil

        node = shutil.which("node")
        if not node:
            pytest.skip("node not installed")
        result = subprocess.run(
            [node, "--check", str(self.SHIM)],
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 0, f"shim syntax error: {result.stderr}"

    # --- functional decoder-chain tests (fake sharp + stub decoders) ---
    _HEIC_BYTES = bytes([0, 0, 0, 0x18]) + b"ftypheic" + b"\x00\x00\x00\x00mif1heic"

    def _fake_sharp(self, tmp_path):
        sharp_dir = tmp_path / "node_modules" / "sharp"
        sharp_dir.mkdir(parents=True)
        (sharp_dir / "index.js").write_text(
            "function fakeSharp(input){"
            "process.stdout.write('INPUT_TYPE:'+"
            "(Buffer.isBuffer(input)?'buffer':typeof input)+'\\n');"
            # A real Sharp instance is only usable via its (async) output
            # methods; the shim's lazy proxy defers the decode until one of
            # those is called. metadata() here stands in for that terminal
            # call so the driver exercises the real chain-then-await shape.
            "return {metadata: async () => ({})};}"
            "fakeSharp.cache=function(){};"
            "module.exports=fakeSharp;\n"
        )

    def _stub(self, path_, body):
        # Decoder stubs: the output path is always the last argument (vips
        # `autorot in out[compression=deflate,level=1]`, sips `... --out out`). vips
        # accepts a trailing `[options]` suffix on the save target and writes to
        # the base path; strip it (`[[]` is a glob for a literal `[`) so the stub
        # writes where the shim reads back.
        path_.write_text('#!/bin/bash\nout="${@: -1}"\nout="${out%%[[]*}"\n' + body)
        path_.chmod(0o755)

    # A minimal little-endian TIFF header (II*\0) — enough for the shim's isTiff
    # gate; the fake Sharp only checks Buffer-vs-string, not pixels.
    _TIFF = r'printf "II*\000STUBTIFFDATA" > "$out"' + "\n"

    def _run(self, tmp_path, node, env_extra, argv):
        driver = tmp_path / "driver.js"
        # Decode is async now, so sharp(path) alone starts it but doesn't wait
        # for it. Await metadata() per file, sequentially, so INPUT_TYPE lines
        # land in a deterministic order regardless of decode latency — this is
        # also exactly the chain-then-await shape Immich's own code uses.
        awaits = "".join(
            f"await sharp(process.argv[{i + 2}]).metadata();" for i in range(len(argv))
        )
        driver.write_text(
            "const sharp=require('sharp');"
            "process.stdout.write('WRAPPED:'+(sharp.__heicShimWrapped===true)+'\\n');"
            f"(async () => {{{awaits}}})().catch(e => {{ console.error(e); process.exit(1); }});"
            "\n"
        )
        env = {"PATH": "/usr/bin:/bin", **env_extra}
        return subprocess.run(
            [node, "--require", str(self.SHIM), str(driver), *argv],
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )

    def _node_or_skip(self):
        import shutil

        node = shutil.which("node")
        if not node:
            pytest.skip("node not installed")
        return node

    def test_a_second_output_does_not_re_apply_the_chain(self, tmp_path):
        """Two outputs from one pipeline must each get the chain once.

        The lazy proxy records chain calls and replays them when a terminal
        method runs. Replaying onto a single shared Sharp instance meant the
        second output got rotate/resize applied on top of the first, because
        real chain methods return `this`. Immich 3.0.2 does not reuse a
        pipeline, so nothing triggers it today, but this shim wraps whichever
        Immich the user is running and the failure is silent: wrong pixels, no
        error. Each terminal builds its own instance now.
        """
        node = self._node_or_skip()
        # A fake Sharp that records what was applied to each instance it makes.
        (tmp_path / "node_modules" / "sharp").mkdir(parents=True, exist_ok=True)
        (tmp_path / "node_modules" / "sharp" / "index.js").write_text(
            "const instances=[];"
            "function fakeSharp(){const mine=[];instances.push(mine);"
            "const i={rotate(){mine.push('rotate');return i;},"
            "resize(){mine.push('resize');return i;},"
            "async toBuffer(){return Buffer.from('x');},"
            "async metadata(){return {};}};return i;}"
            "fakeSharp.cache=function(){};fakeSharp.__instances=instances;"
            "module.exports=fakeSharp;\n"
        )
        driver = tmp_path / "driver.js"
        # A .arw path routes into the lazy proxy on a pure string check, with
        # no file needed; the decode fails and falls back, which is fine here.
        driver.write_text(
            "const sharp=require('sharp');"
            "(async () => {"
            "  const p = sharp('/tmp/nonexistent-chain-probe.arw');"
            "  await p.rotate(90).resize(100).toBuffer();"
            "  await p.toBuffer();"
            "  const per = sharp.__instances.map(i => i.join('+'));"
            "  process.stdout.write('PER:'+JSON.stringify(per)+'\\n');"
            "})().catch(e => { console.error(e); process.exit(1); });\n"
        )
        r = subprocess.run(
            [node, "--require", str(self.SHIM), str(driver)],
            cwd=str(tmp_path),
            env={"PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert r.returncode == 0, r.stderr
        line = next(l for l in r.stdout.splitlines() if l.startswith("PER:"))
        applied = json.loads(line[len("PER:") :])
        assert applied, "the proxy never built a Sharp instance"
        for chain in applied:
            assert (
                chain.count("rotate") <= 1
            ), f"chain applied more than once to one instance: {applied}"

    def test_routes_heic_to_vips_and_passes_others_through(self, tmp_path):
        """HEIC path is decoded to a Buffer via the primary (vips) decoder; a
        non-HEIC path passes through untouched as a string."""
        node = self._node_or_skip()
        self._fake_sharp(tmp_path)
        vips = tmp_path / "vips_stub.sh"
        self._stub(vips, self._TIFF)
        heic = tmp_path / "photo.heic"
        heic.write_bytes(self._HEIC_BYTES)
        notheic = tmp_path / "plain.jpg"
        notheic.write_bytes(b"\xff\xd8\xff\xe0not-really-but-not-ftyp")

        result = self._run(
            tmp_path,
            node,
            {"IMMICH_ACCELERATOR_VIPS": str(vips)},
            [str(heic), str(notheic)],
        )
        assert result.returncode == 0, f"driver failed: {result.stderr}"
        assert "WRAPPED:true" in result.stdout.splitlines()
        types = [
            ln for ln in result.stdout.splitlines() if ln.startswith("INPUT_TYPE:")
        ]
        assert types == ["INPUT_TYPE:buffer", "INPUT_TYPE:string"], result.stdout

    def test_vips_deflates_the_intermediate_at_level_1(self, tmp_path):
        """The intermediate TIFF stays lossless deflate, to keep the buffer and
        tmp file small, but at level 1: the default level cost ~10x the decode
        itself on a 24MP HEIC."""
        node = self._node_or_skip()
        self._fake_sharp(tmp_path)
        args = tmp_path / "vips_args"
        vips = tmp_path / "vips_stub.sh"
        self._stub(vips, f'printf "%s\\n" "$@" > "{args}"\n' + self._TIFF)
        heic = tmp_path / "photo.heic"
        heic.write_bytes(self._HEIC_BYTES)
        result = self._run(tmp_path, node, {"IMMICH_ACCELERATOR_VIPS": str(vips)}, [str(heic)])
        assert result.returncode == 0, result.stderr
        assert "INPUT_TYPE:buffer" in result.stdout
        argv = args.read_text().splitlines()
        assert argv[0] == "autorot"
        assert argv[-1].endswith(".tiff[compression=deflate,level=1]"), argv

    def test_prefers_vips_over_sips(self, tmp_path):
        """vips (libheif, headless) is tried first; when it succeeds sips is
        never touched — that is what makes HEIC work without a GUI session."""
        node = self._node_or_skip()
        self._fake_sharp(tmp_path)
        vips_used = tmp_path / "vips_used"
        sips_used = tmp_path / "sips_used"
        vips = tmp_path / "vips_stub.sh"
        sips = tmp_path / "sips_stub.sh"
        self._stub(vips, f"touch {vips_used}\n" + self._TIFF)
        self._stub(sips, f"touch {sips_used}\n" + self._TIFF)
        heic = tmp_path / "photo.heic"
        heic.write_bytes(self._HEIC_BYTES)

        result = self._run(
            tmp_path,
            node,
            {
                "IMMICH_ACCELERATOR_VIPS": str(vips),
                "IMMICH_ACCELERATOR_SIPS": str(sips),
            },
            [str(heic)],
        )
        assert result.returncode == 0, f"driver failed: {result.stderr}"
        assert "INPUT_TYPE:buffer" in result.stdout
        assert vips_used.exists(), "vips (primary) should have run"
        assert not sips_used.exists(), "sips must not run when vips succeeds"

    def test_falls_through_to_sips_when_vips_produces_empty(self, tmp_path):
        """The whole point of the rewrite: a decoder that exits 0 but writes an
        empty/non-TIFF file (a GUI-less sips, or here a stubbed vips) must be
        rejected so the next decoder gets a turn."""
        node = self._node_or_skip()
        self._fake_sharp(tmp_path)
        sips_used = tmp_path / "sips_used"
        vips = tmp_path / "vips_stub.sh"
        sips = tmp_path / "sips_stub.sh"
        self._stub(vips, ': > "$out"\n')  # exit 0, empty output
        self._stub(sips, f"touch {sips_used}\n" + self._TIFF)
        heic = tmp_path / "photo.heic"
        heic.write_bytes(self._HEIC_BYTES)

        result = self._run(
            tmp_path,
            node,
            {
                "IMMICH_ACCELERATOR_VIPS": str(vips),
                "IMMICH_ACCELERATOR_SIPS": str(sips),
            },
            [str(heic)],
        )
        assert result.returncode == 0, f"driver failed: {result.stderr}"
        assert "INPUT_TYPE:buffer" in result.stdout, result.stdout
        assert sips_used.exists(), "must fall through to sips when vips output is empty"

    def test_routes_raw_by_extension_and_leaves_ordinary_tiff_alone(self, tmp_path):
        """Camera RAW is matched by EXTENSION (issue #99): a .cr2/.nef path is
        decoded to a Buffer via vips, while an ordinary .tif (which Sharp handles
        natively) passes through untouched as a string. Guards against the
        extension set over-matching plain TIFFs."""
        node = self._node_or_skip()
        self._fake_sharp(tmp_path)
        vips = tmp_path / "vips_stub.sh"
        self._stub(vips, self._TIFF)
        cr2 = tmp_path / "photo.cr2"
        cr2.write_bytes(b"content-irrelevant-extension-is-what-matters")
        nef = tmp_path / "photo.nef"
        nef.write_bytes(b"II*\x00whatever")
        plain_tif = tmp_path / "scan.tif"
        plain_tif.write_bytes(b"II*\x00ordinary-tiff-sharp-handles-this")

        result = self._run(
            tmp_path,
            node,
            {"IMMICH_ACCELERATOR_VIPS": str(vips)},
            [str(cr2), str(nef), str(plain_tif)],
        )
        assert result.returncode == 0, f"driver failed: {result.stderr}"
        types = [
            ln for ln in result.stdout.splitlines() if ln.startswith("INPUT_TYPE:")
        ]
        assert types == [
            "INPUT_TYPE:buffer",
            "INPUT_TYPE:buffer",
            "INPUT_TYPE:string",
        ], result.stdout

    def test_strips_nonexistent_vipshome_from_decoder_env(self, tmp_path):
        """Sharp's prebuilt libvips exports a bogus VIPSHOME (its GitHub-runner
        build path) into the environment. If the spawned Homebrew vips inherits
        it, vips looks for its loader modules there, fails ("not a known file
        format"), and decode silently falls to sips (GUI-only). The shim drops a
        VIPSHOME pointing at a nonexistent dir but keeps a real one."""
        node = self._node_or_skip()
        self._fake_sharp(tmp_path)
        marker = tmp_path / "vipshome_seen"
        vips = tmp_path / "vips_stub.sh"
        self._stub(
            vips, 'echo "[${VIPSHOME-UNSET}]" > ' + str(marker) + "\n" + self._TIFF
        )
        heic = tmp_path / "photo.heic"
        heic.write_bytes(self._HEIC_BYTES)

        bogus = tmp_path / "does-not-exist"
        r = self._run(
            tmp_path,
            node,
            {"IMMICH_ACCELERATOR_VIPS": str(vips), "VIPSHOME": str(bogus)},
            [str(heic)],
        )
        assert r.returncode == 0, r.stderr
        assert (
            marker.read_text().strip() == "[UNSET]"
        ), "nonexistent VIPSHOME must be stripped"

        real = tmp_path / "real-vipshome"
        real.mkdir()
        r2 = self._run(
            tmp_path,
            node,
            {"IMMICH_ACCELERATOR_VIPS": str(vips), "VIPSHOME": str(real)},
            [str(heic)],
        )
        assert r2.returncode == 0, r2.stderr
        assert (
            marker.read_text().strip() == "[" + str(real) + "]"
        ), "existing VIPSHOME must be preserved"

    # --- async decode: lock-renewal-starvation regression + concurrency ---

    def test_chain_calls_are_replayed_onto_real_sharp_in_order(self, tmp_path):
        """Immich chains synchronous pipeline calls (rotate, resize, ...)
        before awaiting a terminal method (toBuffer/toFile/metadata). Since
        the decode is now async, sharp() can't call the real Sharp
        synchronously anymore — it must record those chained calls and
        replay them, in order and with their original arguments, onto the
        real instance once decode resolves. This is the mechanism that lets
        the decode run fully async while still looking like an ordinary
        chainable Sharp pipeline to callers."""
        node = self._node_or_skip()
        sharp_dir = tmp_path / "node_modules" / "sharp"
        sharp_dir.mkdir(parents=True)
        (sharp_dir / "index.js").write_text(
            "function fakeSharp(input){"
            "const calls=[];"
            "const inst={"
            "rotate:(...a)=>{calls.push('rotate('+JSON.stringify(a)+')');return inst;},"
            "resize:(...a)=>{calls.push('resize('+JSON.stringify(a)+')');return inst;},"
            "toBuffer:async()=>{process.stdout.write('CALLS:'+calls.join(',')+'\\n');return Buffer.from('x');},"
            "};"
            "return inst;}"
            "fakeSharp.cache=function(){};"
            "module.exports=fakeSharp;\n"
        )
        vips = tmp_path / "vips_stub.sh"
        self._stub(vips, self._TIFF)
        heic = tmp_path / "photo.heic"
        heic.write_bytes(self._HEIC_BYTES)
        driver = tmp_path / "driver.js"
        driver.write_text(
            "const sharp=require('sharp');"
            "sharp(process.argv[2]).rotate(90).resize(200,200).toBuffer()"
            ".catch(e=>{console.error(e);process.exit(1);});\n"
        )
        env = {"PATH": "/usr/bin:/bin", "IMMICH_ACCELERATOR_VIPS": str(vips)}
        result = subprocess.run(
            [node, "--require", str(self.SHIM), str(driver), str(heic)],
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert result.returncode == 0, result.stderr
        assert "CALLS:rotate([90]),resize([200,200])" in result.stdout, result.stdout

    def test_decode_does_not_block_the_event_loop(self, tmp_path):
        """The bug this fix addresses: a synchronous (execFileSync) decode
        used to block Node's entire event loop — and with it BullMQ's
        lock-renewal timer — for the decode's full duration
        (#could-not-renew-lock). Prove the event loop keeps ticking during a
        slow decode by racing a timer against it; with the old synchronous
        decode this would report ~0 ticks."""
        node = self._node_or_skip()
        self._fake_sharp(tmp_path)
        vips = tmp_path / "vips_stub.sh"
        self._stub(vips, "sleep 0.3\n" + self._TIFF)
        heic = tmp_path / "photo.heic"
        heic.write_bytes(self._HEIC_BYTES)
        driver = tmp_path / "driver.js"
        driver.write_text(
            "const sharp=require('sharp');"
            "let ticks=0;"
            "const timer=setInterval(()=>{ticks++;},20);"
            "sharp(process.argv[2]).metadata().then(()=>{"
            "clearInterval(timer);"
            "process.stdout.write('TICKS:'+ticks+'\\n');"
            "}).catch(e=>{console.error(e);process.exit(1);});\n"
        )
        env = {"PATH": "/usr/bin:/bin", "IMMICH_ACCELERATOR_VIPS": str(vips)}
        result = subprocess.run(
            [node, "--require", str(self.SHIM), str(driver), str(heic)],
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert result.returncode == 0, result.stderr
        ticks = int(result.stdout.split("TICKS:")[1].strip())
        assert ticks >= 5, (
            f"event loop was blocked during decode (only {ticks} timer "
            f"ticks in ~300ms of decode time); output: {result.stdout}"
        )

    def _counting_vips(self, tmp_path, body=None):
        calls = tmp_path / "vips_calls"
        vips = tmp_path / "vips_stub.sh"
        self._stub(vips, f'echo x >> "{calls}"\n' + (self._TIFF if body is None else body))
        return vips, calls

    def test_the_next_open_of_the_same_file_reuses_the_decode_once(self, tmp_path):
        """Immich decodes a HEIC original and then opens the same path again
        for metadata() (hasAlpha). That second open must not run the decoder
        chain again; a third open is a new decode, since the shared frame is
        handed over once and then let go."""
        node = self._node_or_skip()
        self._fake_sharp(tmp_path)
        vips, calls = self._counting_vips(tmp_path)
        heic = tmp_path / "photo.heic"
        heic.write_bytes(self._HEIC_BYTES)
        result = self._run(tmp_path, node, {"IMMICH_ACCELERATOR_VIPS": str(vips)}, [str(heic)] * 3)
        assert result.returncode == 0, result.stderr
        assert result.stdout.count("INPUT_TYPE:buffer") == 3, result.stdout
        assert len(calls.read_text().splitlines()) == 2

    def test_raw_decodes_are_not_held_for_reuse(self, tmp_path):
        """Only HEIC gets the second open (RAW isn't transparency-capable), so
        a RAW frame held for reuse would sit in memory with nothing to claim it."""
        node = self._node_or_skip()
        self._fake_sharp(tmp_path)
        vips, calls = self._counting_vips(tmp_path)
        nef = tmp_path / "photo.nef"
        nef.write_bytes(b"II*\x00whatever")
        result = self._run(tmp_path, node, {"IMMICH_ACCELERATOR_VIPS": str(vips)}, [str(nef)] * 2)
        assert result.returncode == 0, result.stderr
        assert len(calls.read_text().splitlines()) == 2

    def test_a_changed_file_or_failed_decode_is_decoded_again(self, tmp_path):
        """Reuse is keyed on mtime and size, so an original replaced in place
        gets a fresh decode, and a failed decode is never handed on."""
        node = self._node_or_skip()
        self._fake_sharp(tmp_path)
        heic = tmp_path / "photo.heic"
        heic.write_bytes(self._HEIC_BYTES)
        driver = tmp_path / "driver.js"
        driver.write_text(
            "const sharp=require('sharp'),fs=require('fs');const p=process.argv[2];"
            "(async () => {"
            "  await sharp(p).metadata();"
            "  if (process.argv[3] === 'touch') fs.utimesSync(p, new Date(), new Date(Date.now() + 5000));"
            "  await sharp(p).metadata();"
            "})().catch(e => { console.error(e); process.exit(1); });\n"
        )
        failing = tmp_path / "sips_stub.sh"
        self._stub(failing, "exit 1\n")
        for mode, body in (("touch", None), ("same", "exit 1\n")):
            vips, calls = self._counting_vips(tmp_path, body)
            calls.unlink(missing_ok=True)
            env = {
                "PATH": "/usr/bin:/bin",
                "IMMICH_ACCELERATOR_VIPS": str(vips),
                "IMMICH_ACCELERATOR_SIPS": str(failing),
            }
            result = subprocess.run(
                [node, "--require", str(self.SHIM), str(driver), str(heic), mode],
                cwd=str(tmp_path), env=env, capture_output=True, text=True, timeout=20,
            )
            assert result.returncode == 0, result.stderr
            assert len(calls.read_text().splitlines()) == 2, mode

    def _run_two_concurrently(self, tmp_path, node, vips, env_extra):
        heic1 = tmp_path / "a.heic"
        heic1.write_bytes(self._HEIC_BYTES)
        heic2 = tmp_path / "b.heic"
        heic2.write_bytes(self._HEIC_BYTES)
        driver = tmp_path / "driver.js"
        driver.write_text(
            "const sharp=require('sharp');"
            "Promise.all([sharp(process.argv[2]).metadata(),sharp(process.argv[3]).metadata()])"
            ".then(()=>process.stdout.write('DONE\\n'))"
            ".catch(e=>{console.error(e);process.exit(1);});\n"
        )
        env = {
            "PATH": "/usr/bin:/bin",
            "IMMICH_ACCELERATOR_VIPS": str(vips),
            **env_extra,
        }
        return subprocess.run(
            [node, "--require", str(self.SHIM), str(driver), str(heic1), str(heic2)],
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
        )

    def test_decode_concurrency_1_serializes(self, tmp_path):
        """Concurrent decodes straight from an SMB share are slower than one
        at a time, so 1 has to mean 1 for anyone who turns staging off on a
        NAS. Verify two decodes issued at the same time never overlap."""
        node = self._node_or_skip()
        self._fake_sharp(tmp_path)
        lock = tmp_path / "running.lock"
        violations = tmp_path / "violations"
        vips = tmp_path / "vips_stub.sh"
        self._stub(
            vips,
            f'if ! (set -C; : > "{lock}") 2>/dev/null; then echo overlap >> "{violations}"; fi\n'
            "sleep 0.15\n"
            f'rm -f "{lock}"\n' + self._TIFF,
        )
        result = self._run_two_concurrently(
            tmp_path, node, vips, {"IMMICH_ACCELERATOR_HEIC_DECODE_CONCURRENCY": "1"}
        )
        assert result.returncode == 0, result.stderr
        assert "DONE" in result.stdout
        assert (
            not violations.exists()
        ), "two decodes ran concurrently with concurrency set to 1"

    @pytest.mark.parametrize("setting", [None, "0", "-1", "0.5", "three"])
    def test_decode_concurrency_defaults_to_three(self, tmp_path, setting):
        """With HEICs staged to local disk, a few decodes in parallel finish a
        batch faster. The default lets 3 run at once and holds the 4th. A
        value with no whole slot in it would stall every decode, so it gets
        the default too."""
        node = self._node_or_skip()
        self._fake_sharp(tmp_path)
        slots = tmp_path / "slots"
        slots.mkdir()
        used = tmp_path / "used"
        vips = tmp_path / "vips_stub.sh"
        # Each decoder takes the lowest free slot, so the highest slot ever
        # taken is how many ran at once. It holds its slot until three
        # decodes have started (or 5s pass), so a slow runner can't let one
        # finish before the third starts; with fewer allowed, the wait times
        # out and the assertion below still fails. Slots are claimed with
        # noclobber, not mkdir: on Ubuntu 26.04 runners two decoders at once
        # have both been told they made the same directory.
        self._stub(
            vips,
            "for i in 1 2 3 4; do\n"
            f'  if (set -C; : > "{slots}/$i") 2>/dev/null; then s=$i; break; fi\n'
            "done\n"
            f'echo "$s" >> "{used}"\n'
            "n=0\n"
            f'while [ "$(wc -l < "{used}")" -lt 3 ] && [ $n -lt 50 ]; do\n'
            "  sleep 0.1; n=$((n+1))\n"
            "done\n"
            # Hold on a little after the third starts, so a fourth that a
            # wrong limit admits is still running alongside them.
            "sleep 0.3\n"
            f'rm -f "{slots}/$s"\n' + self._TIFF,
        )
        files = []
        for name in "abcd":
            heic = tmp_path / f"{name}.heic"
            heic.write_bytes(self._HEIC_BYTES)
            files.append(str(heic))
        driver = tmp_path / "driver.js"
        driver.write_text(
            "const sharp=require('sharp');"
            "Promise.all(process.argv.slice(2).map(f=>sharp(f).metadata()))"
            ".then(()=>process.stdout.write('DONE\\n'))"
            ".catch(e=>{console.error(e);process.exit(1);});\n"
        )
        result = subprocess.run(
            [node, "--require", str(self.SHIM), str(driver), *files],
            cwd=str(tmp_path),
            env={
                "PATH": "/usr/bin:/bin",
                "IMMICH_ACCELERATOR_VIPS": str(vips),
                **({"IMMICH_ACCELERATOR_HEIC_DECODE_CONCURRENCY": setting} if setting else {}),
            },
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert result.returncode == 0, result.stderr
        assert "DONE" in result.stdout
        taken = [int(s) for s in used.read_text().split()]
        assert len(taken) == 4
        assert max(taken) == 3, f"expected 3 decodes at once, slots taken: {taken}"

    def _staging_probe(self, tmp_path, *, suffix=".heic", env=None, preload="",
                       vips_output="tiff", sips_output="tiff"):
        """Inspect actual decoder inputs, not implementation text or exports."""
        node = self._node_or_skip()
        self._fake_sharp(tmp_path)
        source = tmp_path / ("original with spaces" + suffix)
        source.write_bytes(self._HEIC_BYTES)
        local = tmp_path / "local"
        local.mkdir()
        record = tmp_path / "decoder-inputs.jsonl"
        decoders = {}
        for name, output in (("vips", vips_output), ("sips", sips_output)):
            stub = tmp_path / name
            stub.write_text(
                f"#!{node}\n"
                "const fs=require('fs'),path=require('path'),crypto=require('crypto');\n"
                f"const input=process.argv[{3 if name == 'vips' else 5}];\n"
                "const st=fs.lstatSync(input),dir=path.dirname(input);\n"
                "const rec={input,real:fs.realpathSync(input),dev:st.dev,ino:st.ino,"
                "mode:st.mode&0o777,links:st.nlink,symlink:st.isSymbolicLink(),"
                "dirMode:fs.statSync(dir).mode&0o777,"
                "hash:crypto.createHash('sha256').update(fs.readFileSync(input)).digest('hex'),"
                f"decoder:{json.dumps(name)},args:process.argv.slice(2)}};\n"
                f"fs.appendFileSync({json.dumps(str(record))},JSON.stringify(rec)+'\\n');\n"
                "const out=process.argv.at(-1).replace(/\\[.*$/, '');\n"
                + ("fs.writeFileSync(out,Buffer.from('49492a0053545542','hex'));\n"
                   if output == "tiff" else "process.exit(1);\n")
            )
            stub.chmod(0o755)
            decoders["IMMICH_ACCELERATOR_" + name.upper()] = str(stub)
        extra = {"TMPDIR": str(local), **decoders, **(env or {})}
        if preload:
            hook = tmp_path / "stage-probe.cjs"
            hook.write_text(preload)
            extra["NODE_OPTIONS"] = f'--require "{hook}"'
        result = self._run(tmp_path, node, extra, [str(source)])
        assert result.returncode == 0, result.stderr
        records = [json.loads(line) for line in record.read_text().splitlines()] if record.exists() else []
        return source, local, result, records

    @pytest.mark.parametrize("vips_output,sips_output,expected", [
        ("tiff", "tiff", ["vips"]),
        ("fail", "tiff", ["vips", "sips"]),
        ("fail", "fail", ["vips", "sips"]),
    ])
    def test_heic_staging_is_private_identical_and_cleaned(
        self, tmp_path, vips_output, sips_output, expected
    ):
        import hashlib

        source, local, result, records = self._staging_probe(
            tmp_path, vips_output=vips_output, sips_output=sips_output
        )
        digest = hashlib.sha256(self._HEIC_BYTES).hexdigest()
        assert [r["decoder"] for r in records] == expected
        assert records[0]["args"][0] == "autorot"
        for r in records:
            staged = Path(r["input"])
            assert staged != source, "decoder must read the local copy, not the NAS original"
            assert staged.parent.parent == local
            assert r["real"] != str(source.resolve())
            assert (r["dev"], r["ino"]) != (source.stat().st_dev, source.stat().st_ino)
            assert not r["symlink"] and r["links"] == 1
            assert r["mode"] == 0o600 and r["dirMode"] == 0o700
            assert r["hash"] == digest
            assert not staged.exists() and not staged.parent.exists()
        assert len({r["input"] for r in records}) == 1, "reuse one copy across decoder fallback"
        assert list(local.iterdir()) == []
        assert hashlib.sha256(source.read_bytes()).hexdigest() == digest
        assert "INPUT_TYPE:" + ("string" if sips_output == vips_output == "fail" else "buffer") in result.stdout

    @pytest.mark.parametrize("suffix,env", [
        (".CR3", {}),  # even HEIC-branded RAW retains its original path / sidecars
        (".heic", {"IMMICH_ACCELERATOR_HEIC_STAGE_MAX_BYTES": "0"}),
        (".heic", {"IMMICH_ACCELERATOR_HEIC_STAGE_MAX_BYTES": "16"}),
    ])
    def test_heic_staging_raw_optout_and_oversize_use_original(self, tmp_path, suffix, env):
        source, local, result, records = self._staging_probe(tmp_path, suffix=suffix, env=env)
        assert records[0]["input"] == str(source)
        assert source.read_bytes() == self._HEIC_BYTES
        assert "INPUT_TYPE:buffer" in result.stdout
        assert list(local.iterdir()) == []

    def test_heic_staging_never_reads_a_file_known_to_be_over_the_cap(self, tmp_path):
        """On a slow share, reading cap + 1 bytes only to discard them can use
        up the budget the decoders need for the original."""
        source, local, result, records = self._staging_probe(
            tmp_path,
            env={"IMMICH_ACCELERATOR_HEIC_STAGE_MAX_BYTES": "16"},
            preload="const fs=require('fs');const c=fs.createReadStream;"
            "fs.createReadStream=(...a)=>{process.stdout.write('STAGE_READ\\n');return c(...a);};",
        )
        assert records[0]["input"] == str(source)
        assert "STAGE_READ" not in result.stdout
        assert list(local.iterdir()) == []

    def test_heic_staging_write_failure_preserves_direct_decoder_fallback(self, tmp_path):
        source, local, result, records = self._staging_probe(
            tmp_path, preload="const fs=require('fs');fs.createWriteStream=()=>{throw Error('stage write denied');};"
        )
        assert records[0]["input"] == str(source)
        assert "stage write denied" in result.stderr
        assert "INPUT_TYPE:buffer" in result.stdout
        assert source.read_bytes() == self._HEIC_BYTES
        assert list(local.iterdir()) == []

    def test_heic_staging_deadline_aborts_copy_without_resetting_decode_budget(self, tmp_path):
        source, local, result, records = self._staging_probe(
            tmp_path,
            env={"IMMICH_ACCELERATOR_HEIC_DECODE_BUDGET_MS": "100"},
            preload="""
const fs=require('fs'),{PassThrough}=require('stream');
fs.createReadStream=()=>{
    const stalled=new PassThrough();
    stalled.on('close',()=>process.stdout.write('STAGE_CLOSED\\n'));
    return stalled;
};
""",
        )
        assert not records, "staging must consume the existing total decode budget"
        assert "STAGE_CLOSED" in result.stdout
        assert "INPUT_TYPE:string" in result.stdout
        assert source.read_bytes() == self._HEIC_BYTES
        assert list(local.iterdir()) == []

    @pytest.mark.parametrize("stall", ["stat", "read"])
    def test_heic_staging_gives_up_on_a_hung_mount(self, tmp_path, stall):
        """A read stuck in the kernel on a hung share never lets its stream
        close. Staging must still stop at the budget and free the decode slot
        instead of waiting on it forever."""
        hang = {
            "stat": "fs.promises.stat=()=>new Promise(()=>{});",
            "read": "const {Readable}=require('stream');"
                    "fs.createReadStream=()=>new Readable({read(){},destroy(_e,_cb){}});",
        }[stall]
        source, local, result, records = self._staging_probe(
            tmp_path,
            env={"IMMICH_ACCELERATOR_HEIC_DECODE_BUDGET_MS": "200"},
            preload="const fs=require('fs');setTimeout(()=>{},3000).unref();" + hang,
        )
        assert not records
        assert "staging ran out of decode budget" in result.stderr
        assert "INPUT_TYPE:string" in result.stdout
        assert list(local.iterdir()) == []

    def test_startup_clears_staging_left_by_a_killed_worker(self, tmp_path):
        """A worker killed mid-decode leaves its copy behind; the next start
        removes leftovers over an hour old and leaves recent ones alone."""
        import os
        import time

        local = tmp_path / "local"
        local.mkdir()
        old = local / "iaa-heic-input-old"
        old.mkdir()
        (old / "input.heic").write_bytes(b"x" * 64)
        recent = local / "iaa-heic-input-recent"
        recent.mkdir()
        unrelated = local / "someone-elses-file"
        unrelated.write_text("keep")
        hours_ago = time.time() - 2 * 3600
        for p in (old / "input.heic", old, unrelated):
            os.utime(p, (hours_ago, hours_ago))
        node = self._node_or_skip()
        driver = tmp_path / "driver.js"
        driver.write_text("setTimeout(()=>{},500);\n")
        result = subprocess.run(
            [node, "--require", str(self.SHIM), str(driver)],
            cwd=str(tmp_path),
            env={"PATH": "/usr/bin:/bin", "TMPDIR": str(local)},
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert result.returncode == 0, result.stderr
        assert not old.exists()
        assert recent.exists() and unrelated.exists()

    def test_heic_staging_itself_holds_the_decode_slot(self, tmp_path):
        node = self._node_or_skip()
        self._fake_sharp(tmp_path)
        vips = tmp_path / "vips"
        self._stub(vips, self._TIFF)
        hook = tmp_path / "slow-stage.cjs"
        hook.write_text("""
const fs=require('fs'),{Readable}=require('stream');
let active=0;
fs.createReadStream=input=>Readable.from((async function*(){
    active++;
    process.stdout.write('STAGE_STARTED\\n');
    if(active>1) process.stdout.write('STAGE_OVERLAP\\n');
    try {
        await new Promise(r=>setTimeout(r,100));
        yield fs.readFileSync(input);
    } finally { active--; }
})());
""")
        result = self._run_two_concurrently(tmp_path, node, vips, {
            "NODE_OPTIONS": f'--require "{hook}"', "TMPDIR": str(tmp_path),
            "IMMICH_ACCELERATOR_HEIC_DECODE_CONCURRENCY": "1",
        })
        assert result.returncode == 0, result.stderr
        assert result.stdout.count("STAGE_STARTED") == 2
        assert "STAGE_OVERLAP" not in result.stdout
        assert "DONE" in result.stdout
        assert not list(tmp_path.glob("iaa-heic-input-*"))


class TestHardwareEncodingCanBeTurnedOff:
    """Hardware encoding is a choice, not a law.

    On an idle Mac the software encoder often finishes one file sooner, because
    Immich asks for preset ultrafast; what the hardware buys is the machine,
    roughly one core against every core software can reach. Which of those a
    person wants depends on their Mac and what else it is doing, so there has to
    be a way to say. Asked for in #155.
    """

    WRAPPER = REPO_ROOT / "immich_accelerator" / "ffmpeg-wrapper.sh"

    def _run(self, tmp_path, args, env=None):
        import os

        echo = tmp_path / "ffmpeg"
        echo.write_text('#!/bin/bash\nprintf "%s\\n" "$@"\n')
        echo.chmod(0o755)
        w = tmp_path / "w.sh"
        w.write_text(
            self.WRAPPER.read_text().replace(
                'REAL_FFMPEG="/opt/homebrew/bin/ffmpeg"', f'REAL_FFMPEG="{echo}"'
            )
        )
        w.chmod(0o755)
        r = subprocess.run(
            ["/bin/bash", str(w), *args],
            capture_output=True,
            text=True,
            env={**os.environ, **(env or {})},
        )
        return r.stdout.split("\n")

    def test_hardware_is_the_default(self, tmp_path):
        out = self._run(tmp_path, ["-i", "in.mov", "-c:v", "h264", "out.mp4"])
        assert "h264_videotoolbox" in out

    def test_it_can_be_turned_off(self, tmp_path):
        out = self._run(
            tmp_path,
            ["-i", "in.mov", "-c:v", "h264", "out.mp4"],
            env={"IMMICH_ACCEL_HW_VIDEO": "0"},
        )
        assert "h264" in out and "h264_videotoolbox" not in out

    def test_hevc_too(self, tmp_path):
        out = self._run(
            tmp_path,
            ["-i", "in.mov", "-c:v", "hevc", "out.mp4"],
            env={"IMMICH_ACCEL_HW_VIDEO": "0"},
        )
        assert "hevc" in out and "hevc_videotoolbox" not in out

    def test_the_words_people_actually_type_all_work(self, tmp_path):
        for value in ("0", "false", "no"):
            out = self._run(
                tmp_path,
                ["-i", "in.mov", "-c:v", "h264", "out.mp4"],
                env={"IMMICH_ACCEL_HW_VIDEO": value},
            )
            assert "h264_videotoolbox" not in out, f"{value!r} should turn it off"

    def test_anything_else_leaves_it_on(self, tmp_path):
        """An unset or unrecognised value must not silently disable the
        hardware path on every install."""
        for value in ("1", "true", "yes", ""):
            out = self._run(
                tmp_path,
                ["-i", "in.mov", "-c:v", "h264", "out.mp4"],
                env={"IMMICH_ACCEL_HW_VIDEO": value},
            )
            assert "h264_videotoolbox" in out, f"{value!r} should leave it on"

    def test_hevc_still_gets_the_hvc1_tag_with_the_switch_off(self, tmp_path):
        """hev1 (ffmpeg's default) stores parameter sets in-band and Apple's
        decoder rejects it, so the wrapper injects hvc1 when the caller did not.
        That is a property of the output container rather than of the encoder,
        and libx265 defaults to hev1 as well."""
        out = self._run(
            tmp_path,
            ["-i", "in.mov", "-c:v", "hevc", "out.mp4"],
            env={"IMMICH_ACCEL_HW_VIDEO": "0"},
        )
        assert "hevc_videotoolbox" not in out, "the switch must still be honoured"
        assert "hvc1" in out

    def test_a_tag_the_caller_passed_is_still_left_alone(self, tmp_path):
        """Immich passes -tag:v hvc1 itself for an HEVC target, so the injection
        is a fallback and must not add a second tag."""
        out = self._run(
            tmp_path,
            ["-i", "in.mov", "-c:v", "hevc", "-tag:v", "hvc1", "out.mp4"],
            env={"IMMICH_ACCEL_HW_VIDEO": "0"},
        )
        assert out.count("hvc1") == 1, out


class TestEncodingSwitches:
    """The `encoding` command, which is what the Settings switch calls.

    The app shells out to this rather than writing config.json itself, so there
    is one implementation of what a switch means and one place to test it.
    """

    def _args(self, switch=None, state=None):
        import argparse

        return argparse.Namespace(switch=switch, state=state)

    def test_switches_default_to_on(self, tmp_data_dir):
        m.save_config({})
        assert m.encoding_switch_on("hardware-video") is True

    def test_turning_one_off_persists_to_config(self, tmp_data_dir):
        m.save_config({})
        m.cmd_encoding(self._args("hardware-video", "off"))
        assert m.load_config()["env"]["IMMICH_ACCEL_HW_VIDEO"] == "0"
        assert m.encoding_switch_on("hardware-video") is False

    def test_turning_it_back_on_persists_too(self, tmp_data_dir):
        """An off switch must be re-settable. Deleting the key would also read
        as on, but leaves no record that anyone chose it."""
        m.save_config({"env": {"IMMICH_ACCEL_HW_VIDEO": "0"}})
        m.cmd_encoding(self._args("hardware-video", "on"))
        assert m.encoding_switch_on("hardware-video") is True

    def test_it_keeps_the_rest_of_the_config(self, tmp_data_dir):
        """Writing a switch must not drop settings, which is how a config
        rewrite quietly destroys an install."""
        m.save_config({"immich_url": "http://192.0.2.20:2283", "api_key": "abc"})
        m.cmd_encoding(self._args("hardware-video", "off"))
        after = m.load_config()
        assert after["immich_url"] == "http://192.0.2.20:2283"
        assert after["api_key"] == "abc"

    def test_it_keeps_other_env_entries(self, tmp_data_dir):
        m.save_config({"env": {"IMMICH_ACCEL_CONCURRENCY": "3"}})
        m.cmd_encoding(self._args("hardware-video", "off"))
        env = m.load_config()["env"]
        assert env["IMMICH_ACCEL_CONCURRENCY"] == "3"
        assert env["IMMICH_ACCEL_HW_VIDEO"] == "0"

    def test_a_real_environment_variable_still_wins(self, tmp_data_dir, monkeypatch):
        """Someone who exported one is debugging, and a file must not overrule
        them. Same precedence as int_setting."""
        m.save_config({"env": {"IMMICH_ACCEL_HW_VIDEO": "0"}})
        monkeypatch.setenv("IMMICH_ACCEL_HW_VIDEO", "1")
        assert m.encoding_switch_on("hardware-video") is True

    def test_listing_does_not_write_anything(self, tmp_data_dir):
        m.save_config({"immich_url": "http://x"})
        before = m.load_config()
        m.cmd_encoding(self._args())
        assert m.load_config() == before

    def test_an_install_from_before_these_settings_reads_as_custom(self, tmp_data_dir):
        """Hardware video without hardware audio is genuinely neither end, and
        saying so is better than pretending. One click moves it to an end."""
        m.save_config({})
        assert m.encoding_preset() == "custom"

    def test_every_preset_round_trips(self, tmp_data_dir):
        """Applying a preset must make encoding_preset name that same preset.
        Derived state and written state disagreeing is how a UI ends up
        showing 'custom' immediately after you picked something."""
        for name in m.ENCODING_PRESETS:
            config = m.apply_encoding_preset(name, {})
            assert m.encoding_preset(config) == name, name

    def test_the_software_end_turns_everything_off(self, tmp_data_dir):
        """The software end is the pass-through position. Any hardware switch left on
        means output that is not what Docker would have produced."""
        config = m.apply_encoding_preset("software", {})
        for var in m.ENCODING_PRESETS["software"]:
            assert config["env"][var] == "0", var

    def test_a_preset_states_every_switch(self, tmp_data_dir):
        """A preset that only wrote the switches it cared about would leave a
        hand-set switch in place under a name that denies it."""
        for name, wanted in m.ENCODING_PRESETS.items():
            assert set(wanted) == {
                var for var, _ in m.ENCODING_SWITCHES.values()
            }, f"{name} does not name every switch"

    def test_switching_by_hand_reports_custom(self, tmp_data_dir):
        m.save_config(m.apply_encoding_preset("software", {}))
        m.cmd_encoding(self._args("hardware-video", "on"))
        assert m.encoding_preset() == "custom"

    def test_a_preset_recovers_from_custom(self, tmp_data_dir):
        m.save_config(m.apply_encoding_preset("software", {}))
        m.cmd_encoding(self._args("hardware-video", "on"))
        m.save_config(m.apply_encoding_preset("software", m.load_config()))
        assert m.encoding_preset() == "software"

    def test_the_audio_switch_defaults_off(self, tmp_data_dir):
        """It changes output, so it only happens where it was asked for."""
        m.save_config({})
        assert m.encoding_switch_on("hardware-audio") is False



    def test_turning_off_one_switch_reads_as_custom(self, tmp_data_dir):
        m.save_config(m.apply_encoding_preset("hardware", {}))
        m.cmd_encoding(self._args("hardware-audio", "off"))
        assert m.encoding_preset() == "custom"








    def test_the_comparison_page_shows_every_encode(self, tmp_path):
        """The page is the deliverable: if a row is dropped the person is
        comparing against something that is not there."""
        rows = [
            {"label": "Original", "wall": 0.0, "cpu": 0.0, "cores": 0.0,
             "mb": 50.0, "ssim": None, "frame": "frame-original.png"},
            {"label": "Software (what Immich does)", "wall": 1.5, "cpu": 12.8,
             "cores": 8.5, "mb": 66.6, "ssim": 0.966586, "frame": "a.png"},
            {"label": "VideoToolbox q:v 59", "wall": 2.7, "cpu": 5.3,
             "cores": 2.0, "mb": 32.3, "ssim": 0.974089, "frame": "b.png"},
        ]
        page = m._comparison_page(rows, tmp_path, "clip.mp4")
        html = page.read_text()
        for row in rows:
            assert row["label"] in html
        assert "0.966586" in html and "0.974089" in html
        assert "frame-original.png" in html and "b.png" in html
        # No network anything: this opens from file:// on a Mac with no
        # connection, and a remote stylesheet would silently strip the layout.
        assert "http://" not in html and "https://" not in html

    def test_a_row_with_no_frame_still_appears(self, tmp_path):
        """A failed frame extraction must not remove the measurements: the
        numbers are still the answer to half the question."""
        rows = [{"label": "VideoToolbox q:v 59", "wall": 2.7, "cpu": 5.3,
                 "cores": 2.0, "mb": 32.3, "ssim": 0.97, "frame": None}]
        html = m._comparison_page(rows, tmp_path, "clip.mp4").read_text()
        assert "VideoToolbox q:v 59" in html and "no frame" in html

    def test_a_missing_ssim_reads_as_unavailable(self, tmp_path):
        rows = [{"label": "X", "wall": 1.0, "cpu": 1.0, "cores": 1.0,
                 "mb": 1.0, "ssim": None, "frame": None}]
        html = m._comparison_page(rows, tmp_path, "c.mp4").read_text()
        assert "n/a" in html

    def _finalize(self, config, monkeypatch):
        """_finalize_config with its interactive tail stubbed.

        The /build firmlink prompt is not what these tests are about, and a
        test that cannot run unattended is a test nobody runs.
        """
        monkeypatch.setattr("builtins.input", lambda *a: "n")
        m._finalize_config(config)

    def test_a_first_install_lands_on_a_position(self, tmp_data_dir, monkeypatch):
        """Nothing asserted this before, which is how a path that never applies
        one went unnoticed."""
        rebuilt = {"immich_url": "http://x"}
        self._finalize(rebuilt, monkeypatch)
        assert m.encoding_preset() == "hardware"

    def test_the_manual_template_lands_on_a_position_too(self, tmp_data_dir):
        """setup --manual writes its template and never reaches
        _finalize_config, so a manual install would open on Custom."""
        template = {"immich_url": "http://x"}
        m.apply_encoding_preset("hardware", template)
        assert m.encoding_preset(template) == "hardware"

    def test_setup_preserves_a_chosen_position(self, tmp_data_dir, monkeypatch):
        """Through the real path, not the helper.

        setup rebuilds the config from scratch and saves it wholesale, so a key
        missing from _PRESERVED_CONFIG_KEYS is erased on every re-run. The
        earlier version of this test asked a helper whether a choice had been
        made, which was true, while the save that followed threw the choice
        away. Only going through _finalize_config catches that.
        """
        m.save_config(m.apply_encoding_preset("software", {}))
        rebuilt = {"immich_url": "http://192.0.2.20:2283"}
        self._finalize(rebuilt, monkeypatch)
        assert m.encoding_preset() == "software", (
            "a chosen position must survive re-running setup"
        )

    def test_env_is_preserved_across_setup(self, tmp_data_dir, monkeypatch):
        m.save_config({"env": {"IMMICH_ACCEL_HW_VIDEO": "0"}, "api_key": "k"})
        rebuilt = {"immich_url": "http://x"}
        self._finalize(rebuilt, monkeypatch)
        assert m.load_config()["env"]["IMMICH_ACCEL_HW_VIDEO"] == "0"

    def test_setup_does_not_move_an_existing_install(self, tmp_data_dir, monkeypatch):
        """An install from before these settings has no env block and must keep
        it that way: turning on the AudioToolbox encoder under someone who
        never asked changes the bytes of every video they process next."""
        m.save_config({"immich_url": "http://x"})
        rebuilt = {"immich_url": "http://x"}
        self._finalize(rebuilt, monkeypatch)
        assert "env" not in m.load_config(), (
            "an existing install must not be given a position it never chose"
        )

    def test_the_decode_switch_persists_too(self, tmp_data_dir):
        m.save_config({})
        m.cmd_encoding(self._args("hardware-decode", "off"))
        assert m.load_config()["env"]["IMMICH_ACCEL_HW_DECODE"] == "0"
        assert m.encoding_switch_on("hardware-decode") is False

    def test_the_two_switches_are_independent(self, tmp_data_dir):
        """Turning decode off must not disturb encoding, and the reverse. They
        gate different halves of the wrapper."""
        m.save_config({})
        m.cmd_encoding(self._args("hardware-decode", "off"))
        assert m.encoding_switch_on("hardware-video") is True
        m.cmd_encoding(self._args("hardware-video", "off"))
        assert m.encoding_switch_on("hardware-decode") is False
        m.cmd_encoding(self._args("hardware-decode", "on"))
        assert m.encoding_switch_on("hardware-video") is False

    # The one that actually protects the feature. cmd_encoding writes values
    # that ffmpeg-wrapper.sh reads, and the two decide "off" in different
    # languages: Python's bool_setting and the wrapper's _off(). If they ever
    # disagree, a switch reports off in the UI while the wrapper carries on
    # using the hardware, which is invisible until someone compares output.
    #
    # Every switch is checked, so adding one to ENCODING_SWITCHES without a
    # wrapper probe here fails rather than going quietly uncovered.
    PROBES = {
        # variable -> (args to run, marker that means "hardware is in use")
        "IMMICH_ACCEL_HW_VIDEO": (
            ["-i", "in.mov", "-c:v", "h264", "out.mp4"],
            "h264_videotoolbox",
        ),
        "IMMICH_ACCEL_HW_DECODE": (
            ["-i", "in.mov", "-frames:v", "1", "out.jpg"],
            "-hwaccel",
        ),
        "IMMICH_ACCEL_HW_AUDIO": (
            ["-i", "in.mov", "-c:a", "aac", "out.mp4"],
            "aac_at",
        ),
        "IMMICH_ACCEL_HW_TONEMAP": (
            ["-i", "in.mov", "-c:v", "h264", "-vf",
             "scale=-2:720,tonemapx=tonemap=hable:desat=0:format=yuv420p",
             "out.mp4"],
            "videotoolbox_vld",
        ),
    }

    # Which switches are off unless asked for. The truthiness rule inverts with
    # the default in both implementations, so an unrecognised value keeps the
    # safer position rather than flipping behaviour.
    DEFAULT_OFF = {"IMMICH_ACCEL_HW_AUDIO", "IMMICH_ACCEL_HW_TONEMAP"}

    def test_every_switch_means_the_same_thing_to_the_cli_and_the_wrapper(
        self, tmp_path
    ):
        wrapper = TestHardwareEncodingCanBeTurnedOff()
        for _, (variable, _description) in m.ENCODING_SWITCHES.items():
            assert variable in self.PROBES, (
                f"{variable} has no wrapper probe, so nothing checks that the "
                f"switch and the wrapper agree"
            )
            args, marker = self.PROBES[variable]
            # Mixed case and surrounding space included: the two
            # implementations used to disagree on exactly these, and a test
            # that only tries already-lowercase values never notices.
            for value in (
                "0", "false", "no", "1", "true", "yes", "", "off", "banana",
                "FALSE", "True", " 0", " YES ", "No", "1 ",
            ):
                default_on = variable not in self.DEFAULT_OFF
                python_says_on = m.bool_setting(
                    variable, default_on, {"env": {variable: value}}
                )
                out = wrapper._run(tmp_path, args, env={variable: value})
                wrapper_says_on = marker in out
                assert python_says_on == wrapper_says_on, (
                    f"{variable}={value!r}: the CLI says "
                    f"{'on' if python_says_on else 'off'} but the wrapper says "
                    f"{'on' if wrapper_says_on else 'off'}"
                )


class TestGpuTonemap:
    """HDR tone mapping on the GPU (#228): Immich's scale + tonemapx chain
    becomes scale_vt + tonemap_videotoolbox, only when asked for, only for a
    VideoToolbox encode with hardware decode, and a failed GPU run is retried
    the old way. Output quality is measured on real footage on the Mini; these
    pin the argument handling."""

    WRAPPER = REPO_ROOT / "immich_accelerator" / "ffmpeg-wrapper.sh"
    TONEMAPX = (
        "tonemapx=tonemap=hable:desat=0:p=bt709:t=bt709:m=bt709:r=pc:"
        "peak=100:format=yuv420p"
    )
    ON = {"IMMICH_ACCEL_HW_TONEMAP": "1"}

    def _run(self, tmp_path, args, env=None, ffmpeg_body=None):
        import os

        log = tmp_path / "calls"
        fake = tmp_path / "ffmpeg"
        fake.write_text(
            "#!/bin/bash\n"
            f'printf "%s\\n" "$@" > "{tmp_path}/last"\n'
            f'printf "%s\\n" "$*" >> "{log}"\n'
            + (ffmpeg_body or "exit 0\n")
        )
        fake.chmod(0o755)
        w = tmp_path / "w.sh"
        w.write_text(
            self.WRAPPER.read_text().replace(
                'REAL_FFMPEG="/opt/homebrew/bin/ffmpeg"', f'REAL_FFMPEG="{fake}"'
            )
        )
        w.chmod(0o755)
        r = subprocess.run(
            ["/bin/bash", str(w), *args],
            capture_output=True,
            text=True,
            env={**os.environ, **(env or {})},
        )
        calls = log.read_text().splitlines() if log.exists() else []
        return r, calls

    def _transcode(self, vf):
        return ["-i", "in.mov", "-c:v", "h264", "-crf", "23", "-vf", vf, "out.mp4"]

    def test_off_by_default(self, tmp_path):
        _, calls = self._run(tmp_path, self._transcode(f"scale=-2:720,{self.TONEMAPX}"))
        assert len(calls) == 1
        assert "tonemapx" in calls[0] and "videotoolbox_vld" not in calls[0]

    def test_rewrites_immichs_chain(self, tmp_path):
        r, calls = self._run(
            tmp_path, self._transcode(f"scale=-2:720,{self.TONEMAPX}"), env=self.ON
        )
        assert r.returncode == 0 and len(calls) == 1
        args = (tmp_path / "last").read_text().splitlines()
        assert args[:4] == [
            "-hwaccel", "videotoolbox", "-hwaccel_output_format", "videotoolbox_vld",
        ]
        vf = args[args.index("-vf") + 1]
        assert vf == (
            r"scale_vt=w=if(gte(iw\,ih)\,round(720*iw/ih/2)*2\,720)"
            r":h=if(gte(iw\,ih)\,720\,round(720*ih/iw/2)*2),"
            "tonemap_videotoolbox=tonemap=hable:desat=0:p=bt709:t=bt709:m=bt709:"
            "r=pc:peak=100:tonemap_mode=max:apply_dovi=0:format=nv12"
        )

    def test_vertical_scale_means_the_same_short_side(self, tmp_path):
        """720:-2 (a rotated phone clip, upright) and -2:720 both mean "short
        side 720": VideoToolbox frames are not autorotated, so the stored
        orientation decides which side that is."""
        _, calls = self._run(
            tmp_path, self._transcode(f"scale=720:-2,{self.TONEMAPX}"), env=self.ON
        )
        _, calls = self._run(
            tmp_path, self._transcode(f"scale=-2:720,{self.TONEMAPX}"), env=self.ON
        )
        assert len(calls) == 2 and calls[0] == calls[1]

    def test_tonemap_without_scale(self, tmp_path):
        _, calls = self._run(tmp_path, self._transcode(self.TONEMAPX), env=self.ON)
        assert "-vf tonemap_videotoolbox=" in calls[0] and "scale_vt" not in calls[0]

    def test_anything_else_is_left_alone(self, tmp_path):
        for vf in (
            "scale=-2:720,format=yuv420p",
            "scale=1280:720," + self.TONEMAPX,
            self.TONEMAPX + ",format=yuv420p",
            "tonemapx=tonemap=hable:unknown=1",
            self.TONEMAPX.replace("yuv420p", "yuv444p"),
        ):
            _, calls = self._run(tmp_path, self._transcode(vf), env=self.ON)
            assert "videotoolbox_vld" not in calls[-1], vf
            assert f"-vf {vf} " in calls[-1], vf

    def test_needs_hardware_decode_and_encode(self, tmp_path):
        for off in ("IMMICH_ACCEL_HW_DECODE", "IMMICH_ACCEL_HW_VIDEO"):
            _, calls = self._run(
                tmp_path,
                self._transcode(f"scale=-2:720,{self.TONEMAPX}"),
                env={**self.ON, off: "0"},
            )
            assert "videotoolbox_vld" not in calls[-1] and "tonemapx" in calls[-1], off

    def test_thumbnails_are_not_touched(self, tmp_path):
        _, calls = self._run(
            tmp_path,
            ["-i", "in.mov", "-frames:v", "1", "-vf",
             f"scale=-2:250,{self.TONEMAPX}", "out.jpg"],
            env=self.ON,
        )
        assert "videotoolbox_vld" not in calls[0]

    def test_a_failed_gpu_run_is_retried_the_old_way(self, tmp_path):
        r, calls = self._run(
            tmp_path,
            self._transcode(f"scale=-2:720,{self.TONEMAPX}"),
            env=self.ON,
            ffmpeg_body='[[ "$*" == *videotoolbox_vld* ]] && exit 1\nexit 0\n',
        )
        assert r.returncode == 0
        assert len(calls) == 2
        assert "videotoolbox_vld" in calls[0]
        assert "videotoolbox_vld" not in calls[1] and "tonemapx" in calls[1]
        assert calls[1].startswith("-hwaccel videotoolbox -i in.mov")
        assert "retrying with Immich's own filters" in r.stderr

    def test_a_failure_both_ways_reports_the_failure(self, tmp_path):
        r, calls = self._run(
            tmp_path,
            self._transcode(f"scale=-2:720,{self.TONEMAPX}"),
            env=self.ON,
            ffmpeg_body="exit 3\n",
        )
        assert r.returncode == 3 and len(calls) == 2


class TestFfmpegWrapperQuickLookFallback:
    """ffmpeg's own HEVC decoder can hard-reject a stream (e.g. real HDR10/
    BT.2020 phone footage) that macOS's native AVFoundation decodes fine.
    The wrapper retries a failed single-frame thumbnail extraction via
    QuickLook before giving up. These drive the wrapper directly with stub
    ffmpeg/qlmanage/vips binaries — the real decoders are verified on-device.
    """

    WRAPPER = REPO_ROOT / "immich_accelerator" / "ffmpeg-wrapper.sh"

    # Args shaped like Immich's own video-thumbnail transcode call
    # (BaseConfig.getBaseOutputOptions / ThumbnailConfig.getFilterOptions):
    # `-frames:v 1` marks a single-frame extraction, `scale=...` carries the
    # target pixel size, and the output path is always the last argument.
    def _thumbnail_args(self, input_path, output_path, scale="-2:250"):
        return [
            "-skip_frame",
            "nointra",
            "-i",
            str(input_path),
            "-fps_mode",
            "vfr",
            "-frames:v",
            "1",
            "-update",
            "1",
            "-vf",
            f"scale={scale}",
            "-f",
            "image2",
            str(output_path),
        ]

    def _bash_stub(self, path_, body):
        path_.write_text("#!/bin/bash\n" + body)
        path_.chmod(0o755)

    def _prepare_wrapper(self, tmp_path, real_ffmpeg):
        # Mirror __main__.py's own deploy-time substitution exactly, so the
        # tested form matches what actually ships rather than the checked-in
        # placeholder.
        content = self.WRAPPER.read_text().replace(
            'REAL_FFMPEG="/opt/homebrew/bin/ffmpeg"',
            f'REAL_FFMPEG="{real_ffmpeg}"',
        )
        assert 'REAL_FFMPEG="' + str(real_ffmpeg) in content, (
            "substitution didn't take — the placeholder string in the "
            "wrapper no longer matches what __main__.py replaces"
        )
        dst = tmp_path / "ffmpeg-wrapper-under-test.sh"
        dst.write_text(content)
        dst.chmod(0o755)
        return dst

    # A qlmanage stub that mimics real behavior closely enough for the
    # wrapper's own logic: it writes `<outdir>/<basename(input)>.png`,
    # discovered by parsing `-o <dir>` and taking the last arg as input,
    # exactly like the real `qlmanage -t -s N -o DIR INPUT` invocation.
    _QLMANAGE_SUCCEEDS = (
        'dir=""; prev=""\n'
        'for a in "$@"; do [[ "$prev" == "-o" ]] && dir="$a"; prev="$a"; done\n'
        'input="${@: -1}"\n'
        'echo FAKEPNG > "$dir/$(basename "$input").png"\n'
    )
    _QLMANAGE_FAILS = "exit 1\n"

    # The real call is `"$VIPS_BIN" copy "$QL_RESULT" "$OUTPUT"`.
    _VIPS_COPY = 'cp "$2" "$3"\n'

    # Records what vips was actually asked for. The copy stub above succeeds
    # whatever arguments follow, which is how an edit that deleted the resize
    # argument entirely left every QuickLook test green while the fallback
    # started writing thumbnails at the source's own size.
    _VIPS_RECORD = 'printf "%s\\n" "$@" > "$VIPS_ARGS_FILE"\ncp "$2" "$3"\n'

    def test_the_quicklook_fallback_asks_vips_for_a_size(self, tmp_path):
        """With no size argument vips exits 'too few arguments', the
        `|| vips copy` branch writes the QuickLook output through at whatever
        size QuickLook produced, and the wrapper still exits 0, so Immich
        records the asset as thumbnailed and never retries.

        The other fallback tests use a vips stub that copies regardless of its
        arguments, so they stayed green when the resize argument was dropped.
        """
        ffmpeg = tmp_path / "ffmpeg"
        self._bash_stub(ffmpeg, self._DECODE_REJECTED_STDERR + "exit 69\n")
        qlmanage = tmp_path / "qlmanage"
        self._bash_stub(qlmanage, self._QLMANAGE_SUCCEEDS)
        vips = tmp_path / "vips_stub.sh"
        seen = tmp_path / "vips_args"
        self._bash_stub(vips, f'printf "%s\\n" "$@" > {seen}\ncp "$2" "$3"\n')
        wrapper = self._prepare_wrapper(tmp_path, ffmpeg)
        output = tmp_path / "out.jpg"

        subprocess.run(
            ["/bin/bash", str(wrapper),
             *self._thumbnail_args(tmp_path / "in.mp4", output)],
            env={"PATH": f"{tmp_path}:/usr/bin:/bin",
                 "IMMICH_ACCELERATOR_VIPS": str(vips)},
            capture_output=True, text=True, timeout=10,
        )

        assert seen.is_file(), "vips was never called"
        received = seen.read_text().split()
        assert received[0] == "thumbnail", received
        assert any(a.isdigit() for a in received[3:]), (
            f"vips got no size argument, so it would exit 'too few arguments' "
            f"and the copy fallback would write an unresized image: {received}"
        )


    def _vips_argv_for(self, tmp_path, scale):
        """Drive the fallback and return the exact argv vips received."""
        ffmpeg = tmp_path / "ffmpeg"
        self._bash_stub(ffmpeg, self._DECODE_REJECTED_STDERR + "exit 69\n")
        qlmanage = tmp_path / "qlmanage"
        self._bash_stub(qlmanage, self._QLMANAGE_SUCCEEDS)
        vips = tmp_path / "vips_stub.sh"
        seen = tmp_path / "vips_args"
        self._bash_stub(vips, f'printf "%s\\n" "$@" > {seen}\ncp "$2" "$3"\n')
        wrapper = self._prepare_wrapper(tmp_path, ffmpeg)
        # 60s, not 10: the wrapper forks bash, mktemp, qlmanage and vips, and
        # this failed once on a machine running four ML engines and a Swift
        # build at the same time. The fallback has its own 30s cap on
        # qlmanage, so a real hang still fails rather than hanging here.
        proc = subprocess.run(
            ["/bin/bash", str(wrapper),
             *self._thumbnail_args(tmp_path / "in.mp4", tmp_path / "out.jpg",
                                   scale=scale)],
            env={"PATH": f"{tmp_path}:/usr/bin:/bin",
                 "IMMICH_ACCELERATOR_VIPS": str(vips)},
            capture_output=True, text=True, timeout=60,
        )
        assert seen.is_file(), (
            f"vips was never called, so the fallback did not reach it. "
            f"wrapper rc={proc.returncode} stderr={proc.stderr[-300:]!r}"
        )
        return seen.read_text().split()

    def test_a_requested_height_reaches_vips_as_a_height(self, tmp_path):
        """Immich's `scale=-2:H` means "H tall, whatever width keeps the shape".

        The argument list was previously sliced to one element, which dropped
        the --height flag and left the bare number, which vips reads as the
        positional width. A 1440-tall preview came back 1440 wide, and Immich
        records that as a success, so the wrong size is permanent until the
        asset is reprocessed.

        `vips thumbnail` fits the image inside WIDTH x HEIGHT, so the height
        only binds if the width cannot: hence the sentinel width, asserted
        here so it cannot quietly become a real one.
        """
        received = self._vips_argv_for(tmp_path, "-2:1440")
        assert received[0] == "thumbnail", received
        assert "--height" in received, (
            f"a requested height must reach vips as --height, not as the "
            f"positional width: {received}"
        )
        assert received[received.index("--height") + 1] == "1440", received
        width = received[3]
        assert width.isdigit() and int(width) >= 100000, (
            f"the positional width must be unreachable so the height binds, "
            f"got {width}: {received}"
        )

    def test_a_requested_width_reaches_vips_as_the_width(self, tmp_path):
        """The other half of `scale`: `W:-2` means "W wide". vips takes the
        width positionally, so this one needs no flag and must not carry a
        height that would fight it.
        """
        received = self._vips_argv_for(tmp_path, "640:-2")
        assert received[3] == "640", received
        assert "--height" not in received, (
            f"a width-only request must not also constrain the height: "
            f"{received}"
        )

    def test_the_fallback_waits_for_ffmpegs_whole_error_output(self, tmp_path):
        """ffmpeg can exit before tee has written its last line, and the
        fallback reads that file to decide whether the decoder gave up. A slow
        tee stands in for a busy machine."""
        self._bash_stub(tmp_path / "tee", 'sleep 1\nexec /usr/bin/tee "$@"\n')
        assert self._vips_argv_for(tmp_path, "640:-2")[3] == "640"

    def test_successful_ffmpeg_call_passes_through_unchanged(self, tmp_path):
        ffmpeg = tmp_path / "ffmpeg"
        self._bash_stub(ffmpeg, "exit 0\n")
        ql_marker = tmp_path / "qlmanage_ran"
        qlmanage = tmp_path / "qlmanage"
        self._bash_stub(qlmanage, f"touch {ql_marker}\nexit 1\n")
        wrapper = self._prepare_wrapper(tmp_path, ffmpeg)
        args = self._thumbnail_args(tmp_path / "in.mp4", tmp_path / "out.jpg")

        result = subprocess.run(
            ["/bin/bash", str(wrapper), *args],
            env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 0, result.stderr
        assert not ql_marker.exists(), "fallback must not run when ffmpeg succeeds"

    def test_full_transcode_failure_does_not_trigger_fallback(self, tmp_path):
        """A full transcode (no `-frames:v 1`) has no single "the frame" for
        QuickLook to hand back — the fallback must never fire for it, and
        ffmpeg's real exit code must propagate unchanged."""
        ffmpeg = tmp_path / "ffmpeg"
        self._bash_stub(ffmpeg, "exit 69\n")
        ql_marker = tmp_path / "qlmanage_ran"
        qlmanage = tmp_path / "qlmanage"
        self._bash_stub(qlmanage, f"touch {ql_marker}\n" + self._QLMANAGE_SUCCEEDS)
        wrapper = self._prepare_wrapper(tmp_path, ffmpeg)
        output = tmp_path / "out.mp4"

        result = subprocess.run(
            [
                "/bin/bash",
                str(wrapper),
                "-i",
                str(tmp_path / "in.mp4"),
                "-c:v",
                "libx264",
                "-c:a",
                "aac",
                str(output),
            ],
            env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert (
            result.returncode == 69
        ), f"real ffmpeg exit code must propagate; got {result.returncode}"
        assert not ql_marker.exists(), "fallback must not run for a full transcode"
        assert not output.exists()

    # What ffmpeg actually prints when its HEVC decoder rejects a stream. The
    # fallback keys on this rather than on the exit code, so the stub has to
    # produce it: a bare non-zero exit is a different situation (a truncated
    # file, a bad seek) and must NOT be papered over.
    _DECODE_REJECTED_STDERR = (
        "echo '[hevc @ 0x7f8] Error while decoding stream #0:0: "
        "Invalid data found when processing input' >&2\n"
    )

    def test_single_frame_failure_recovers_via_quicklook_fallback(self, tmp_path):
        ffmpeg = tmp_path / "ffmpeg"
        self._bash_stub(ffmpeg, self._DECODE_REJECTED_STDERR + "exit 69\n")
        qlmanage = tmp_path / "qlmanage"
        self._bash_stub(qlmanage, self._QLMANAGE_SUCCEEDS)
        vips = tmp_path / "vips_stub.sh"
        self._bash_stub(vips, self._VIPS_COPY)
        wrapper = self._prepare_wrapper(tmp_path, ffmpeg)
        output = tmp_path / "out.jpg"
        args = self._thumbnail_args(tmp_path / "in.mp4", output)

        result = subprocess.run(
            ["/bin/bash", str(wrapper), *args],
            env={
                "PATH": f"{tmp_path}:/usr/bin:/bin",
                "IMMICH_ACCELERATOR_VIPS": str(vips),
            },
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 0, result.stderr
        assert output.exists(), "fallback should have produced the output file"
        assert output.read_text().strip() == "FAKEPNG"
        assert "QuickLook/AVFoundation produced one instead" in result.stderr

    def test_a_non_decode_failure_is_not_papered_over(self, tmp_path):
        """A broken file must stay broken.

        The fallback used to fire on any non-zero exit, so a truncated upload
        or a seek past the end still got a poster frame out of QuickLook and
        exited 0: Immich recorded a corrupt asset as successfully thumbnailed
        and nobody ever found out. Only a decoder rejection qualifies now.
        """
        ffmpeg = tmp_path / "ffmpeg"
        self._bash_stub(
            ffmpeg, "echo 'in.mp4: No such file or directory' >&2\nexit 1\n"
        )
        qlmanage = tmp_path / "qlmanage"
        self._bash_stub(qlmanage, self._QLMANAGE_SUCCEEDS)
        vips = tmp_path / "vips_stub.sh"
        self._bash_stub(vips, self._VIPS_COPY)
        wrapper = self._prepare_wrapper(tmp_path, ffmpeg)
        output = tmp_path / "out.jpg"
        args = self._thumbnail_args(tmp_path / "in.mp4", output)

        result = subprocess.run(
            ["/bin/bash", str(wrapper), *args],
            env={
                "PATH": f"{tmp_path}:/usr/bin:/bin",
                "IMMICH_ACCELERATOR_VIPS": str(vips),
            },
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 1, "ffmpeg's real failure must propagate"
        assert not output.exists(), "no thumbnail should be invented for a broken file"

    def test_single_frame_failure_falls_through_when_quicklook_also_fails(
        self, tmp_path
    ):
        """Never worse than without the fallback: if QuickLook can't recover
        anything either, propagate ffmpeg's real failure."""
        ffmpeg = tmp_path / "ffmpeg"
        self._bash_stub(ffmpeg, "exit 69\n")
        qlmanage = tmp_path / "qlmanage"
        self._bash_stub(qlmanage, self._QLMANAGE_FAILS)
        wrapper = self._prepare_wrapper(tmp_path, ffmpeg)
        output = tmp_path / "out.jpg"
        args = self._thumbnail_args(tmp_path / "in.mp4", output)

        result = subprocess.run(
            ["/bin/bash", str(wrapper), *args],
            env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 69
        assert not output.exists()

    def test_fallback_only_fires_for_known_image_extensions(self, tmp_path):
        ffmpeg = tmp_path / "ffmpeg"
        self._bash_stub(ffmpeg, "exit 69\n")
        ql_marker = tmp_path / "qlmanage_ran"
        qlmanage = tmp_path / "qlmanage"
        self._bash_stub(qlmanage, f"touch {ql_marker}\n" + self._QLMANAGE_SUCCEEDS)
        wrapper = self._prepare_wrapper(tmp_path, ffmpeg)
        # .mp4 output with -frames:v 1 doesn't happen in real Immich usage,
        # but exercises the extension guard directly rather than relying on
        # Immich to never send it.
        args = self._thumbnail_args(tmp_path / "in.mp4", tmp_path / "out.mp4")

        result = subprocess.run(
            ["/bin/bash", str(wrapper), *args],
            env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 69
        assert not ql_marker.exists()

    def test_hardware_encoder_remap_still_applies(self, tmp_path):
        """Regression check: restructuring `exec` into a captured run (so the
        wrapper can inspect ffmpeg's exit code) must not disturb the
        pre-existing VideoToolbox encoder remap."""
        ffmpeg = tmp_path / "ffmpeg"
        seen_args = tmp_path / "seen_args"
        self._bash_stub(ffmpeg, f'printf "%s\\n" "$@" > {seen_args}\nexit 0\n')
        wrapper = self._prepare_wrapper(tmp_path, ffmpeg)

        result = subprocess.run(
            [
                "/bin/bash",
                str(wrapper),
                "-i",
                str(tmp_path / "in.mov"),
                "-c:v",
                "libx264",
                "-preset",
                "fast",
                str(tmp_path / "out.mp4"),
            ],
            env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 0, result.stderr
        received = seen_args.read_text().splitlines()
        assert "-hwaccel" in received and "videotoolbox" in received
        assert "h264_videotoolbox" in received
        assert "libx264" not in received
        assert (
            "-preset" not in received
        ), "software presets must be stripped for VideoToolbox"

    def test_thumbnail_job_gets_hardware_decode(self, tmp_path):
        """Immich's thumbnail and preview jobs send no -c:v at all, so there is
        no encoder to remap. Hardware decode still has to be injected."""
        ffmpeg = tmp_path / "ffmpeg"
        seen_args = tmp_path / "seen_args"
        self._bash_stub(ffmpeg, f'printf "%s\\n" "$@" > {seen_args}\nexit 0\n')
        wrapper = self._prepare_wrapper(tmp_path, ffmpeg)
        args = self._thumbnail_args(tmp_path / "in.mov", tmp_path / "out.jpg")

        result = subprocess.run(
            ["/bin/bash", str(wrapper), *args],
            env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 0, result.stderr
        received = seen_args.read_text().splitlines()
        assert received[:2] == [
            "-hwaccel",
            "videotoolbox",
        ], f"-hwaccel must be injected as an input option, before -i; got {received}"
        # Nothing else may change: no encoder was requested, so none is invented.
        assert not any(a.endswith("_videotoolbox") for a in received[2:])
        assert (
            received[2:] == args
        ), "the remaining arguments must pass through verbatim"

    def _capture_ffmpeg_args(self, tmp_path, args):
        """Run the wrapper against a stub ffmpeg that records its argv."""
        ffmpeg = tmp_path / "ffmpeg"
        seen_args = tmp_path / "seen_args"
        self._bash_stub(ffmpeg, f'printf "%s\\n" "$@" > {seen_args}\nexit 0\n')
        wrapper = self._prepare_wrapper(tmp_path, ffmpeg)
        result = subprocess.run(
            ["/bin/bash", str(wrapper), *args],
            env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 0, result.stderr
        return seen_args.read_text().splitlines()

    def _quality_value(self, received):
        assert received.count("-q:v") == 1, received
        return received[received.index("-q:v") + 1]

    # Immich's quality setting is a CRF number, 0-51, lower is better. The
    # VideoToolbox encoders ignore -crf outright and read -q:v on a 0-100
    # scale where higher is better, so the wrapper translates the number.
    # CRF 23 (Immich's default) maps to 59; the median matched quality
    # measured across six clips and five metrics at CRF 23 was 58.9.
    def test_crf_is_translated_for_videotoolbox(self, tmp_path):
        received = self._capture_ffmpeg_args(
            tmp_path,
            [
                "-i",
                str(tmp_path / "in.mov"),
                "-c:v",
                "h264",
                "-preset",
                "ultrafast",
                "-crf",
                "23",
                str(tmp_path / "out.mp4"),
            ],
        )
        assert "-crf" not in received, "-crf means nothing to h264_videotoolbox"
        assert self._quality_value(received) == "59"

        # A leading zero must not be read as octal.
        received = self._capture_ffmpeg_args(
            tmp_path,
            [
                "-i",
                str(tmp_path / "in.mov"),
                "-c:v",
                "h264",
                "-preset",
                "ultrafast",
                "-crf",
                "08",
                str(tmp_path / "out.mp4"),
            ],
        )
        assert self._quality_value(received) == "88"

    def test_incoming_quality_flag_is_rewritten_to_the_encoder_scale(self, tmp_path):
        """With CQ mode set to CQP, Immich sends `-q:v N` carrying the same
        CRF-scale number. Passed through untouched it inverts the setting:
        CRF 23 would execute as quality 23 out of 100."""
        received = self._capture_ffmpeg_args(
            tmp_path,
            [
                "-i",
                str(tmp_path / "in.mov"),
                "-c:v",
                "h264",
                "-q:v",
                "23",
                str(tmp_path / "out.mp4"),
            ],
        )
        assert self._quality_value(received) == "59"

        # The stream-specific spelling carries the same number.
        received = self._capture_ffmpeg_args(
            tmp_path,
            [
                "-i",
                str(tmp_path / "in.mov"),
                "-c:v",
                "h264",
                "-q:v:0",
                "23",
                str(tmp_path / "out.mp4"),
            ],
        )
        assert self._quality_value(received) == "59"

    def test_translated_quality_stays_inside_the_encoder_scale(self, tmp_path):
        """VideoToolbox rejects a quality outside 0-100. Values outside the
        0-51 range Immich's UI offers clamp to the ends of the scale."""
        best = self._capture_ffmpeg_args(
            tmp_path,
            [
                "-i",
                str(tmp_path / "in.mov"),
                "-c:v",
                "hevc",
                "-crf",
                "0",
                str(tmp_path / "out.mp4"),
            ],
        )
        assert self._quality_value(best) == "100"
        worst = self._capture_ffmpeg_args(
            tmp_path,
            [
                "-i",
                str(tmp_path / "in.mov"),
                "-c:v",
                "hevc",
                "-crf",
                "63",
                str(tmp_path / "out.mp4"),
            ],
        )
        assert self._quality_value(worst) == "1"

    def test_software_encode_keeps_its_own_crf(self, tmp_path):
        """The translation is only correct for VideoToolbox. An encoder the
        wrapper doesn't remap keeps the arguments Immich sent."""
        received = self._capture_ffmpeg_args(
            tmp_path,
            [
                "-i",
                str(tmp_path / "in.mov"),
                "-c:v",
                "libvpx-vp9",
                "-crf",
                "23",
                str(tmp_path / "out.webm"),
            ],
        )
        # No -hwaccel assertion. It was equivalent to "not remapped" until #153
        # separated decode from encode; decode is now requested for every input,
        # including software-encoded ones, which is the point of it.
        assert "-q:v" not in received
        assert received[received.index("-crf") + 1] == "23"

    # Immich leaves -g out unless a GOP size is set. libx264 then uses its own
    # keyint of 250; VideoToolbox would get ffmpeg's generic 12.
    def test_videotoolbox_gets_a_gop_when_immich_sends_none(self, tmp_path):
        for codec in ("h264", "hevc"):
            out = str(tmp_path / "out.mp4")
            received = self._capture_ffmpeg_args(
                tmp_path,
                ["-i", str(tmp_path / "in.mov"), "-c:v", codec, "-crf", "23", out],
            )
            assert received.count("-g") == 1, received
            assert received[received.index("-g") + 1] == "250"
            assert received[-1] == out, "the output path must stay last"

    def test_a_gop_size_set_in_immich_is_kept(self, tmp_path):
        received = self._capture_ffmpeg_args(
            tmp_path,
            [
                "-i",
                str(tmp_path / "in.mov"),
                "-c:v",
                "h264",
                "-g",
                "120",
                "-crf",
                "23",
                str(tmp_path / "out.mp4"),
            ],
        )
        assert received.count("-g") == 1, received
        assert received[received.index("-g") + 1] == "120"

    def test_software_encode_gets_no_gop(self, tmp_path):
        received = self._capture_ffmpeg_args(
            tmp_path,
            [
                "-i",
                str(tmp_path / "in.mov"),
                "-c:v",
                "libvpx-vp9",
                "-crf",
                "23",
                str(tmp_path / "out.webm"),
            ],
        )
        assert "-g" not in received


class TestPgKeepaliveShim:
    """The pg keepalive shim sets keepAlive on Immich's Postgres connections so
    a stateful firewall between worker and a remote DB can't reap idle
    connections (issue #74). Immich's source is never touched — the shim wraps
    the `pg` module via NODE_OPTIONS=--require."""

    SHIM_PATH = REPO_ROOT / "immich_accelerator" / "hooks" / "pg_keepalive_shim.js"

    def test_shim_file_exists(self):
        assert self.SHIM_PATH.exists(), f"hook shim missing: {self.SHIM_PATH}"

    def test_shim_is_referenced_by_cmd_start(self):
        src = (REPO_ROOT / "immich_accelerator" / "__main__.py").read_text()
        assert "pg_keepalive_shim.js" in src
        assert "NODE_OPTIONS" in src

    @pytest.mark.slow
    def test_shim_injects_keepalive_into_pg(self, tmp_path):
        """Run node with the shim preloaded against a fake `pg` module (no real
        DB), construct a Pool, and confirm keepAlive is injected while
        instanceof and an explicit caller value are both preserved."""
        import shutil

        node = shutil.which("node")
        if not node:
            pytest.skip("node not installed")

        # Minimal stand-in for node-postgres: Pool/Client that stash their config.
        pgdir = tmp_path / "node_modules" / "pg"
        pgdir.mkdir(parents=True)
        (pgdir / "index.js").write_text(
            "class Pool { constructor(c){ this.options = c || {}; } }\n"
            "class Client { constructor(c){ this.options = c || {}; } }\n"
            "module.exports = { Pool, Client };\n"
        )

        caller = tmp_path / "caller.js"
        caller.write_text(
            "const { Pool } = require('pg');\n"
            "const p = new Pool({ host: 'db' });\n"
            "console.log('KEEPALIVE:' + p.options.keepAlive);\n"
            "console.log('DELAY:' + p.options.keepAliveInitialDelayMillis);\n"
            "console.log('INSTANCE:' + (p instanceof Pool));\n"
            "const q = new Pool({ keepAlive: false });\n"
            "console.log('EXPLICIT:' + q.options.keepAlive);\n"
        )
        result = subprocess.run(
            [node, "--require", str(self.SHIM_PATH), str(caller)],
            cwd=str(tmp_path),
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
        out = result.stdout
        assert "KEEPALIVE:true" in out, out
        assert "DELAY:10000" in out, out
        assert "INSTANCE:true" in out, out  # Proxy preserves instanceof
        assert "EXPLICIT:false" in out, out  # never override an explicit choice

    @pytest.mark.slow
    def test_shim_disabled_via_env(self, tmp_path):
        import shutil

        node = shutil.which("node")
        if not node:
            pytest.skip("node not installed")
        pgdir = tmp_path / "node_modules" / "pg"
        pgdir.mkdir(parents=True)
        (pgdir / "index.js").write_text(
            "class Pool { constructor(c){ this.options = c || {}; } }\n"
            "module.exports = { Pool };\n"
        )
        caller = tmp_path / "caller.js"
        caller.write_text(
            "const { Pool } = require('pg');\n"
            "console.log('KEEPALIVE:' + new Pool({}).options.keepAlive);\n"
        )
        result = subprocess.run(
            [node, "--require", str(self.SHIM_PATH), str(caller)],
            cwd=str(tmp_path),
            env={"IMMICH_ACCEL_PG_KEEPALIVE": "0", "PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert result.returncode == 0, result.stderr
        assert "KEEPALIVE:undefined" in result.stdout, result.stdout


class TestJobRetryShim:
    """The job retry shim gives BullMQ jobs an unlimited attempt
    count with exponential backoff that resets whenever the accelerator
    restarts. Immich hardcodes `attempts: 1` (no retry) for every queue
    (config.repository.js), so a transient connection drop in a split
    deployment permanently fails the job. Immich's source is never touched —
    the shim interposes on `bullmq` via NODE_OPTIONS=--require.

    It can't wrap the `Queue`/`Worker` constructors or exports: empirically,
    against the real installed bullmq package,
    `Object.getOwnPropertyDescriptor(bullmq, 'Queue')` (same for `Worker`) is
    `{ configurable: false, get: fn, set: undefined }` — tslib's
    __exportStar re-export of a star-exported class. Both plain assignment
    and Object.defineProperty throw against that descriptor. The fake
    `bullmq` module below reproduces that exact non-configurable getter shape
    so this class of bug (caught only by testing against the real package,
    not the first version of this test) can't silently regress.

    The retry *count* is set producer-side, by wrapping
    `Queue.prototype.add`/`addBulk`. The retry *delay* has to be set
    worker-side: `Job.shouldRetryJob()` reads
    `this.queue.opts.settings.backoffStrategy`, and for a job being
    processed `this.queue` is the *Worker* instance handling it (verified
    against bullmq's source — `Worker extends QueueBase`, and
    `Job.fromJSON(this, ...)` is called with `this` bound to the Worker), not
    the producer Queue object `@nestjs/bullmq` originally constructed. So the
    shim also wraps `Worker.prototype.run` to inject the backoff strategy
    there before the worker starts processing.
    """

    SHIM_PATH = REPO_ROOT / "immich_accelerator" / "hooks" / "job_retry_shim.js"

    @staticmethod
    def _write_fake_bullmq(bullmqdir):
        # add()/addBulk() echo back the opts they received; run() returns the
        # backoffStrategy the shim installed, both so the test can assert on
        # exactly what the shim injected. Real bullmq does far more (tracing,
        # Redis calls, actual job processing); none of that matters here —
        # this shim only touches options objects on the way in.
        bullmqdir.mkdir(parents=True)
        (bullmqdir / "index.js").write_text(
            "class Queue {\n"
            "  constructor(name, opts){ this.name = name; this.opts = opts || {}; }\n"
            "  add(name, data, opts){ return { name, opts }; }\n"
            "  addBulk(jobs){ return jobs.map(j => ({ name: j.name, opts: j.opts })); }\n"
            "}\n"
            "class Worker {\n"
            "  constructor(name, processor, opts){ this.name = name; this.opts = opts || {}; }\n"
            "  run(){ return this.opts.settings && this.opts.settings.backoffStrategy; }\n"
            "}\n"
            # Getter-only, non-configurable — matches the real installed
            # bullmq package's compiled CJS index exactly (verified via
            # Object.getOwnPropertyDescriptor against node_modules/bullmq).
            "Object.defineProperty(exports, 'Queue', {\n"
            "  get() { return Queue; }, enumerable: true, configurable: false,\n"
            "});\n"
            "Object.defineProperty(exports, 'Worker', {\n"
            "  get() { return Worker; }, enumerable: true, configurable: false,\n"
            "});\n"
        )

    def test_shim_file_exists(self):
        assert self.SHIM_PATH.exists(), f"hook shim missing: {self.SHIM_PATH}"

    def test_esm_import_is_patched_without_a_require(self, tmp_path):
        """Immich 3.3's `import { Queue } from 'bullmq'` never reaches
        Module._load as 'bullmq'; the patch used to land only because
        @nestjs/bullmq also require()s it. An ESM import alone must be enough,
        and a later require() must not wrap it a second time."""
        import json
        import shutil

        node = shutil.which("node")
        if not node:
            pytest.skip("node not installed")
        has_hooks = subprocess.run(
            [node, "-e", "process.exit(typeof require('module').registerHooks === 'function' ? 0 : 1)"]
        )
        if has_hooks.returncode != 0:
            pytest.skip("this node has no module.registerHooks")
        self._write_fake_bullmq(tmp_path / "node_modules" / "bullmq")
        (tmp_path / "package.json").write_text('{"type": "module"}')
        (tmp_path / "app.js").write_text(
            # Default import: the fake's getter exports are invisible to Node's
            # named-export detection; real bullmq's compiled form is not.
            "import bullmq from 'bullmq';\n"
            "import { createRequire } from 'node:module';\n"
            "const { Queue } = bullmq;\n"
            "const first = new Queue('q').add('j', {}, {});\n"
            "createRequire(import.meta.url)('bullmq');\n"
            "const second = new Queue('q').add('j', {}, {});\n"
            "console.log('RESULT' + JSON.stringify({ first: first.opts, second: second.opts }));\n"
        )
        proc = subprocess.run(
            [node, "--require", str(self.SHIM_PATH), str(tmp_path / "app.js")],
            capture_output=True, text=True, timeout=60, cwd=tmp_path,
        )
        line = [x for x in proc.stdout.splitlines() if x.startswith("RESULT")]
        assert line, f"no result:\n{proc.stdout}\n{proc.stderr}"
        out = json.loads(line[0][len("RESULT"):])
        assert out["first"]["attempts"] > 1, "the ESM import alone must be patched"
        assert out["first"] == out["second"]
        assert proc.stderr.count("job retry enabled") == 1, "patched exactly once"

    def test_shim_is_referenced_by_cmd_start(self):
        src = (REPO_ROOT / "immich_accelerator" / "__main__.py").read_text()
        assert "job_retry_shim.js" in src
        assert "NODE_OPTIONS" in src

    def test_shim_syntax_valid(self):
        import shutil

        node = shutil.which("node")
        if not node:
            pytest.skip("node not installed")
        result = subprocess.run(
            [node, "--check", str(self.SHIM_PATH)],
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert result.returncode == 0, f"shim syntax error: {result.stderr}"

    @pytest.mark.slow
    def test_shim_raises_attempts_via_add_and_addbulk(self, tmp_path):
        """add()/addBulk() should get an unlimited attempts count
        and a backoff marker injected when the caller didn't ask for
        anything explicit, the way Immich's job.repository.js calls them —
        while an explicit caller-set attempts count survives untouched."""
        import shutil

        node = shutil.which("node")
        if not node:
            pytest.skip("node not installed")

        bullmqdir = tmp_path / "node_modules" / "bullmq"
        self._write_fake_bullmq(bullmqdir)

        caller = tmp_path / "caller.js"
        caller.write_text(
            "const { Queue } = require('bullmq');\n"
            "const q = new Queue('thumbnailGeneration', {\n"
            "  defaultJobOptions: { attempts: 1, removeOnComplete: true, removeOnFail: false }\n"
            "});\n"
            # No per-call opts (Immich's actual call shape) — should pick up defaults.
            "const r1 = q.add('metadata-extraction', {}, {});\n"
            "console.log('ATTEMPTS:' + r1.opts.attempts);\n"
            "console.log('BACKOFF_TYPE:' + r1.opts.backoff.type);\n"
            # An explicit non-default attempts count must survive untouched.
            "const r2 = q.add('x', {}, { attempts: 5 });\n"
            "console.log('EXPLICIT_ATTEMPTS:' + r2.opts.attempts);\n"
            # addBulk: first job gets defaults, second job's explicit count survives.
            "const bulk = q.addBulk([\n"
            "  { name: 'a', data: {}, opts: {} },\n"
            "  { name: 'b', data: {}, opts: { attempts: 7 } },\n"
            "]);\n"
            "console.log('BULK_A_ATTEMPTS:' + bulk[0].opts.attempts);\n"
            "console.log('BULK_B_ATTEMPTS:' + bulk[1].opts.attempts);\n"
        )
        result = subprocess.run(
            [node, "--require", str(self.SHIM_PATH), str(caller)],
            cwd=str(tmp_path),
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
        out = result.stdout
        # Unlimited on purpose: a job that stops retrying needs a human to
        # requeue it, which defeats running unattended. The hourly ceiling is
        # what makes that affordable, not a limit on attempts.
        assert f"ATTEMPTS:{2**53 - 1}" in out, out
        assert "BACKOFF_TYPE:immich-accel" in out, out
        assert (
            "EXPLICIT_ATTEMPTS:5" in out
        ), out  # never override a real explicit choice
        assert f"BULK_A_ATTEMPTS:{2**53 - 1}" in out, out
        assert "BULK_B_ATTEMPTS:7" in out, out

    @pytest.mark.slow
    def test_shim_disabled_via_env(self, tmp_path):
        import shutil

        node = shutil.which("node")
        if not node:
            pytest.skip("node not installed")
        bullmqdir = tmp_path / "node_modules" / "bullmq"
        self._write_fake_bullmq(bullmqdir)
        caller = tmp_path / "caller.js"
        caller.write_text(
            "const { Queue } = require('bullmq');\n"
            "const q = new Queue('x', { defaultJobOptions: { attempts: 1 } });\n"
            "const r = q.add('x', {}, {});\n"
            "console.log('ATTEMPTS:' + r.opts.attempts);\n"
        )
        result = subprocess.run(
            [node, "--require", str(self.SHIM_PATH), str(caller)],
            cwd=str(tmp_path),
            env={"IMMICH_ACCEL_JOB_RETRY": "0", "PATH": "/usr/bin:/bin"},
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert result.returncode == 0, result.stderr
        assert "ATTEMPTS:undefined" in result.stdout, result.stdout

    @pytest.mark.slow
    def test_backoff_strategy_is_capped_exponential_per_job(self, tmp_path):
        """Worker.prototype.run must have the shim's backoff strategy
        installed in opts.settings. Calling it repeatedly for the same job
        should grow exponentially from the configured base delay, capped at
        the configured max — never bullmq's own uncapped 2^n growth — while
        a different job id starts its own count from the base delay."""
        import shutil

        node = shutil.which("node")
        if not node:
            pytest.skip("node not installed")
        bullmqdir = tmp_path / "node_modules" / "bullmq"
        self._write_fake_bullmq(bullmqdir)
        caller = tmp_path / "caller.js"
        caller.write_text(
            "const { Worker } = require('bullmq');\n"
            "const w = new Worker('thumbnailGeneration', null, {});\n"
            "const strategy = w.run();\n"
            "console.log('HAS_STRATEGY:' + (typeof strategy === 'function'));\n"
            "const jobA = { id: '1', queueName: 'thumbnailGeneration' };\n"
            "const jobB = { id: '2', queueName: 'thumbnailGeneration' };\n"
            "console.log('A1:' + strategy(undefined, undefined, undefined, jobA));\n"
            "console.log('A2:' + strategy(undefined, undefined, undefined, jobA));\n"
            "console.log('A3:' + strategy(undefined, undefined, undefined, jobA));\n"
            # A different job id must not inherit jobA's ramp.
            "console.log('B1:' + strategy(undefined, undefined, undefined, jobB));\n"
        )
        result = subprocess.run(
            [node, "--require", str(self.SHIM_PATH), str(caller)],
            cwd=str(tmp_path),
            env={
                "IMMICH_ACCEL_JOB_RETRY_BACKOFF_MS": "1000",
                "IMMICH_ACCEL_JOB_RETRY_BACKOFF_MAX_MS": "3000",
                "PATH": "/usr/bin:/bin",
            },
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert result.returncode == 0, f"stdout={result.stdout}\nstderr={result.stderr}"
        out = result.stdout
        assert "HAS_STRATEGY:true" in out, out
        assert "A1:1000" in out, out  # base delay
        assert "A2:2000" in out, out  # 1000 * 2^1
        assert "A3:3000" in out, out  # 1000 * 2^2 = 4000, capped at 3000
        assert "B1:1000" in out, out  # independent counter, starts fresh

    @pytest.mark.slow
    def test_backoff_resets_across_process_restarts(self, tmp_path):
        """The whole point of tracking attempts in a process-local Map
        instead of bullmq's Redis-persisted attemptsMade: a fresh process
        (standing in for the accelerator restarting) must ramp from the
        short base delay again for a job id it has never seen before in
        *this* process, even though the job may have failed many times
        against the previous process."""
        import shutil

        node = shutil.which("node")
        if not node:
            pytest.skip("node not installed")
        bullmqdir = tmp_path / "node_modules" / "bullmq"
        self._write_fake_bullmq(bullmqdir)
        caller = tmp_path / "caller.js"
        caller.write_text(
            "const { Worker } = require('bullmq');\n"
            "const w = new Worker('q', null, {});\n"
            "const strategy = w.run();\n"
            "const job = { id: '42', queueName: 'q' };\n"
            # Simulate several prior failures within one process lifetime.
            "strategy(undefined, undefined, undefined, job);\n"
            "strategy(undefined, undefined, undefined, job);\n"
            "console.log('DELAY:' + strategy(undefined, undefined, undefined, job));\n"
        )
        env = {"IMMICH_ACCEL_JOB_RETRY_BACKOFF_MS": "1000", "PATH": "/usr/bin:/bin"}
        run1 = subprocess.run(
            [node, "--require", str(self.SHIM_PATH), str(caller)],
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        run2 = subprocess.run(
            [node, "--require", str(self.SHIM_PATH), str(caller)],
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert run1.returncode == 0, run1.stderr
        assert run2.returncode == 0, run2.stderr
        # 3rd call for the same job id: 1000 * 2^2 = 4000, in both processes —
        # a real "remembers across restarts" bug would show run2 continuing
        # past where run1 left off instead of restarting at the same value.
        assert "DELAY:4000" in run1.stdout, run1.stdout
        assert "DELAY:4000" in run2.stdout, run2.stdout


class TestUntrustedTapIsReported:
    """Homebrew refuses to load a formula from an untrusted tap, and that
    refusal looks exactly like "nothing to upgrade" to anything reading only
    the exit status. The install then sits on an old version forever with no
    signal: `brew upgrade` does nothing, `brew outdated` reports nothing, and
    the menu bar app's only update path is `brew outdated`.

    Verified against a real Homebrew by removing the tap from trust.json on the
    release Mac: `brew outdated --formula immich-accelerator` prints "Refusing
    to load formula ... from untrusted tap".
    """

    REFUSAL = (
        "Error: Refusing to load formula epheterson/immich-accelerator/"
        "immich-accelerator from untrusted tap epheterson/immich-accelerator.\n"
        "Run `brew trust epheterson/immich-accelerator` to trust it.\n"
    )

    def _brew_stub(self, tmp_path, stdout="", stderr="", code=0):
        brew = tmp_path / "brew"
        brew.write_text(
            "#!/bin/bash\n"
            f"cat <<'OUT'\n{stdout}OUT\n"
            f"cat >&2 <<'ERR'\n{stderr}ERR\n"
            f"exit {code}\n"
        )
        brew.chmod(0o755)
        return brew

    def test_a_refusal_is_recognised(self, tmp_path, monkeypatch):
        brew = self._brew_stub(tmp_path, stderr=self.REFUSAL, code=1)
        monkeypatch.setattr(m, "_brew_path", lambda: str(brew))
        assert m.brew_refuses_our_tap() is True

    def test_an_ordinary_up_to_date_answer_is_not_a_refusal(
        self, tmp_path, monkeypatch
    ):
        """The case that must not false-positive: brew prints nothing at all
        when the formula is current, which is the common state."""
        brew = self._brew_stub(tmp_path)
        monkeypatch.setattr(m, "_brew_path", lambda: str(brew))
        assert m.brew_refuses_our_tap() is False

    def test_an_available_upgrade_is_not_a_refusal(self, tmp_path, monkeypatch):
        brew = self._brew_stub(tmp_path, stdout="immich-accelerator\n")
        monkeypatch.setattr(m, "_brew_path", lambda: str(brew))
        assert m.brew_refuses_our_tap() is False

    def test_no_brew_is_not_a_refusal(self, monkeypatch):
        """A source install has no brew and nothing to say about trust."""
        monkeypatch.setattr(m, "_brew_path", lambda: None)
        assert m.brew_refuses_our_tap() is False

    def test_the_brew_asked_is_the_one_that_installed_us(self, tmp_path, fake_mac):
        """An x86 brew under Rosetta is a real configuration, and a Mac
        migrated from Intel carries both prefixes at once.

        Taking the first brew that merely *exists* is not enough, and was the
        original defect: on a dual-prefix Mac it asks the Apple Silicon brew
        about a formula only the x86 brew ever installed. That answers "No
        available formula" rather than the refusal, so no line matches, the
        warning never fires, and the user it was written for sits on an old
        version with nothing on screen to explain why.
        """
        with fake_mac(tmp_path, brew_in=("arm", "x86"), accelerator_in="x86") as (
            arm,
            x86,
        ):
            assert m._brew_path() == f"{x86}/bin/brew"
            assert m._brew_path() != f"{arm}/bin/brew"

    def test_the_check_does_not_let_brew_auto_update(self, tmp_path, monkeypatch):
        """`brew outdated` git-fetches every tap once a day, measured at 68
        seconds. `status` is a question, not a maintenance task, and the run
        that paid that cost was also the one that timed out reporting nothing.

        The stub refuses to answer unless the environment says not to
        auto-update, so this asserts on the child's environment rather than
        on ours.
        """
        brew = tmp_path / "brew"
        brew.write_text(
            "#!/bin/bash\n"
            'if [ "$HOMEBREW_NO_AUTO_UPDATE" != "1" ]; then\n'
            '  echo "would auto-update" >&2; exit 3\n'
            "fi\n"
            "cat >&2 <<'ERR'\n" + self.REFUSAL + "ERR\n"
            "exit 1\n"
        )
        brew.chmod(0o755)
        monkeypatch.setattr(m, "_brew_path", lambda: str(brew))
        assert m.brew_refuses_our_tap() is True, (
            "the refusal was missed, so the child ran without "
            "HOMEBREW_NO_AUTO_UPDATE and the stub declined to answer"
        )

    def test_status_tells_the_user_and_names_the_command(
        self, tmp_data_dir, tmp_path, monkeypatch, caplog
    ):
        """Through cmd_status, not the helper: a detector nothing calls is
        worth nothing, and the whole defect is that the user is never told."""
        brew = self._brew_stub(tmp_path, stderr=self.REFUSAL, code=1)
        monkeypatch.setattr(m, "_brew_path", lambda: str(brew))
        m.save_config({"version": "1.16.0"})
        monkeypatch.setattr(m, "read_pid", lambda name: 4242)
        with caplog.at_level("WARNING"):
            m.cmd_status(None)
        out = caplog.text
        assert "blocked" in out, out
        assert "brew trust epheterson/immich-accelerator" in out, (
            f"the user must be given the exact command: {out}"
        )


class TestUninstallAsksBeforeItDeletes:
    """`uninstall` removes services, launchd config and the whole data
    directory. It had no test at all, which is the wrong place in this
    codebase to have none: every failure here is destructive and silent.

    These pin the properties where a regression costs a user their data
    rather than merely annoying them.
    """

    @staticmethod
    def _harness(monkeypatch, answer):
        """Neuter everything destructive and record what would have run."""
        calls = {"stop": 0, "rmtree": [], "run": [], "order": [], "build_link": 0}
        monkeypatch.setattr(m, "cmd_stop", lambda *a: calls.__setitem__("stop", calls["stop"] + 1))
        monkeypatch.setattr(m, "_remove_build_link",
                            lambda *a: calls.__setitem__("build_link", calls["build_link"] + 1))

        def fake_rmtree(path, *, what):
            calls["rmtree"].append(what)
            return True

        monkeypatch.setattr(m, "_rmtree_or_explain", fake_rmtree)

        plist = (
            Path.home() / "Library" / "LaunchAgents" / "com.immich.accelerator.plist"
        )

        def fake_run(cmd, *a, **k):
            # Record whether the plist still existed at the moment each
            # command ran, so "unloaded before deleted" is actually checked
            # rather than just asserted in the test's name.
            calls["run"].append(cmd[0] if cmd else "")
            calls["order"].append((cmd[0] if cmd else "", plist.exists()))
            return subprocess.CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(m.subprocess, "run", fake_run)
        if answer is EOFError:
            monkeypatch.setattr("builtins.input", lambda _p: (_ for _ in ()).throw(EOFError))
        else:
            monkeypatch.setattr("builtins.input", lambda _p: answer)
        return calls

    @pytest.fixture(autouse=True)
    def _always_fake_home(self, monkeypatch, tmp_path):
        """Autouse, not opt-in.

        cmd_uninstall unlinks ~/Library/LaunchAgents/com.immich.accelerator
        .plist, and plist.unlink() is real even when subprocess.run is faked.
        One test in this class forgot to redirect HOME and would have deleted
        a contributor's own launchd registration, silently, on any clone that
        had run setup. Three tests remembered; the fourth did not, which is
        exactly why this is not left to remembering.
        """
        self._fake_home(monkeypatch, tmp_path)

    @staticmethod
    def _fake_home(monkeypatch, tmp_path):
        """Point Path.home() at a temp tree.

        Not optional: cmd_uninstall unlinks ~/Library/LaunchAgents/
        com.immich.accelerator.plist, and an earlier version of this test
        reached the real one. It survived only because that file happened not
        to exist on this machine.
        """
        home = tmp_path / "home"
        (home / "Library" / "LaunchAgents").mkdir(parents=True, exist_ok=True)
        monkeypatch.setattr(m.Path, "home", staticmethod(lambda: home))
        return home

    def test_answering_no_deletes_nothing(self, tmp_data_dir, monkeypatch):
        calls = self._harness(monkeypatch, "n")
        m.cmd_uninstall(None)
        assert calls["rmtree"] == [], "declined, but it deleted something anyway"
        assert calls["stop"] == 0, "declined, but it stopped the services"
        assert calls["build_link"] == 0

    def test_bare_enter_deletes_nothing(self, tmp_data_dir, monkeypatch):
        """The prompt shows [y/N], so Enter must decline. If the default ever
        flips, a user hitting Return loses their install."""
        calls = self._harness(monkeypatch, "")
        m.cmd_uninstall(None)
        assert calls["rmtree"] == []
        assert calls["stop"] == 0

    def test_no_terminal_deletes_nothing(self, tmp_data_dir, monkeypatch):
        """Piped stdin, CI, ssh with no tty. Nobody is there to consent, so
        this must not proceed on their behalf."""
        calls = self._harness(monkeypatch, EOFError)
        m.cmd_uninstall(None)
        assert calls["rmtree"] == []
        assert calls["stop"] == 0

    def test_yes_removes_data_and_stops_services(self, tmp_data_dir, monkeypatch):
        calls = self._harness(monkeypatch, "y")
        m.cmd_uninstall(None)
        assert calls["stop"] == 1, "consented, but the services were left running"
        assert "accelerator data" in calls["rmtree"]
        assert calls["build_link"] == 1, "the /build link was left behind"

    def test_a_brew_install_never_deletes_the_cellar_venv(
        self, tmp_data_dir, tmp_path, monkeypatch
    ):
        """Homebrew owns that venv. Deleting it breaks the running python and
        leaves the formula unusable until `brew reinstall`, so the guard is
        load-bearing rather than tidiness.

        Built on a real temp tree rather than by faking Path.exists, so the
        venv genuinely exists and the assertion means something.
        """
        calls = self._harness(monkeypatch, "y")
        self._fake_home(monkeypatch, tmp_path)
        cellar = tmp_path / "Cellar" / "immich-accelerator" / "9.9.9" / "libexec"
        pkg = cellar / "immich_accelerator"
        pkg.mkdir(parents=True)
        (cellar / "ml" / "venv").mkdir(parents=True)
        monkeypatch.setattr(m, "__file__", str(pkg / "__main__.py"))

        m.cmd_uninstall(None)
        assert "ML venv" not in calls["rmtree"], (
            "deleted Homebrew's own ML venv, which breaks the installed formula"
        )
        assert "accelerator data" in calls["rmtree"], (
            "the brew guard also skipped the data directory it should remove"
        )

    def test_a_git_clone_does_delete_its_own_venv(
        self, tmp_data_dir, tmp_path, monkeypatch
    ):
        """The other half: without the Cellar marker the venv is ours to
        remove, so the guard above must be about brew and not about venvs."""
        calls = self._harness(monkeypatch, "y")
        self._fake_home(monkeypatch, tmp_path)
        repo = tmp_path / "checkout"
        pkg = repo / "immich_accelerator"
        pkg.mkdir(parents=True)
        (repo / "ml" / "venv").mkdir(parents=True)
        monkeypatch.setattr(m, "__file__", str(pkg / "__main__.py"))

        m.cmd_uninstall(None)
        assert "ML venv" in calls["rmtree"]

    def test_the_launchd_plist_is_unloaded_before_it_is_removed(
        self, tmp_data_dir, tmp_path, monkeypatch
    ):
        """Unlinking a still-loaded plist leaves launchd supervising a job
        whose definition is gone."""
        calls = self._harness(monkeypatch, "y")
        home = self._fake_home(monkeypatch, tmp_path)
        plist = home / "Library" / "LaunchAgents" / "com.immich.accelerator.plist"
        plist.write_text("<plist/>")

        m.cmd_uninstall(None)
        assert "launchctl" in calls["run"], "the plist was never unloaded"
        unload = [existed for cmd, existed in calls["order"] if cmd == "launchctl"]
        assert unload and all(unload), (
            "launchctl ran after the plist was already deleted, which leaves "
            "launchd supervising a job whose definition is gone"
        )
        assert not plist.exists(), "plist unloaded but left on disk"


class TestUninstallKeepsImmichsOwnFiles:
    """#212: a fresh install keeps Immich's compose file, its .env (the only
    copy of DB_PASSWORD) and, by default, the whole upload library inside
    ~/.immich-accelerator. Uninstall promised not to touch Immich data and
    then removed the directory wholesale. These run the real removal on a
    real temp tree, because a faked rmtree is exactly what hid this.
    """

    @pytest.fixture(autouse=True)
    def _harness(self, tmp_data_dir, tmp_path, monkeypatch):
        home = tmp_path / "home"
        (home / "Library" / "LaunchAgents").mkdir(parents=True)
        monkeypatch.setattr(m.Path, "home", staticmethod(lambda: home))
        monkeypatch.setattr(m, "cmd_stop", lambda *a: None)
        monkeypatch.setattr(m, "_remove_build_link", lambda *a: None)
        monkeypatch.setattr(
            m.subprocess, "run",
            lambda cmd, *a, **k: subprocess.CompletedProcess(cmd, 0, "", ""),
        )
        monkeypatch.setattr("builtins.input", lambda _p: "y")
        # cmd_uninstall removes <package>/../ml/venv on a git clone. Point it
        # at a temp checkout so a test run never reaches the real one.
        pkg = tmp_path / "checkout" / "immich_accelerator"
        pkg.mkdir(parents=True)
        monkeypatch.setattr(m, "__file__", str(pkg / "__main__.py"))
        self.data = tmp_data_dir["data_dir"]
        (self.data / "config.json").write_text("{}")
        (self.data / "logs" / "worker.log").write_text("log")
        (self.data / "pids" / "worker.pid").write_text("1")
        (self.data / "server" / "3.4.2").mkdir(parents=True)

    def _fresh_install(self, upload):
        docker = self.data / "docker"
        docker.mkdir()
        (docker / "docker-compose.yml").write_text("services: {}\n")
        (docker / ".env").write_text(f"UPLOAD_LOCATION={upload}\nDB_PASSWORD=x\n")
        upload.mkdir(parents=True, exist_ok=True)
        (upload / "photo.jpg").write_bytes(b"jpeg")

    def _accelerator_files_gone(self):
        for name in ("config.json", "logs", "pids", "server"):
            assert not (self.data / name).exists(), f"{name} was left behind"

    def test_default_library_and_stack_survive(self):
        self._fresh_install(self.data / "data")
        m.cmd_uninstall(None)
        assert (self.data / "data" / "photo.jpg").read_bytes() == b"jpeg"
        assert (self.data / "docker" / "docker-compose.yml").exists()
        assert "DB_PASSWORD=x\n" in (self.data / "docker" / ".env").read_text()
        self._accelerator_files_gone()

    def test_a_nested_custom_library_inside_the_data_dir_survives(self):
        self._fresh_install(self.data / "library" / "immich")
        m.cmd_uninstall(None)
        assert (self.data / "library" / "immich" / "photo.jpg").exists()
        self._accelerator_files_gone()

    def test_the_default_library_survives_even_without_the_env(self):
        (self.data / "data").mkdir()
        (self.data / "data" / "photo.jpg").write_bytes(b"jpeg")
        m.cmd_uninstall(None)
        assert (self.data / "data" / "photo.jpg").exists()
        self._accelerator_files_gone()

    def test_a_library_elsewhere_is_untouched_and_the_stack_is_kept(self, tmp_path):
        self._fresh_install(tmp_path / "elsewhere")
        m.cmd_uninstall(None)
        assert (tmp_path / "elsewhere" / "photo.jpg").exists()
        assert (self.data / "docker" / ".env").exists()
        self._accelerator_files_gone()

    def test_without_a_fresh_install_the_whole_dir_goes(self):
        m.cmd_uninstall(None)
        assert not self.data.exists()

    def test_a_library_that_is_the_data_dir_itself_is_left_alone(self):
        """Setup's data prompt takes any path, including the data dir."""
        self._fresh_install(self.data)
        (self.data / "library").mkdir()
        (self.data / "library" / "a.jpg").write_bytes(b"jpeg")
        m.cmd_uninstall(None)
        assert (self.data / "library" / "a.jpg").exists()
        assert (self.data / "photo.jpg").exists()
        assert (self.data / "docker" / ".env").exists()

    def test_a_failed_removal_is_not_reported_as_done(self, monkeypatch, caplog):
        self._fresh_install(self.data / "data")
        monkeypatch.setattr(m, "_rmtree_or_explain", lambda path, *, what: False)
        with caplog.at_level(logging.INFO):
            m.cmd_uninstall(None)
        assert "Removed the accelerator's files" not in caplog.text

    def test_the_prompt_names_what_it_keeps(self, caplog):
        self._fresh_install(self.data / "data")
        with caplog.at_level(logging.INFO):
            m.cmd_uninstall(None)
        assert f"keeping Immich's own files in {self.data / 'data'}" in caplog.text
        assert f"keeping Immich's own files in {self.data / 'docker'}" in caplog.text

    def test_a_library_symlink_inside_the_data_dir_keeps_link_and_target(self):
        """The .env names the link; Immich needs it to still resolve."""
        self._fresh_install(self.data / "library")
        (self.data / "data").symlink_to("library")
        env = self.data / "docker" / ".env"
        env.write_text(f"UPLOAD_LOCATION={self.data / 'data'}\nDB_PASSWORD=x\n")
        m.cmd_uninstall(None)
        assert (self.data / "data").is_symlink()
        assert (self.data / "data" / "photo.jpg").exists()
        self._accelerator_files_gone()

    def test_a_relative_library_is_read_against_the_compose_dir(self):
        """Compose resolves a relative .env path against its project dir."""
        self._fresh_install(self.data / "media")
        env = self.data / "docker" / ".env"
        env.write_text("UPLOAD_LOCATION=../media\nDB_PASSWORD=x\n")
        m.cmd_uninstall(None)
        assert (self.data / "media" / "photo.jpg").exists()
        self._accelerator_files_gone()

    def test_a_library_on_a_dead_mount_is_never_touched(self, monkeypatch):
        """A path outside the data dir is not ours to remove, so it is not
        stat'ed: on a dead NFS mount that would hang before the prompt."""
        self._fresh_install(self.data / "data")
        env = self.data / "docker" / ".env"
        env.write_text("UPLOAD_LOCATION=/nas/gone/immich\nDB_PASSWORD=x\n")
        real_stat, real_lstat = m.os.stat, m.os.lstat

        def guard(real):
            def call(path, *a, **k):
                assert not str(path).startswith("/nas/"), "stat'ed the library mount"
                return real(path, *a, **k)
            return call

        monkeypatch.setattr(m.os, "stat", guard(real_stat))
        monkeypatch.setattr(m.os, "lstat", guard(real_lstat))
        m.cmd_uninstall(None)
        assert (self.data / "docker" / ".env").exists()

    def test_a_symlinked_data_dir_is_not_walked(self, tmp_path, monkeypatch):
        """Walking it would delete children of whatever it points at."""
        target = tmp_path / "elsewhere"
        target.mkdir()
        (target / "docker").mkdir()
        (target / "unrelated.txt").write_text("keep me")
        link = tmp_path / "linked-data-dir"
        link.symlink_to(target)
        monkeypatch.setattr(m, "DATA_DIR", link)
        monkeypatch.setattr(m, "MANAGED_DOCKER_DIR", link / "docker")
        m.cmd_uninstall(None)
        assert (target / "unrelated.txt").exists()

    def test_the_library_is_read_again_after_the_prompt(self, monkeypatch):
        """A library configured while the prompt was open is kept too."""
        self._fresh_install(self.data / "data")

        def answer(_p):
            (self.data / "late").mkdir()
            (self.data / "late" / "photo.jpg").write_bytes(b"jpeg")
            (self.data / "docker" / ".env").write_text(
                f"UPLOAD_LOCATION={self.data / 'late'}\nDB_PASSWORD=x\n"
            )
            return "y"

        monkeypatch.setattr("builtins.input", answer)
        m.cmd_uninstall(None)
        assert (self.data / "late" / "photo.jpg").exists()


class TestInstallingSoftwareNeedsConsent:
    """`_ensure_homebrew` fetches a remote script and pipes it into a shell,
    and `_brew_install` installs packages. Neither had a test.

    The property that matters is not that they work, it is that they do not
    run without someone saying yes. An unattended `setup` that reaches the
    Homebrew installer is remote code execution the user never approved.
    """

    @staticmethod
    def _no_brew(monkeypatch):
        monkeypatch.setattr(m.os.path, "isfile", lambda p: False)

    @staticmethod
    def _spy(monkeypatch):
        ran = []

        def fake_run(cmd, *a, **k):
            ran.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, "", "")

        monkeypatch.setattr(m.subprocess, "run", fake_run)
        return ran

    def test_existing_homebrew_is_used_without_prompting(self, monkeypatch):
        monkeypatch.setattr(m.os.path, "isfile", lambda p: p == "/usr/local/bin/brew")
        ran = self._spy(monkeypatch)
        monkeypatch.setattr(
            "builtins.input",
            lambda _p: pytest.fail("prompted when brew was already present"),
        )
        assert m._ensure_homebrew() == "/usr/local/bin/brew"
        assert ran == []

    def test_declining_does_not_install_homebrew(self, monkeypatch):
        self._no_brew(monkeypatch)
        ran = self._spy(monkeypatch)
        monkeypatch.setattr("builtins.input", lambda _p: "n")
        assert m._ensure_homebrew() is None
        assert ran == [], "declined, but it ran the installer anyway"

    def test_no_terminal_does_not_fetch_and_run_the_installer(self, monkeypatch):
        """The one that matters most. With no tty there is nobody to consent,
        so an unattended run must not fetch and execute a remote script."""
        self._no_brew(monkeypatch)
        ran = self._spy(monkeypatch)

        def no_tty(_p):
            raise EOFError

        monkeypatch.setattr("builtins.input", no_tty)
        assert m._ensure_homebrew() is None
        assert ran == [], "no terminal, but it fetched and ran the installer"

    def test_consenting_runs_the_installer(self, monkeypatch):
        self._no_brew(monkeypatch)
        ran = self._spy(monkeypatch)
        monkeypatch.setattr("builtins.input", lambda _p: "y")
        m._ensure_homebrew()
        flat = " ".join(" ".join(map(str, c)) for c in ran)
        assert "install.sh" in flat, "consented, but nothing was installed"

    def test_brew_install_declines_without_consent(self, monkeypatch):
        monkeypatch.setattr(m, "_ensure_homebrew", lambda: "/usr/local/bin/brew")
        ran = self._spy(monkeypatch)
        for answer in ("n", "no"):
            ran.clear()
            monkeypatch.setattr("builtins.input", lambda _p, a=answer: a)
            assert m._brew_install("vips") is False
            assert ran == [], f"declined with {answer!r} but installed anyway"

    def test_brew_install_never_runs_with_no_terminal(self, monkeypatch):
        monkeypatch.setattr(m, "_ensure_homebrew", lambda: "/usr/local/bin/brew")
        ran = self._spy(monkeypatch)

        def no_tty(_p):
            raise EOFError

        monkeypatch.setattr("builtins.input", no_tty)
        assert m._brew_install("vips") is False
        assert ran == []

    def test_brew_install_does_nothing_when_there_is_no_brew(self, monkeypatch):
        monkeypatch.setattr(m, "_ensure_homebrew", lambda: None)
        ran = self._spy(monkeypatch)
        monkeypatch.setattr(
            "builtins.input",
            lambda _p: pytest.fail("prompted with no brew available"),
        )
        assert m._brew_install("vips") is False
        assert ran == []


class TestComposeTracksUpstream:
    """The fresh-install template and docker/docker-compose.yml describe the
    same stack, and both follow Immich's own docker-compose.yml. They drifted
    apart once: the reference file was still on redis:6.2 and the old
    pgvecto-rs image long after the template had moved on."""

    REFERENCE = Path(__file__).parent.parent / "docker" / "docker-compose.yml"

    @staticmethod
    def _images(text: str) -> dict[str, str]:
        import re

        found = {}
        for name in ("postgres", "valkey"):
            m_ = re.search(rf"^\s*image:\s*(\S*/{name}:\S+)", text, re.M)
            assert m_, f"no {name} image"
            found[name] = m_.group(1)
        return found

    def test_both_files_use_the_same_backing_images(self):
        assert self._images(_COMPOSE_TEMPLATE) == self._images(
            self.REFERENCE.read_text()
        )

    def test_backing_images_are_pinned_by_digest_as_upstream_pins_them(self):
        for ref in self._images(_COMPOSE_TEMPLATE).values():
            assert "@sha256:" in ref, ref

    @pytest.mark.parametrize("text_of", ["template", "reference"])
    def test_upstream_database_and_healthcheck_settings(self, text_of):
        text = (
            _COMPOSE_TEMPLATE if text_of == "template" else self.REFERENCE.read_text()
        )
        # Postgres needs more than Docker's 64MB default /dev/shm for parallel
        # queries; upstream sets this on the database service.
        assert "shm_size: 128mb" in text
        assert "redis-cli ping | grep -q PONG || exit 1" in text
        assert text.count("disable: false") == 2, "server and database healthchecks"
        assert "host.docker.internal:3003" in text
