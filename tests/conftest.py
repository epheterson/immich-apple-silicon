"""Shared fixtures for immich-accelerator tests."""

from __future__ import annotations

import contextlib
import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


@pytest.fixture
def fake_mac():
    """Build a Mac carrying both Homebrew prefixes, Apple Silicon listed first.

    Shared rather than copied because the thing under test is that *one* rule
    decides which prefix holds this install. Two copies of the setup is how
    the halves drift apart again.

    *brew_in* names the prefixes that have a brew binary, *accelerator_in* the
    one (if any) our formula is installed into. Yields the two prefix paths.
    """

    @contextlib.contextmanager
    def _build(tmp_path, *, brew_in=(), accelerator_in=None):
        import immich_accelerator.__main__ as m

        for name in ("arm", "x86"):
            (tmp_path / name / "bin").mkdir(parents=True, exist_ok=True)
        for name in brew_in:
            brew = tmp_path / name / "bin" / "brew"
            brew.write_text("#!/bin/sh\n")
            brew.chmod(0o755)
        if accelerator_in:
            d = tmp_path / accelerator_in / "opt/immich-accelerator/bin"
            d.mkdir(parents=True, exist_ok=True)
            (d / "immich-accelerator").write_text("#!/bin/sh\n")

        prefixes = (str(tmp_path / "arm"), str(tmp_path / "x86"))
        m._brew_prefix.cache_clear()
        with patch.object(m, "_BREW_PREFIXES", prefixes):
            try:
                yield prefixes
            finally:
                m._brew_prefix.cache_clear()

    return _build


@pytest.fixture(autouse=True)
def no_real_machine_reads(monkeypatch):
    """Stop tests seeing the accelerator that is running on this machine.

    The suite passed on a laptop that does not run the product and failed
    eight ways on the Mac that does, which is the worst possible split: the
    people most likely to run the tests are the ones actually using the thing.
    Both outside contributors had already started writing "pre-existing
    failures, unrelated" in their pull requests, and a suite that is red for
    everyone who runs the product teaches everyone to ignore red.

    Six routes in, all closed here. read_pid("worker") falls back to a global
    process scan and adopts a live production worker, so "no pid file" tests
    found one anyway. _ml_ping opens a real HTTP connection to localhost:3003
    and the real ML service answers, so "ML is down, restart it" tests saw it
    up. ml_port_state runs lsof against the configured port and the real ML
    service is listening on it, so "start the engine" tests were refused a start
    on the grounds that the machine's own production service was in the way.
    port_in_use opens a TCP connection to the same port and gets one, so
    wait_for_port_free never returned true and anything gated on it declined to
    act. A test that wants any of these behaviours patches it back explicitly.
    """
    import immich_accelerator.__main__ as m

    monkeypatch.setattr(m, "_adopt_live_worker", lambda: None)
    # The other door to the same scan. kill_pid("worker") ends with
    # _kill_all_worker_processes, which SIGTERMs every process ps lists as an
    # Immich worker, so test_kill_pid_sends_sigterm stopped the production
    # worker on the Mini every time the suite ran there.
    monkeypatch.setattr(m, "_scan_worker_pids", lambda: [])
    monkeypatch.setattr(m, "_ml_ping", lambda *a, **k: False)
    monkeypatch.setattr(m, "ml_port_state", lambda *a, **k: m.PORT_FREE)
    monkeypatch.setattr(m, "port_in_use", lambda *a, **k: False)
    # The watch loops compare the checkout's VERSION with the installed brew
    # formula's, and on a release branch they differ, so the loop concluded
    # "upgraded on disk", ran the real cmd_stop and returned before the step
    # the test was checking.
    monkeypatch.setattr(m, "_upgraded_on_disk", lambda: False)
    # cmd_watch claims the supervisor role by setting this and never clears it,
    # because a process runs one command. A test process runs hundreds, so a
    # test that drives cmd_watch would otherwise leave every later test
    # believing it supervises the ML service.
    monkeypatch.setattr(m, "_SUPERVISING_ML", m._SUPERVISING_ML)
    yield


@pytest.fixture(autouse=True)
def tmp_data_dir(tmp_path, monkeypatch):
    """Point every module-level path at a temp directory.

    Every one of these is bound at import time off the real home, so anything
    left unpatched here is a path from the test straight into the user's
    production install. LOCK_FILE is the one that bites hardest: cmd_start
    takes a real flock on it, the release process runs pytest on the same Mac
    that runs production (CLAUDE.md: the Mini is the release gate), and tests
    that drive the real cmd_start would otherwise contend with the live
    watcher for the production start lock. Either the test hangs on the 180s
    timeout, or the watcher's worker restart stalls for the length of the
    suite and Immich sits with no worker while the tests pass.

    Same class of trap as read_pid's global process scan: the fixture looks
    isolating and is not.
    """
    # Under the brew service, cmd_watch would ask brew to restart the real
    # service (_move_onto_launcher). A test run from that environment must not.
    monkeypatch.delenv("XPC_SERVICE_NAME", raising=False)
    monkeypatch.delenv("IMMICH_ACCELERATOR_LAUNCHER", raising=False)
    data_dir = tmp_path / ".immich-accelerator"
    data_dir.mkdir()
    pid_dir = data_dir / "pids"
    pid_dir.mkdir()
    log_dir = data_dir / "logs"
    log_dir.mkdir()
    config_file = data_dir / "config.json"
    lock_file = data_dir / "start.lock"
    pause_file = data_dir / "paused.json"
    notice_file = data_dir / "notice.json"
    synthetic_conf = tmp_path / "synthetic.d" / "immich-accelerator"
    synthetic_conf.parent.mkdir(parents=True, exist_ok=True)
    legacy_synthetic = tmp_path / "synthetic.conf"

    with patch.multiple(
        "immich_accelerator.__main__",
        DATA_DIR=data_dir,
        CONFIG_FILE=config_file,
        PID_DIR=pid_dir,
        LOG_DIR=log_dir,
        LOCK_FILE=lock_file,
        PAUSE_FILE=pause_file,
        NOTICE_FILE=notice_file,
        LAUNCHER_MOVE_FILE=data_dir / "launcher-move.version",
        # A fresh install's Immich stack. uninstall reads its .env (#212).
        MANAGED_DOCKER_DIR=data_dir / "docker",
        AUTO_REQUEUE_FILE=data_dir / "auto-requeue.json",
        # The watch loop's daily re-queue asks Immich over HTTP. Never from a
        # test: None is "could not ask", which leaves Immich alone.
        immich_busy=MagicMock(return_value=None),
        # A real install has this file, and two tests wrote to and removed the
        # user's actual /etc/synthetic.d entry.
        SYNTHETIC_CONF=synthetic_conf,
        LEGACY_SYNTHETIC_CONF=legacy_synthetic,
        # reconcile_ml's "has it been quiet too long" timer. Module state, so a
        # test that leaves it set decides the outcome of the next one; patching
        # it here means every test starts from "no silence recorded yet".
        _ml_unresponsive_since=None,
    ):
        # dashboard.py binds its own CONFIG_FILE off the real home, and its
        # request handlers re-read it, so they answer from the user's live
        # install. test_api_requeue_no_api_key builds an app with no API key and
        # asserts a 400: on a Mac whose config.json has one, the handler read
        # that file, found a key, and returned 200. Green everywhere except on
        # the machines of the people using the product, again.
        dashboard = sys.modules.get("immich_accelerator.dashboard")
        if dashboard is not None:
            monkeypatch.setattr(dashboard, "CONFIG_FILE", config_file)
        yield {
            "data_dir": data_dir,
            "config_file": config_file,
            "pid_dir": pid_dir,
            "log_dir": log_dir,
            "lock_file": lock_file,
            "pause_file": pause_file,
            "notice_file": notice_file,
        }


@pytest.fixture
def sample_config():
    """A realistic config dict."""
    return {
        "version": "2.6.3",
        "server_dir": "/Users/test/.immich-accelerator/server/2.6.3",
        "node": "/opt/homebrew/bin/node",
        "db_hostname": "localhost",
        "db_port": "5432",
        "db_username": "postgres",
        "db_password": "secret",
        "db_name": "immich",
        "redis_hostname": "localhost",
        "redis_port": "6379",
        "upload_mount": "/Volumes/photos/upload",
        "ffmpeg_path": "/opt/homebrew/bin/ffmpeg",
        "ml_dir": "/Users/test/immich-ml-metal",
        "ml_port": 3003,
        "api_key": "test-api-key-123",
        "immich_url": "http://localhost:2283",
    }


@pytest.fixture
def saved_config(tmp_data_dir, sample_config):
    """Write sample_config to the temp config file and return it."""
    config_file = tmp_data_dir["config_file"]
    config_file.write_text(json.dumps(sample_config, indent=2))
    os.chmod(config_file, 0o600)
    return sample_config
