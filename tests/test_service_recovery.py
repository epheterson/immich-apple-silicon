"""Things the accelerator depends on go away, and it survives them.

Covers the library disappearing off a network mount, and the ML engine wedging
and being replaced without silently downgrading to the slow one.

macOS drops SMB and NFS mounts on sleep, on a flaky network, and when a NAS
reboots. Immich stores absolute paths, so every job then fails instantly on
ENOENT: nothing crashes, the queue drains into failures, and the logs never
name the cause. These cover noticing it, pausing, putting the mount back, and
starting again.
"""

import argparse
import json
import os
import signal
import socket
import subprocess
from unittest.mock import MagicMock, patch

import pytest

import immich_accelerator.__main__ as m

# Captured at import, before no_real_machine_reads replaces it: the tests below
# are the ones that want the real thing.
REAL_ML_PORT_STATE = m.ml_port_state
REAL_PORT_IN_USE = m.port_in_use

MOUNT_OUTPUT = """/dev/disk2s4s1 on / (apfs, sealed, local, read-only, journaled)
devfs on /dev (devfs, local, nobrowse)
//user@nas/photos on /Volumes/photos (smbfs, nodev, nosuid)
//user@nas/Time%20Machine on /Volumes/Time Machine (smbfs, nobrowse)
nas:/volume1/media on /nas (nfs, nodev)
/dev/disk1s2 on /Volumes/Fast Storage (hfs, local, journaled)
"""


def _mount(output=MOUNT_OUTPUT):
    """Answer /sbin/mount with the table, and let a resolve child resolve.

    The two are different questions and used to share one mock, so the child
    that resolves symlinks was handed the mount table as its answer.
    """

    def run(argv, **kw):
        if argv and str(argv[0]).endswith("mount"):
            return MagicMock(stdout=output, returncode=0)
        if len(argv) >= 3 and "resolve" in str(argv[2]):
            import pathlib as _p

            return MagicMock(stdout=str(_p.Path(argv[3]).resolve()), returncode=0)
        return MagicMock(stdout="", returncode=1)

    return patch.object(m.subprocess, "run", side_effect=run)


def drive_watch(cfg, ready, pids=None, recipe=None, seconds_per_cycle=60.0):
    """Run the real watch loop over a scripted sequence of mount states.

    `ready` is now "is the mount present", read from the mount table, not "did
    a file read succeed". The clock advances a cycle's worth per check, so tests
    can express "gone for two minutes" rather than counting monotonic() calls,
    which the loop makes from several places.
    """
    cfg = dict(cfg)
    cfg.setdefault(
        "mount_recipe", {"fstype": "nfs", "spec": "n:/v", "mountpoint": "/nas"}
    )
    pids = dict(pids or {})
    clock = {"t": 1000.0}
    results = list(ready)

    def mount_state(_point):
        clock["t"] += seconds_per_cycle
        return results.pop(0) if results else True

    mocks = {
        "load_config": MagicMock(
            side_effect=[dict(cfg)] * (len(ready) + 1) + [KeyboardInterrupt()]
        ),
        "is_mounted": MagicMock(side_effect=mount_state),
        "media_io_healthy": MagicMock(return_value=(True, "")),
        "read_pid": MagicMock(side_effect=lambda n: pids.get(n)),
        "kill_pid": MagicMock(side_effect=lambda n, **kw: pids.pop(n, None)),
        "cmd_start": MagicMock(),
        "cmd_stop": MagicMock(),
        "reconcile_components": MagicMock(),
        "cap_service_logs": MagicMock(),
        "_upgraded_on_disk": MagicMock(return_value=False),
        "_worker_fd_total": MagicMock(return_value=None),
        "mount_recipe_for": MagicMock(return_value=recipe),
        "save_config": MagicMock(),
        "_attempt_remount": MagicMock(),
        "diagnose_worker_log": MagicMock(return_value=None),
        "log": MagicMock(),
    }
    with patch.multiple(m, **mocks), patch.object(
        m.time, "monotonic", side_effect=lambda: clock["t"]
    ):
        m._watch_worker(dict(cfg))
    return mocks


class TestMountRecipe:
    """What we record while the mount is healthy, since it cannot be read back
    once the mount is gone."""

    def test_finds_the_smb_share_under_the_library(self):
        with _mount():
            r = m.mount_recipe_for("/Volumes/photos/library")
        assert r == {
            "fstype": "smbfs",
            "spec": "//user@nas/photos",
            "mountpoint": "/Volumes/photos",
        }

    def test_finds_an_nfs_mount_at_a_custom_path(self):
        """The whole point of replaying the recipe: NAS users mount at /nas,
        not at /Volumes/<share>, and Immich's database says /nas."""
        with _mount():
            r = m.mount_recipe_for("/nas/photos/upload")
        assert r["fstype"] == "nfs"
        assert r["mountpoint"] == "/nas"

    def test_mount_points_containing_spaces_parse(self):
        """Split on the first ' on ', not the last: '/Volumes/Time Machine'
        contains no ' on ' but plenty of paths do, and a mis-split silently
        records a mount point that does not exist."""
        with _mount():
            r = m.mount_recipe_for("/Volumes/Time Machine/x")
        assert r["mountpoint"] == "/Volumes/Time Machine"
        assert r["spec"] == "//user@nas/Time%20Machine"

    def test_local_disks_are_never_recorded(self):
        """Remounting an APFS volume is not our business, and pretending we
        could would turn a dead disk into a retry loop."""
        with _mount():
            assert m.mount_recipe_for("/Volumes/Fast Storage/photos") is None
            assert m.mount_recipe_for("/var/lib/photos") is None

    def test_the_longest_matching_mount_wins(self):
        nested = MOUNT_OUTPUT + "//user@nas/inner on /nas/inner (smbfs, nodev)\n"
        with _mount(nested):
            assert m.mount_recipe_for("/nas/inner/photos")["mountpoint"] == "/nas/inner"

    def test_a_path_reached_through_a_symlink_still_matches(self, tmp_path):
        """/sbin/mount reports resolved paths. On a real Mac /tmp is a symlink
        to /private/tmp, and an unresolved compare silently finds no mount at
        all, which reads as "nothing to remount" rather than as a bug."""
        real = tmp_path / "real"
        real.mkdir()
        link = tmp_path / "link"
        link.symlink_to(real)
        out = f"nas:/vol on {real} (nfs, nodev)\n"
        with _mount(out):
            r = m.mount_recipe_for(str(link / "photos"))
        assert r is not None and r["mountpoint"] == str(real)

    def test_survives_mount_being_unavailable(self):
        with patch.object(m.subprocess, "run", side_effect=OSError("boom")):
            assert m.mount_recipe_for("/nas") is None


class TestRemount:
    RECIPE = {"fstype": "smbfs", "spec": "//user@nas/photos", "mountpoint": "/nas"}

    def _run(self, returncode=0, stderr=""):
        return patch.object(
            m.subprocess,
            "run",
            return_value=MagicMock(returncode=returncode, stderr=stderr, stdout=""),
        )

    def test_smb_mounts_without_ever_prompting(self, tmp_path):
        """No terminal is attached to a launchd watcher. Without -N,
        mount_smbfs waits for a password that nobody can type and the watch
        loop is wedged for good."""
        recipe = dict(self.RECIPE, mountpoint=str(tmp_path / "nas"))
        with self._run() as run:
            ok, _ = m.remount(recipe)
        assert ok
        assert run.call_args.args[0][:2] == ["/sbin/mount_smbfs", "-N"]

    def test_the_mount_point_is_created_if_it_vanished(self, tmp_path):
        point = tmp_path / "nas" / "photos"
        with self._run():
            m.remount(dict(self.RECIPE, mountpoint=str(point)))
        assert point.is_dir()

    def test_a_rejected_password_is_reported_as_auth(self, tmp_path):
        recipe = dict(self.RECIPE, mountpoint=str(tmp_path / "nas"))
        with self._run(
            1, "mount_smbfs: server rejected the connection: " "Authentication error"
        ):
            ok, reason = m.remount(recipe)
        assert not ok and reason == "auth"

    def test_a_network_failure_is_not_auth(self, tmp_path):
        recipe = dict(self.RECIPE, mountpoint=str(tmp_path / "nas"))
        with self._run(1, "mount_smbfs: server connection failed: " "No route to host"):
            ok, reason = m.remount(recipe)
        assert not ok and reason != "auth"

    def test_a_hung_server_does_not_hang_the_watcher(self, tmp_path):
        recipe = dict(self.RECIPE, mountpoint=str(tmp_path / "nas"))
        with patch.object(
            m.subprocess, "run", side_effect=subprocess.TimeoutExpired("mount", 60)
        ):
            ok, reason = m.remount(recipe)
        assert not ok and "timed out" in reason


class TestRemountBackoff:
    """Retrying is fine. Retrying a password we already know is wrong, every
    thirty seconds, forever, is how an account gets locked."""

    @pytest.fixture(autouse=True)
    def _mount_is_gone(self):
        """These tests are about the backoff, so the mount must read as absent.
        Without this they consult the real mount table and pass or fail
        depending on whether the developer's machine happens to have the
        recipe's mount point mounted, which is how they passed on a laptop and
        failed on the Mac serving a library."""
        with patch.object(m, "is_mounted", return_value=False):
            yield

    CFG = {
        "mount_recipe": {
            "fstype": "smbfs",
            "spec": "//user@nas/photos",
            "mountpoint": "/nas",
        }
    }

    def test_a_rejected_password_stops_all_further_attempts(self):
        state: dict = {}
        with patch.object(
            m, "remount", return_value=(False, "auth")
        ) as r, patch.object(m, "log"):
            for _ in range(20):
                m._attempt_remount(dict(self.CFG), state)
        assert r.call_count == 1, "must never retry credentials the server refused"
        assert state["blocked"]

    def test_a_network_failure_backs_off_instead_of_hammering(self):
        """The first retry is immediate, the next is a minute later. Without
        the wait a NAS that is off overnight gets 2880 mount attempts."""
        state: dict = {}
        clock = [1000.0]
        with patch.object(
            m, "remount", return_value=(False, "down")
        ) as r, patch.object(
            m.time, "monotonic", side_effect=lambda: clock[0]
        ), patch.object(
            m, "log"
        ):
            m._attempt_remount(dict(self.CFG), state)
            assert r.call_count == 1
            clock[0] += 30  # next watch cycle
            m._attempt_remount(dict(self.CFG), state)
            assert r.call_count == 1, "30s in, still inside the 60s backoff"
            clock[0] += 40
            m._attempt_remount(dict(self.CFG), state)
            assert r.call_count == 2

    def test_nothing_is_attempted_without_a_recorded_recipe(self):
        with patch.object(m, "remount") as r, patch.object(m, "log"):
            m._attempt_remount({}, {})
        r.assert_not_called()

    def test_success_clears_the_backoff(self):
        """The clock is pinned: monotonic() counts from boot, so leaving it real
        makes this pass on a long-running Mac and fail on a fresh CI container,
        where not enough time has elapsed to clear the backoff window."""
        state = {"attempts": 3, "last": 1.0}
        with patch.object(m, "remount", return_value=(True, "")), patch.object(
            m.time, "monotonic", return_value=100_000.0
        ), patch.object(m, "log"):
            m._attempt_remount(dict(self.CFG), state)
        assert state == {}


@pytest.fixture(autouse=True)
def _no_real_waiting():
    """The loop sleeps 30s a cycle and installs a SIGTERM handler; neither is
    what these tests are about."""
    with patch("time.sleep"), patch("signal.signal"):
        yield


class TestWatchLoopPausesOnMissingLibrary:
    """The behaviour that matters: the running service reacts."""

    CFG = {
        "worker": True,
        "ml": False,
        "upload_mount": "/nas/photos",
        "media_id": "abc123",
        "mount_recipe": {
            "fstype": "nfs",
            "spec": "nas:/volume1/media",
            "mountpoint": "/nas",
        },
    }

    def _drive(self, cfg, ready, **kw):
        return drive_watch(cfg, ready, **kw)

    def test_the_worker_is_stopped_when_the_library_disappears(self, tmp_data_dir):
        mocks = self._drive(self.CFG, [False, False, False], pids={"worker": 4242})
        assert "worker" in [c.args[0] for c in mocks["kill_pid"].call_args_list]

    def test_the_worker_is_not_restarted_into_a_missing_library(self, tmp_data_dir):
        """We kill the worker, then the crash-check further down the same cycle
        sees no pid and would restart it. If the pause does not skip the rest of
        the cycle the worker is back within seconds and every job still fails,
        so this models the kill actually taking effect.
        """
        live = {"worker": 4242}
        mocks = {
            "load_config": MagicMock(
                side_effect=[dict(self.CFG), dict(self.CFG), KeyboardInterrupt()]
            ),
            "is_mounted": MagicMock(return_value=False),
            "media_io_healthy": MagicMock(return_value=(True, "")),
            "read_pid": MagicMock(side_effect=lambda n: live.get(n)),
            "kill_pid": MagicMock(side_effect=lambda n, **kw: live.pop(n, None)),
            "cmd_start": MagicMock(),
            "cmd_stop": MagicMock(),
            "reconcile_components": MagicMock(),
            "cap_service_logs": MagicMock(),
            "_upgraded_on_disk": MagicMock(return_value=False),
            "_worker_fd_total": MagicMock(return_value=None),
            "mount_recipe_for": MagicMock(return_value=None),
            "save_config": MagicMock(),
            "_attempt_remount": MagicMock(),
            "diagnose_worker_log": MagicMock(return_value=None),
            "log": MagicMock(),
        }
        with patch.multiple(m, **mocks):
            m._watch_worker(dict(self.CFG))
        mocks["cmd_start"].assert_not_called()

    def test_a_remount_is_attempted_while_it_is_down(self, tmp_data_dir):
        mocks = self._drive(self.CFG, [False])
        mocks["_attempt_remount"].assert_called_once()

    def test_the_worker_starts_again_when_the_library_returns(self, tmp_data_dir):
        """Gone, then back. Nobody should have to notice this happened, which
        is the entire point of a service that runs unattended."""
        mocks = self._drive(self.CFG, [False, True])
        assert mocks["cmd_start"].called, "worker must come back by itself"

    def test_the_recipe_is_recorded_while_the_mount_is_healthy(self, tmp_data_dir):
        """Recorded now or never: /sbin/mount cannot describe a mount that is
        already gone."""
        recipe = {"fstype": "nfs", "spec": "nas:/x", "mountpoint": "/nas"}
        cfg = {k: v for k, v in self.CFG.items() if k != "mount_recipe"}
        mocks = self._drive(cfg, [True], pids={"worker": 999}, recipe=recipe)
        assert mocks["save_config"].called, "a recipe we never saved is no recipe"
        assert mocks["save_config"].call_args.args[0]["mount_recipe"] == recipe

    def test_an_unchanged_recipe_is_not_rewritten_every_cycle(self, tmp_data_dir):
        """config.json would otherwise be rewritten twice a minute forever."""
        recipe = self.CFG["mount_recipe"]
        mocks = self._drive(self.CFG, [True, True], pids={"worker": 999}, recipe=recipe)
        mocks["save_config"].assert_not_called()

    def test_a_library_with_no_recorded_mount_is_never_judged(self, tmp_data_dir):
        """A local disk, or a library not yet seen healthy, has no absence to
        detect. Judging it anyway is how a working machine gets stopped."""
        assert m.library_mount_gone({}) == (False, "")
        assert m.library_mount_gone({"upload_mount": "/nas"}) == (False, "")

    def test_a_recorded_mount_that_is_present_is_not_gone(self, tmp_data_dir):
        cfg = {"upload_mount": "/nas/immich", "mount_recipe": {"mountpoint": "/nas"}}
        with patch.object(m, "is_mounted", return_value=True):
            assert m.library_mount_gone(cfg) == (False, "/nas")

    def test_a_recorded_mount_missing_from_the_table_is_gone(self, tmp_data_dir):
        cfg = {"upload_mount": "/nas/immich", "mount_recipe": {"mountpoint": "/nas"}}
        with patch.object(m, "is_mounted", return_value=False):
            assert m.library_mount_gone(cfg) == (True, "/nas")

    def test_a_recipe_without_a_library_path_is_not_judged(self, tmp_data_dir):
        """A recipe that cannot be shown to cover the configured library says
        nothing about it."""
        cfg = {"mount_recipe": {"mountpoint": "/nas"}}
        with patch.object(m, "is_mounted", return_value=False):
            assert m.library_mount_gone(cfg) == (False, "")


class TestPauseIsVisible:
    """A worker that is down for a reason must say so. Otherwise status reads
    "stopped", the user starts it by hand, and it fails every job again."""

    def test_status_explains_a_paused_worker(self, tmp_data_dir, capsys):
        m.set_paused("library-unreachable", "/nas/photos")
        with patch.object(m, "read_pid", return_value=None), patch.object(
            m, "log"
        ) as log:
            m.cmd_status(None)
        said = " ".join(str(c) for c in log.warning.call_args_list)
        assert "/nas/photos" in said
        assert "not reachable" in said

    def test_an_explicit_stop_clears_the_marker(self, tmp_data_dir):
        """Otherwise `stop` leaves status blaming the NAS for a worker the user
        turned off on purpose."""
        m.set_paused("library-unreachable", "/nas")
        with patch.object(m, "kill_pid", return_value=False), patch.object(m, "log"):
            m.cmd_stop(None)
        assert m.read_paused() is None

    def test_a_stale_marker_does_not_outlive_the_watcher(self, tmp_data_dir):
        m.set_paused("library-unreachable", "/nas")
        mocks = {
            "load_config": MagicMock(side_effect=[{"worker": True}, KeyboardInterrupt()]),
            "is_mounted": MagicMock(return_value=True),
            "media_io_healthy": MagicMock(return_value=(True, "")),
            "read_pid": MagicMock(return_value=999),
            "kill_pid": MagicMock(),
            "cmd_start": MagicMock(),
            "cmd_stop": MagicMock(),
            "reconcile_components": MagicMock(),
            "cap_service_logs": MagicMock(),
            "_upgraded_on_disk": MagicMock(return_value=False),
            "log": MagicMock(),
        }
        with patch.multiple(m, **mocks):
            m._watch_worker({"worker": True})
        assert m.read_paused() is None

    def test_the_marker_is_written_when_the_library_drops(self, tmp_data_dir):
        cfg = {"worker": True, "upload_mount": "/nas/photos", "media_id": "x"}
        drive_watch(cfg, [False, False, False])
        marker = m.read_paused()
        assert marker and marker["detail"] == "/nas/photos"


class TestMLRestartDoesNotDowngradeTheEngine:
    """A wedged native engine that is killed and restarted too quickly fails to
    bind, and the caller falls back to the Python venv. The Mac then runs on
    the slow engine indefinitely, with one warning line to show for it.
    """

    def test_a_restart_waits_for_the_port_to_be_released(self):
        busy = [True, True, False]
        with patch.object(m, "port_in_use", side_effect=lambda p: busy.pop(0)), patch.object(
            m.time, "sleep"
        ):
            assert m.wait_for_port_free(3003, timeout=5) is True

    def test_a_port_that_never_frees_is_reported(self):
        with patch.object(m, "port_in_use", return_value=True), patch.object(
            m.time, "sleep"
        ):
            assert m.wait_for_port_free(3003, timeout=0.1) is False

    def test_a_wedged_service_is_not_replaced_while_it_holds_the_port(self):
        """Starting anyway is what silently downgrades the engine."""
        cfg = {"ml": True, "ml_port": 3003}
        with patch.object(m, "_component_enabled", return_value=True), patch.object(
            m, "read_pid", return_value=4242
        ), patch.object(m, "_ml_ping", return_value=False), patch.object(
            m, "kill_pid"
        ), patch.object(
            m, "wait_for_port_free", return_value=False
        ), patch.object(
            m, "_start_ml_service"
        ) as start, patch.object(
            m, "log"
        ), patch.object(
            m, "_ml_unresponsive_since", (4242, 0.0)
        ), patch.object(
            m.time, "monotonic", return_value=10_000.0
        ):
            m.reconcile_ml(cfg)
        start.assert_not_called()


class TestMLAdoption:
    """A pidfile can go missing while the process it named is healthy. The
    watcher then pinged the port, got an answer from a process it had no PID
    for, and classified its own engine as somebody else's service to leave
    alone: status said stopped while ML served, and nothing would have
    restarted it if it wedged. Four days of that on the release Mac.
    """

    NATIVE = "/opt/homebrew/opt/immich-accelerator/libexec/native-ml/immich-ml-native serve 3003"
    VENV = "/opt/homebrew/Cellar/immich-accelerator/1.10.0/libexec/ml/venv/bin/python3.11 -m src.main"
    DOCKER = "/usr/local/bin/com.docker.backend -watchdog -native-api"

    def _ps(self, cmd, lsof_works=True):
        """Model the two shapes of ps this uses, plus lsof.

        `ps -axo pid=,command=` lists every process, which is how an engine of
        ours is found without lsof; `ps -o command= -p PID` identifies one.
        lsof_works=False is the release Mac, where a network mount stalls it.
        """

        def run(argv, **kw):
            if argv[0].endswith("lsof"):
                if not lsof_works:
                    raise subprocess.TimeoutExpired("lsof", 10)
                return MagicMock(stdout="64933\n")
            if "-axo" in argv:
                return MagicMock(stdout=f"64933 {cmd}\n1 /sbin/launchd\n")
            return MagicMock(stdout=cmd)

        return patch.multiple(
            m,
            subprocess=MagicMock(run=MagicMock(side_effect=run), TimeoutExpired=subprocess.TimeoutExpired, SubprocessError=subprocess.SubprocessError),
            port_in_use=MagicMock(return_value=True),
        )

    def test_our_native_engine_is_adopted(self, tmp_data_dir):
        with self._ps(self.NATIVE), patch.object(m, "log"):
            assert m.adopt_live_ml({"ml_port": 3003}) == 64933
        assert (tmp_data_dir["pid_dir"] / "ml.pid").exists(), "adoption must persist"

    def test_our_venv_engine_is_adopted(self, tmp_data_dir):
        with self._ps(self.VENV), patch.object(m, "log"):
            assert m.adopt_live_ml({"ml_port": 3003}) == 64933

    def test_somebody_elses_service_is_left_alone(self, tmp_data_dir):
        """Docker's own ML container serves the same port on plenty of setups.
        Adopting it would have us kill and restart a container we do not own."""
        with self._ps(self.DOCKER), patch.object(m, "log"):
            assert m.adopt_live_ml({"ml_port": 3003}) is None

    def test_nothing_listening_is_not_an_adoption(self, tmp_data_dir):
        with patch.object(
            m.subprocess, "run", return_value=MagicMock(stdout="")
        ), patch.object(m, "log"):
            assert m.adopt_live_ml({"ml_port": 3003}) is None

    def test_reconcile_adopts_instead_of_calling_it_foreign(self, tmp_data_dir):
        with patch.object(m, "_component_enabled", return_value=True), patch.object(
            m, "read_pid", return_value=None
        ), patch.object(m, "_ml_ping", return_value=True), patch.object(
            m, "adopt_live_ml", return_value=64933
        ) as adopt, patch.object(
            m, "_start_ml_service"
        ) as start, patch.object(m, "log") as log:
            m.reconcile_ml({"ml": True, "ml_port": 3003})
        adopt.assert_called_once()
        start.assert_not_called()
        said = " ".join(str(c) for c in log.warning.call_args_list)
        assert "already served by something" not in said


class TestPauseNeedsSustainedFailure:
    """A slow NAS and a missing one look identical to one probe, which gets 10
    seconds. Pausing on the first failure stops the worker mid-job and starts
    it again 30 seconds later: the exact thrash this mechanism exists to stop.
    """

    CFG = {
        "worker": True,
        "ml": False,
        "upload_mount": "/nas/photos",
        "media_id": "abc123",
        "mount_recipe": {"fstype": "nfs", "spec": "n:/v", "mountpoint": "/nas"},
    }

    def _drive(self, ready, pids=None):
        return drive_watch(self.CFG, ready, pids=pids)

    def test_one_slow_probe_does_not_stop_the_worker(self, tmp_data_dir):
        """The case that matters: a Synology mid-backup, not a dead mount."""
        mocks = self._drive(ready=[False, True], pids={"worker": 4242})
        assert "worker" not in [c.args[0] for c in mocks["kill_pid"].call_args_list]

    def test_a_remount_is_still_tried_immediately(self, tmp_data_dir):
        """Waiting to act on the worker is not the same as waiting to fix the
        mount. A remount that works during the grace means no pause at all."""
        mocks = self._drive(ready=[False, True])
        mocks["_attempt_remount"].assert_called()

    def test_a_mount_that_stays_gone_still_pauses(self, tmp_data_dir):
        """Hysteresis must not become "never acts"."""
        mocks = self._drive(ready=[False, False, False], pids={"worker": 4242})
        assert "worker" in [c.args[0] for c in mocks["kill_pid"].call_args_list]


class TestNoMountStacking:
    """macOS stacks a second mount on an occupied point without complaint."""

    RECIPE = {"fstype": "nfs", "spec": "n:/v", "mountpoint": "/nas"}

    def test_a_still_mounted_path_is_not_mounted_over(self):
        with patch.object(m, "is_mounted", return_value=True), patch.object(
            m, "remount"
        ) as r, patch.object(m, "log"):
            m._attempt_remount({"mount_recipe": self.RECIPE}, {})
        r.assert_not_called()

    def test_a_genuinely_missing_mount_is_remounted(self):
        with patch.object(m, "is_mounted", return_value=False), patch.object(
            m, "remount", return_value=(True, "")
        ) as r, patch.object(m, "log"):
            m._attempt_remount({"mount_recipe": self.RECIPE}, {})
        r.assert_called_once()

    def test_is_mounted_matches_the_exact_path_only(self):
        out = "n:/v on /nas (nfs)\n/dev/d1 on /nastier (hfs, local)\n"
        with patch.object(
            m.subprocess, "run", return_value=MagicMock(stdout=out, returncode=0)
        ):
            assert m.is_mounted("/nas") is True
            assert m.is_mounted("/nastier") is True
            assert m.is_mounted("/na") is False, "must not match a path prefix"


class TestAReadFailureNeverStopsTheWorker:
    """The regression that shipped in 1.11.0, as a test.

    On the release Mac the marker probe failed for ten minutes inside the
    running service while the identical probe succeeded from a shell against
    the same healthy, mounted library. 1.11.0 treated that as "the library is
    gone" and stopped the worker. The mount table said the mount was there the
    whole time.
    """

    CFG = {
        "worker": True,
        "ml": False,
        "upload_mount": "/nas/immich",
        "media_id": "abc",
        "mount_recipe": {"fstype": "nfs", "spec": "n:/v", "mountpoint": "/nas"},
    }

    def _drive(self, io_result, cycles=4):
        mocks = {
            "load_config": MagicMock(
                side_effect=[dict(self.CFG)] * (cycles + 1) + [KeyboardInterrupt()]
            ),
            "is_mounted": MagicMock(return_value=True),
            "media_io_healthy": MagicMock(return_value=io_result),
            "read_pid": MagicMock(return_value=4242),
            "kill_pid": MagicMock(),
            "cmd_start": MagicMock(),
            "cmd_stop": MagicMock(),
            "reconcile_components": MagicMock(),
            "cap_service_logs": MagicMock(),
            "_upgraded_on_disk": MagicMock(return_value=False),
            "_worker_fd_total": MagicMock(return_value=None),
            "mount_recipe_for": MagicMock(return_value=None),
            "save_config": MagicMock(),
            "_attempt_remount": MagicMock(),
            "diagnose_worker_log": MagicMock(return_value=None),
            "log": MagicMock(),
        }
        with patch.multiple(m, **mocks):
            m._watch_worker(dict(self.CFG))
        return mocks

    def test_a_mounted_library_that_will_not_read_keeps_the_worker_running(
        self, tmp_data_dir
    ):
        mocks = self._drive((False, "probe exited 3"))
        assert "worker" not in [c.args[0] for c in mocks["kill_pid"].call_args_list]
        assert not m.read_paused(), "a read failure is not a pause"

    def test_the_reason_is_logged_so_it_can_be_diagnosed(self, tmp_data_dir):
        """1.11.0 discarded it, which is why the cause took a machine outage to
        even start investigating."""
        mocks = self._drive((False, "probe exited 3"))
        said = " ".join(str(c) for c in mocks["log"].warning.call_args_list)
        assert "probe exited 3" in said

    def test_it_is_said_once_not_every_thirty_seconds(self, tmp_data_dir):
        mocks = self._drive((False, "probe exited 3"), cycles=5)
        hits = [
            c
            for c in mocks["log"].warning.call_args_list
            if "did not read cleanly" in str(c)
        ]
        assert len(hits) == 1, f"logged {len(hits)} times"

    def test_a_healthy_library_says_nothing(self, tmp_data_dir):
        mocks = self._drive((True, ""))
        said = " ".join(str(c) for c in mocks["log"].warning.call_args_list)
        assert "did not read cleanly" not in said


class TestOnlyTheLibrarysOwnMountMaySpeakForIt:
    """Three ways a mount that is not the library's own was allowed to vouch
    for it, all found in review of the 1.11.1 fix.

    The rule they share: the mount recorded while the library was last healthy
    is the only one that may answer, and only while it still covers the
    configured path.
    """

    def test_a_surviving_parent_does_not_vouch_for_a_dropped_nested_mount(self):
        """/nas and /nas/inner are separate mounts and the inner one drops.
        Asking which mount covers the path today answers with the parent, and
        the library path is now a bare directory on it: exactly the placeholder
        the startup gate exists to refuse."""
        cfg = {
            "upload_mount": "/nas/inner/photos",
            "media_id": "x",
            "mount_recipe": {"fstype": "nfs", "spec": "n:/i", "mountpoint": "/nas/inner"},
        }
        # the parent is up, the library's own mount is not
        with patch.object(m, "is_mounted", side_effect=lambda p: p == "/nas"):
            gone, point = m.library_mount_gone(cfg)
        assert gone is True and point == "/nas/inner"

    def test_a_recipe_for_another_path_never_vouches(self):
        """cmd_update rewrites upload_mount from Docker detection and leaves
        mount_recipe untouched, so a recipe can outlive the library it
        described. An unrelated share being mounted says nothing."""
        cfg = {
            "upload_mount": "/srv/photos",
            "media_id": "x",
            "mount_recipe": {"fstype": "smbfs", "spec": "//h/old", "mountpoint": "/Volumes/old"},
        }
        assert m.library_mount(cfg) == ""
        with patch.object(m, "is_mounted", return_value=True) as mounted:
            assert m.library_mount_gone(cfg) == (False, "")
        mounted.assert_not_called(), "a stale recipe must not even be asked about"

    def test_a_library_moved_to_a_local_disk_is_not_paused_forever(self):
        """mount_recipe_for returns None for a local disk, so the refresh guard
        can never overwrite the old recipe. Judging it would pause the worker
        for a mount the library no longer uses, with no way back."""
        cfg = {
            "upload_mount": "/Users/you/Pictures/immich",
            "media_id": "x",
            "mount_recipe": {"fstype": "nfs", "spec": "n:/v", "mountpoint": "/nas"},
        }
        with patch.object(m, "is_mounted", return_value=False):
            assert m.library_mount_gone(cfg) == (False, "")

    def test_an_autofs_entry_counts_as_mounted(self):
        """#213: after an /etc/fstab NFS share idles out, only autofs's own
        entry is left, and the next read mounts it again. Calling that gone
        would pause the worker every idle hour."""
        table = (
            "/dev/disk3s1s1 on / (apfs, sealed, local, read-only)\n"
            "map -static on /System/Volumes/Data/immich (autofs, automounted, nobrowse)\n"
        )
        with patch.object(
            m.subprocess, "run", return_value=MagicMock(stdout=table, returncode=0)
        ):
            assert m.is_mounted("/System/Volumes/Data/immich")
            assert not m.is_mounted("/System/Volumes/Data/other")

    def test_the_libraries_own_mount_still_answers_normally(self):
        cfg = {
            "upload_mount": "/nas/immich",
            "media_id": "x",
            "mount_recipe": {"fstype": "nfs", "spec": "n:/v", "mountpoint": "/nas"},
        }
        with patch.object(m, "is_mounted", return_value=True):
            assert m.library_mount_gone(cfg) == (False, "/nas")
        with patch.object(m, "is_mounted", return_value=False):
            assert m.library_mount_gone(cfg) == (True, "/nas")

    # --- a library path that goes through a symlink (README Option B) ---

    OPTION_B = {
        "upload_mount": "/data",
        "media_id": "x",
        "mount_recipe": {
            "fstype": "smbfs",
            "spec": "//user@nas/photos",
            "mountpoint": "/Volumes/photos",
        },
    }
    # The share has dropped: the table no longer lists it.
    TABLE_WITHOUT_SHARE = "/dev/disk2s4s1 on / (apfs, sealed, local, read-only)\n"

    def _gone_via(self, resolver, mounted=False, cycles=1, returncode=0):
        m._RESOLVED_FOR_TABLE = None
        with patch.object(
            m.subprocess,
            "run",
            return_value=MagicMock(
                stdout=self.TABLE_WITHOUT_SHARE, returncode=returncode
            ),
        ), patch.object(m, "_resolve_offthread", side_effect=resolver), patch.object(
            m, "is_mounted", return_value=mounted
        ):
            return [m.library_mount_gone(dict(self.OPTION_B)) for _ in range(cycles)]

    def test_a_symlinked_library_path_is_judged_by_its_recorded_mount(self):
        """mount_recipe_for resolves /data before matching, so the recipe names
        /Volumes/photos. Comparing that with the unresolved /data matched
        nothing, and a dropped share was never noticed or remounted."""
        def resolver(path, timeout=5):
            return "/Volumes/photos/immich"
        assert self._gone_via(resolver) == [(True, "/Volumes/photos")]
        assert self._gone_via(resolver, mounted=True) == [(False, "/Volumes/photos")]

    def test_the_symlink_is_resolved_once_per_mount_table(self):
        """This runs every 30s cycle; #176 is what a resolver per cycle costs."""
        calls = []
        def resolver(path, timeout=5):
            calls.append(path)
            return "/Volumes/photos/immich"
        assert self._gone_via(resolver, cycles=10) == [(True, "/Volumes/photos")] * 10
        assert calls == ["/data"]

    def test_a_repointed_symlink_is_noticed_once_the_cache_expires(self):
        """The share dropped and the worker paused; then /data was pointed at
        a local disk. The mount table did not change, so only the cache's
        expiry lets the watcher see it and start the worker again."""
        targets = ["/Volumes/photos/immich"]
        def resolver(path, timeout=5):
            return targets[0]
        clock = [1000.0]
        with patch.object(m.time, "monotonic", side_effect=lambda: clock[0]):
            assert self._gone_via(resolver) == [(True, "/Volumes/photos")]
            targets[0] = "/Users/you/Pictures/immich"
            with patch.object(
                m.subprocess, "run",
                return_value=MagicMock(stdout=self.TABLE_WITHOUT_SHARE, returncode=0),
            ), patch.object(m, "_resolve_offthread", side_effect=resolver), \
                    patch.object(m, "is_mounted", return_value=False):
                assert m.library_mount_gone(dict(self.OPTION_B)) == (True, "/Volumes/photos")
                clock[0] += m._RESOLVED_TTL
                assert m.library_mount_gone(dict(self.OPTION_B)) == (False, "")

    def test_a_symlink_now_pointing_at_a_local_disk_is_not_judged(self):
        """The stale-recipe rule still holds through a symlink."""
        def resolver(path, timeout=5):
            return "/Users/you/Pictures/immich"
        assert self._gone_via(resolver) == [(False, "")]

    def test_a_resolver_that_times_out_leaves_the_library_unjudged(self):
        """Never pause the worker on a path that could not be resolved."""
        def resolver(path, timeout=5):
            return None
        assert self._gone_via(resolver) == [(False, "")]

    def test_a_failed_mount_table_read_leaves_the_library_unjudged(self):
        """A failed /sbin/mount gives no table to key the cache on."""
        calls = []
        def resolver(path, timeout=5):
            calls.append(path)
            return "/Volumes/photos/immich"
        assert self._gone_via(resolver, returncode=1) == [(False, "")]
        assert calls == []

    def test_a_plain_path_still_needs_no_mount_table_read(self):
        """The fallback is only for a direct miss; the common case stays free."""
        cfg = {
            "upload_mount": "/nas/immich",
            "media_id": "x",
            "mount_recipe": {"fstype": "nfs", "spec": "n:/v", "mountpoint": "/nas"},
        }
        with patch.object(
            m.subprocess, "run", side_effect=AssertionError("must not fork")
        ):
            assert m.library_mount(cfg) == "/nas"

    def test_the_startup_gate_refuses_when_the_recorded_mount_is_gone(self, tmp_data_dir):
        """The gate may only wave a timed-out probe through on evidence that
        the library's own mount is present."""
        cfg = {
            "upload_mount": "/nas/immich",
            "media_id": "x",
            "mount_recipe": {"fstype": "nfs", "spec": "n:/v", "mountpoint": "/nas"},
        }
        with patch.object(
            m, "_media_probe", return_value=(False, [], "probe timed out after 15s")
        ), patch.object(m, "is_mounted", return_value=False), patch.object(m, "log"):
            assert m.ensure_media_ready(cfg) is False

    def test_the_startup_gate_proceeds_when_the_recorded_mount_is_present(
        self, tmp_data_dir
    ):
        """The 1.11.1 fix itself: a probe that could not answer is not a probe
        that said no, when the library's mount is demonstrably there."""
        cfg = {
            "upload_mount": "/nas/immich",
            "media_id": "x",
            "mount_recipe": {"fstype": "nfs", "spec": "n:/v", "mountpoint": "/nas"},
        }
        with patch.object(
            m, "_media_probe", return_value=(False, [], "probe timed out after 15s")
        ), patch.object(m, "is_mounted", return_value=True), patch.object(m, "log") as log:
            assert m.ensure_media_ready(cfg) is True
        said = " ".join(str(c) for c in log.warning.call_args_list)
        assert "probe timed out after 15s" in said


class TestNothingTouchesAHungMountInProcess:
    """A hung NFS mount blocks access(2) in the calling thread, uninterruptibly
    and forever. Anything that touches the library path from the watcher's own
    process can therefore wedge the whole service.

    On the release Mac it did exactly that, while holding the start lock, so
    every later start blocked behind it too and the machine could not be
    recovered without killing the process.
    """

    def test_the_writability_check_runs_in_a_child_with_a_timeout(self):
        """The stat above it is already a subprocess for this reason, and the
        next line used to undo that with a bare os.access()."""
        import inspect

        import immich_accelerator.__main__ as mod

        src = inspect.getsource(mod)
        block = src[src.index("# NFS mount reachable") : src.index("# DB connectivity")]
        # Code only: the comment above the fix names the call it replaced.
        code = "\n".join(
            ln for ln in block.splitlines() if not ln.strip().startswith("#")
        )
        assert "os.access(" not in code, (
            "os.access on the library path blocks forever on a hung mount; "
            "use a child process with a timeout"
        )
        assert "timeout=" in code

    def test_no_bare_filesystem_call_on_the_library_path_in_the_watch_loop(self):
        """The loop's own liveness check must stay off the mounted filesystem:
        the mount table answers the question without touching it."""
        import inspect

        import immich_accelerator.__main__ as mod

        raw = inspect.getsource(mod.library_mount_gone) + inspect.getsource(
            mod.library_mount
        )
        src = "\n".join(
            ln for ln in raw.splitlines() if not ln.strip().startswith("#")
        )
        for banned in ("os.access", "os.stat", "os.listdir", ".exists()", ".is_dir()"):
            assert banned not in src, f"{banned} can hang forever on a stale mount"


class TestPortIsAskedBeforeStarting:
    """A start must not race a process that already holds the port.

    The state to keep out of: a pidfile goes missing while the engine it named
    is still serving, the supervisor reads that as ML being absent, and starts a
    replacement that cannot bind. The native engine then exits, and the venv
    fallback goes into the same port.
    """

    CFG = {"ml_port": 3003, "ml_dir": "/tmp", "ml_engine": "native"}

    def _specs(self, mod):
        """Both engines available, so `attempts` is never empty and the port is
        the only thing that can stop a start."""
        return patch.object(
            mod, "_native_ml_spec", lambda cfg, env: (["/usr/bin/true"], "/tmp", env)
        ), patch.object(
            mod, "_venv_ml_spec", lambda cfg, env: (["/usr/bin/true"], "/tmp", env)
        )

    def test_an_occupied_port_stops_the_start(self, tmp_data_dir):
        native, venv = self._specs(m)
        with native, venv, patch.object(
            m, "ml_port_state", return_value=m.PORT_OCCUPIED
        ), patch.object(m, "start_service") as start, patch.object(m, "log"):
            pid, engine, _ = m._start_ml_preferred(dict(self.CFG))
        start.assert_not_called()
        assert pid is None and engine is None

    def test_a_port_we_cannot_inspect_stops_it_too(self, tmp_data_dir):
        """Not knowing is not the same as knowing it is free."""
        native, venv = self._specs(m)
        with native, venv, patch.object(
            m, "ml_port_state", return_value=m.PORT_UNKNOWN
        ), patch.object(m, "start_service") as start, patch.object(m, "log"):
            pid, _, _ = m._start_ml_preferred(dict(self.CFG))
        start.assert_not_called()
        assert pid is None

    def test_a_free_port_still_starts(self, tmp_data_dir):
        """The gate must not swallow the ordinary case."""
        native, venv = self._specs(m)
        with native, venv, patch.object(
            m, "ml_port_state", return_value=m.PORT_FREE
        ), patch.object(m, "start_service", return_value=4321), patch.object(m, "log"):
            pid, engine, is_native = m._start_ml_preferred(dict(self.CFG))
        assert pid == 4321 and is_native

    def test_the_port_is_asked_again_before_the_fallback(self, tmp_data_dir):
        """Asked once for the batch, the venv was started immediately after the
        native engine had just failed to bind the very same port."""
        seen = []

        def state(port):
            seen.append(port)
            return m.PORT_FREE if len(seen) == 1 else m.PORT_OCCUPIED

        native, venv = self._specs(m)
        with native, venv, patch.object(
            m, "ml_port_state", side_effect=state
        ), patch.object(
            m, "start_service", side_effect=RuntimeError
        ) as start, patch.object(m, "log"):
            pid, _, _ = m._start_ml_preferred(dict(self.CFG))
        assert len(seen) == 2, "the port must be re-checked before the second engine"
        # Only the native attempt. Counting the state calls alone would pass even
        # if the second answer were read and ignored.
        assert start.call_count == 1
        assert pid is None



class TestMlPortState:
    """The classifier itself, against real lsof rather than a stub. lsof exits 1
    both when nothing matched and when lsof itself failed, so an empty stdout is
    not on its own an answer."""

    def test_a_real_listener_reads_as_occupied(self):
        """End to end against a socket this test binds itself, rather than
        against whatever the host happens to be running.

        conftest stubs port_in_use for every test, so that a machine serving a
        library does not answer these questions, and this is one of the tests
        its docstring means when it says to patch the behaviour back. Without
        that, the real classifier never runs: it falls through to lsof, which
        finds the listener on a Mac and is absent on the Linux runner, so the
        test passed here and failed there.
        """
        import socket as _s

        with patch.object(m, "port_in_use", REAL_PORT_IN_USE):
            with _s.socket(_s.AF_INET, _s.SOCK_STREAM) as srv:
                srv.bind(("127.0.0.1", 0))
                srv.listen()
                port = srv.getsockname()[1]
                assert REAL_ML_PORT_STATE(port) == m.PORT_OCCUPIED
            assert REAL_ML_PORT_STATE(port) == m.PORT_FREE

    def test_a_listening_port_is_occupied_without_consulting_lsof(self):
        """The network stack answers this in microseconds and cannot be stalled
        by anything on disk. lsof can: it walks every descriptor on the machine,
        so one unresponsive network mount hangs it. On the release Mac, connect
        answers in 0.000s where lsof times out after 10."""
        with patch.object(m, "port_in_use", return_value=True), patch.object(
            m.subprocess, "run", side_effect=AssertionError("must not run lsof")
        ):
            assert REAL_ML_PORT_STATE(3003) == m.PORT_OCCUPIED

    def test_lsof_that_cannot_run_is_free_when_nothing_is_listening(self):
        """A refused connect is evidence, not absence of evidence. Reporting
        unknown here meant an engine could never start on a Mac where lsof
        stalls, and a service that never starts is worse than the double start
        this guard prevents."""
        with patch.object(m, "port_in_use", return_value=False), patch.object(
            m.subprocess, "run", side_effect=OSError
        ):
            assert REAL_ML_PORT_STATE(3003) == m.PORT_FREE

    def test_lsof_reporting_its_own_error_is_not_free(self):
        """Exit 1 with nothing on stdout, which is also how "no match" looks."""
        failed = MagicMock(returncode=1, stdout="", stderr="lsof: no pwd entry\n")
        with patch.object(m.subprocess, "run", return_value=failed):
            assert REAL_ML_PORT_STATE(3003) == m.PORT_UNKNOWN


class TestFallbackHonoursTheWait:
    def test_a_port_still_held_cancels_the_fallback(self, tmp_data_dir):
        """wait_for_port_free's answer used to be discarded, and the venv was
        started into a port the engine just killed had not let go of."""
        with patch.object(m, "_ml_healthy", return_value=False), patch.object(
            m, "kill_pid"
        ), patch.object(m, "wait_for_port_free", return_value=False), patch.object(
            m, "_venv_ml_spec"
        ) as venv, patch.object(m, "log"):
            pid, engine = m._ml_verify_or_fallback(
                {"ml_port": 3003}, 111, "native Swift"
            )
        venv.assert_not_called()
        assert pid is None and engine is None

    def test_a_released_port_still_falls_back(self, tmp_data_dir):
        with patch.object(m, "_ml_healthy", return_value=False), patch.object(
            m, "kill_pid"
        ), patch.object(m, "wait_for_port_free", return_value=True), patch.object(
            m, "_venv_ml_spec", return_value=(["/usr/bin/true"], "/tmp", {})
        ), patch.object(m, "start_service", return_value=222), patch.object(m, "log"):
            pid, engine = m._ml_verify_or_fallback(
                {"ml_port": 3003}, 111, "native Swift"
            )
        assert pid == 222 and engine == "Python venv"


class TestAdoptionRunsBeforeStarting:
    """Both watcher entry points concluded ML was absent from the pidfile alone,
    so a launch while the pidfile was missing started a second engine into the
    port the first one was still serving."""

    def test_watch_worker_adopts_instead_of_starting(self, tmp_data_dir):
        """The worker loop too: a live worker plus a missing ml.pid used to run
        a full cmd_start, which restarted the worker as well."""
        with patch.object(m, "adopt_live_ml", return_value=64933):
            mocks = drive_watch(
                {"worker": True, "ml": True}, ready=[True], pids={"worker": 111}
            )
        mocks["cmd_start"].assert_not_called()

    def test_watch_without_worker_adopts_instead_of_starting(self, tmp_data_dir):
        with patch.object(m, "read_pid", return_value=None), patch.object(
            m, "adopt_live_ml", return_value=64933
        ), patch.object(m, "reconcile_dashboard"), patch.object(
            m, "_start_without_worker"
        ) as start, patch("signal.signal"), patch(
            "time.sleep", side_effect=KeyboardInterrupt
        ):
            m._watch_without_worker({"ml_port": 3003, "ml": True})
        start.assert_not_called()

    def test_ml_switched_off_is_not_adopted(self, tmp_data_dir):
        """With ML off, _start_without_worker is what stops a leftover engine.
        Adopting one instead would leave it running until the next cycle, and
        report it as ours in the meantime."""
        with patch.object(m, "read_pid", return_value=None), patch.object(
            m, "adopt_live_ml", return_value=64933
        ) as adopt, patch.object(m, "reconcile_dashboard"), patch.object(
            m, "_start_without_worker"
        ) as start, patch("signal.signal"), patch(
            "time.sleep", side_effect=KeyboardInterrupt
        ):
            m._watch_without_worker({"ml_port": 3003, "ml": False})
        adopt.assert_not_called()
        start.assert_called_once()


class TestSpawnedServicesLeadTheirOwnSession:
    """_signal_service decides by session leadership, so a service that owns its
    session has to actually lead one or its children stop going with it. Checked
    on a live install for worker, ml and dashboard; this keeps start_new_session
    from being dropped from start_service without anything noticing.

    A supervised ML service is the deliberate exception, covered below."""

    def test_start_service_leaves_a_session_leader(self, tmp_data_dir):
        with patch.object(m.time, "sleep"):  # skip the liveness pause
            pid = m.start_service("ml", ["/bin/sleep", "30"], dict(os.environ), "/tmp")
        try:
            assert os.getsid(pid) == pid
        finally:
            os.kill(pid, 9)

    def test_a_supervised_service_stays_in_our_group(self, tmp_data_dir):
        """own_session=False is the whole mechanism: the service has to end up in
        the caller's process group, because that is the group launchd sweeps when
        the job it manages dies."""
        with patch.object(m.time, "sleep"):
            pid = m.start_service(
                "ml", ["/bin/sleep", "30"], dict(os.environ), "/tmp",
                own_session=False,
            )
        try:
            assert os.getpgid(pid) == os.getpgrp()
            assert os.getsid(pid) != pid
        finally:
            os.kill(pid, 9)


class TestTheWatcherKeepsMlInItsOwnProcessGroup:
    """An ML service started with its own session survives the watcher dying,
    keeps port 3003, and blocks the replacement — measured on macOS 26.3, where
    the replacement logs EADDRINUSE and the old engine is never signalled at
    all. Left in the watcher's group it is swept with the job. Every other
    entry point still detaches, because a service started by `start` from a
    terminal must survive that terminal closing.
    """

    CFG = {"ml_dir": "/ml", "ml_port": 3003}
    NATIVE = (["nbin", "serve", "3003"], "/bundle", {})
    VENV = (["py", "-m", "src.main"], "/ml", {})

    def _spawn(self, supervising, healthy=True):
        calls = []

        def fake_start(name, cmd, env, cwd, *, own_session=True):
            calls.append((cmd[0], own_session))
            return 111

        with patch.object(m, "_SUPERVISING_ML", supervising), patch.object(
            m, "_native_ml_spec", return_value=self.NATIVE
        ), patch.object(m, "_venv_ml_spec", return_value=self.VENV), patch.object(
            m, "start_service", side_effect=fake_start
        ), patch.object(m, "_ml_healthy", return_value=healthy), patch.object(
            m, "kill_pid", return_value=True
        ), patch.object(m, "wait_for_port_free", return_value=True), patch.object(
            m, "ml_port_state", return_value=m.PORT_FREE
        ):
            m._start_ml_service(dict(self.CFG))
        return calls

    def test_the_watcher_supervises_the_engine_it_starts(self):
        assert self._spawn(supervising=True) == [("nbin", False)]

    def test_every_other_caller_leaves_the_engine_detached(self):
        assert self._spawn(supervising=False) == [("nbin", True)]

    def test_the_fallback_engine_follows_the_same_rule(self):
        """_ml_verify_or_fallback starts the venv after native fails its health
        check. Missing it would leave the bug on the fallback path only."""
        assert self._spawn(supervising=True, healthy=False) == [
            ("nbin", False),
            ("py", False),
        ]

    def test_watch_is_what_claims_the_role(self):
        """Nothing else may set the flag, so the claim has to come from entering
        the watch command, and it has to be set before the loop starts anything."""
        assert m._SUPERVISING_ML is False, "must default to detached"
        seen = []

        def loop(_config):
            seen.append(m._SUPERVISING_ML)
            return None  # not _SWITCH, so cmd_watch returns

        with patch.object(m, "_SUPERVISING_ML", False), patch.object(
            m, "load_config", return_value={}
        ), patch.object(m, "_component_enabled", return_value=False), patch.object(
            m, "_watch_without_worker", side_effect=loop
        ):
            m.cmd_watch(None)
        assert seen == [True]
        assert m._SUPERVISING_ML is False, "patch.object must have restored it"


class TestTheGroupIsSignalledOnlyWhenWeLeadTheSession:
    """start_service and start_dashboard pass start_new_session, so a group we
    created has its leader as the session leader, and only our descendants can
    join it. A process started from a shell leads its job's group but not the
    session, so an adopted one is signalled alone.

    The test is on the group, not on the pid. Asking whether this pid is itself
    the session leader is false for the pid the worker adoption path returns:
    _find_live_worker_pid hands back a child, not the leader. The group then
    went unsignalled and ffmpeg and exiftool survived a stop, because
    _kill_all_worker_processes matches only immich and node.
    """

    def test_a_session_leader_takes_the_group(self, tmp_data_dir):
        (tmp_data_dir["pid_dir"] / "ml.pid").write_text("4242\n")
        with patch.object(m.os, "getsid", return_value=4242), patch.object(
            m.os, "getpgid", return_value=4242
        ), patch.object(
            m, "_group_leader_is_ours", return_value=True
        ), patch.object(m.os, "killpg") as killpg, patch.object(
            m.os, "kill", side_effect=OSError()
        ), patch.object(m, "read_pid", return_value=4242):
            m.kill_pid("ml")
        assert killpg.call_args_list[0][0][0] == 4242

    def test_an_adopted_child_of_ours_still_takes_the_group(self, tmp_data_dir):
        """The regression this class exists for. The pid is not the leader, but
        its group was made by setsid, so the group is ours and the worker's
        ffmpeg and exiftool children have to go with it."""
        (tmp_data_dir["pid_dir"] / "worker.pid").write_text("4242\n")
        with patch.object(m.os, "getsid", return_value=900), patch.object(
            m.os, "getpgid", return_value=900
        ), patch.object(
            m, "_group_leader_is_ours", return_value=True
        ), patch.object(m.os, "killpg") as killpg, patch.object(
            m.os, "kill", side_effect=OSError()
        ), patch.object(m, "read_pid", return_value=4242), patch.object(
            m, "_kill_all_worker_processes"
        ):
            m.kill_pid("worker")
        assert killpg.call_args_list[0][0][0] == 900

    def test_a_group_led_by_a_stranger_is_never_group_killed(self, tmp_data_dir):
        """The predicate is satisfied by plenty of processes nobody here
        started: on one Mac, fifteen more than satisfy "is itself the leader",
        including another supervisor and its children. Worker adoption matches
        a worker-shaped process anywhere with no ownership check, so without
        this an adopted stranger took its whole group with it."""
        (tmp_data_dir["pid_dir"] / "worker.pid").write_text("4242\n")
        with patch.object(m.os, "getsid", return_value=900), patch.object(
            m.os, "getpgid", return_value=900
        ), patch.object(
            m, "_group_leader_is_ours", return_value=False
        ), patch.object(m.os, "killpg") as killpg, patch.object(
            m.os, "kill", side_effect=[None, OSError()]
        ) as kill, patch.object(m, "read_pid", return_value=4242), patch.object(
            m, "_kill_all_worker_processes"
        ):
            m.kill_pid("worker")
        killpg.assert_not_called()
        assert kill.call_args_list[0][0][0] == 4242

    def test_a_pid_inside_somebody_elses_session_is_signalled_alone(self, tmp_data_dir):
        """A shell job: its group leader is not the session leader."""
        (tmp_data_dir["pid_dir"] / "ml.pid").write_text("4242\n")
        with patch.object(m.os, "getsid", return_value=900), patch.object(
            m.os, "getpgid", return_value=4242
        ), patch.object(m.os, "killpg") as killpg, patch.object(
            m.os, "kill", side_effect=[None, OSError()]
        ) as kill, patch.object(m, "read_pid", return_value=4242):
            m.kill_pid("ml")
        killpg.assert_not_called()
        assert kill.call_args_list[0][0][0] == 4242

    def test_the_worker_sweep_still_runs(self, tmp_data_dir):
        """The worker keeps its own sweep either way: it is the one service with
        descendants that outlive their parent."""
        (tmp_data_dir["pid_dir"] / "worker.pid").write_text("4242\n")
        with patch.object(m.os, "getsid", return_value=900), patch.object(
            m.os, "getpgid", return_value=4242
        ), patch.object(m.os, "killpg"), patch.object(
            m.os, "kill", side_effect=OSError()
        ), patch.object(m, "read_pid", return_value=4242), patch.object(
            m, "_kill_all_worker_processes"
        ) as sweep:
            m.kill_pid("worker")
        sweep.assert_called_once()


class TestOneVenvWorker:
    def test_web_concurrency_is_pinned(self, tmp_path):
        """Uvicorn reads WEB_CONCURRENCY and the supervisor passes its own
        environment through, so an inherited value would fork a second copy of
        the service, each loading its own multi-gigabyte model."""
        venv = tmp_path / "venv" / "bin"
        venv.mkdir(parents=True)
        (venv / "python3").write_text("")
        spec = m._venv_ml_spec({"ml_dir": str(tmp_path)}, {"WEB_CONCURRENCY": "4"})
        assert spec is not None
        assert spec[2]["WEB_CONCURRENCY"] == "1"


class TestPortChecksSurviveAnUnusableLsof:
    """lsof walks every open descriptor on the machine, so a single
    unresponsive network mount stalls it past any timeout. The release Mac is
    that machine: a TCP connect answers there in 0.000s while lsof times out
    after 10.

    Both of these were decided with lsof, and on that Mac the result was an
    engine that could never start and a running engine that could never be
    adopted, which is worse than either problem they were added to solve.
    """

    NATIVE = "/opt/homebrew/opt/immich-accelerator/libexec/native-ml/immich-ml-native serve 3003"

    def test_a_held_port_reads_as_occupied_when_lsof_cannot_answer(self):
        with patch.object(m, "port_in_use", return_value=True), patch.object(
            m.subprocess, "run", side_effect=subprocess.TimeoutExpired("lsof", 10)
        ):
            assert REAL_ML_PORT_STATE(3003) == m.PORT_OCCUPIED

    def test_our_engine_is_still_adopted_when_lsof_cannot_answer(self, tmp_data_dir):
        def run(argv, **kw):
            if argv[0].endswith("lsof"):
                raise subprocess.TimeoutExpired("lsof", 10)
            if "-axo" in argv:
                return MagicMock(stdout=f"64933 {self.NATIVE}\n1 /sbin/launchd\n")
            return MagicMock(stdout=self.NATIVE)

        with patch.object(m, "port_in_use", return_value=True), patch.object(
            m.subprocess, "run", side_effect=run
        ), patch.object(m, "log"):
            assert m.adopt_live_ml({"ml_port": 3003}) == 64933

    def test_nothing_is_adopted_when_the_port_is_not_even_held(self, tmp_data_dir):
        """The process scan says an engine of ours is running, not that it owns
        the port, so the port has to be established first. The subprocess
        side_effect is what makes this non-vacuous: reaching it at all is the
        failure."""
        with patch.object(m, "port_in_use", return_value=False), patch.object(
            m.subprocess, "run", side_effect=AssertionError("must not be reached")
        ), patch.object(m, "log"):
            assert m.adopt_live_ml({"ml_port": 3003}) is None

    def test_the_common_case_never_waits_on_lsof(self):
        """Ours-first, from the process table. Asking lsof first cost ten
        seconds per call on the release Mac before falling back to exactly this
        answer, and the watcher makes this call on a timer."""
        native = TestPortChecksSurviveAnUnusableLsof.NATIVE

        def run(argv, **kw):
            if argv[0].endswith("lsof"):
                raise AssertionError("lsof must not be consulted for our own engine")
            if "-axo" in argv:
                return MagicMock(stdout=f"64933 {native}\n")
            return MagicMock(stdout=native)

        with patch.object(m, "port_in_use", return_value=True), patch.object(
            m.subprocess, "run", side_effect=run
        ), patch.object(m, "log"):
            assert m.adopt_live_ml({"ml_port": 3003}) == 64933


class TestADeadMountCannotWedgeTheWatcher:
    """Every path check the watch loop makes has to survive a mount whose
    server has gone away. Those calls do not fail, and they do not time out;
    they never return.

    This has now happened twice on the release Mac, in two different calls.
    os.access in the start path took the watcher down while it held the start
    lock. Path.resolve() in mount_recipe_for took it down when the NAS went off
    for the night, at the moment its whole job was to notice that.
    """

    def test_the_recipe_lookup_does_not_resolve_in_this_process(self):
        """resolve() lstats every component of the path."""
        import inspect

        src = "\n".join(
            ln
            for ln in inspect.getsource(m.mount_recipe_for).splitlines()
            if not ln.strip().startswith("#")
        )
        assert ".resolve()" not in src, (
            "resolve() on the library path never returns on a dead mount; "
            "use _resolve_offthread"
        )

    def test_a_plain_match_needs_no_resolving_at_all(self):
        """The common case, and the one that matters when the mount is dead:
        /nas/immich under a mount at /nas matches without touching the disk."""
        out = "192.0.2.10:/volume1/Photo Library on /nas (nfs)\n"
        with patch.object(m.subprocess, "run") as run:
            run.side_effect = lambda argv, **kw: (
                MagicMock(stdout=out, returncode=0)
                if str(argv[0]).endswith("mount")
                else (_ for _ in ()).throw(AssertionError("must not resolve"))
            )
            r = m.mount_recipe_for("/nas/immich")
        assert r and r["mountpoint"] == "/nas"

    def test_a_resolver_that_hangs_is_bounded(self):
        with patch.object(
            m.subprocess, "run", side_effect=subprocess.TimeoutExpired("py", 5)
        ):
            assert m._resolve_offthread("/nas/immich") is None

    # --- #176: one unrelated network mount made this fork every cycle ---

    @staticmethod
    def _mounts(*lines):
        return "".join(l + "\n" for l in lines)

    def _recipe_counting_forks(self, root, table, calls):
        """mount_recipe_for(root) against `table`, counting resolver forks."""
        def fake_resolve(path, timeout=5):
            calls.append(path)
            return path  # resolves to itself: matches no mount, as in #176
        with patch.object(
            m.subprocess, "run", return_value=MagicMock(stdout=table, returncode=0)
        ), patch.object(m, "_resolve_offthread", side_effect=fake_resolve):
            return m.mount_recipe_for(root)

    ORBSTACK = "OrbStack:/OrbStack on /Users/x/OrbStack (nfs, nodev)"
    LOCAL_LIB = "/Volumes/MacMini2TB/immich-data"

    def test_an_unrelated_nfs_mount_does_not_fork_a_resolver_every_cycle(self):
        """The reported bug. OrbStack's NFS mount satisfies the guard forever,
        while nothing in the table ever covers a library on a local disk."""
        m._RESOLVED_FOR_TABLE = None
        table = self._mounts(self.ORBSTACK, "/dev/disk7s1 on /Volumes/MacMini2TB (apfs, local)")
        calls = []
        for _cycle in range(10):
            assert self._recipe_counting_forks(self.LOCAL_LIB, table, calls) is None
        assert len(calls) == 1, (
            f"forked {len(calls)} resolvers across 10 cycles; the whole point "
            f"is that the answer cannot change while the mount table has not"
        )

    def test_a_new_mount_is_noticed_immediately(self):
        """The cache must not outlive the thing it is keyed on: plugging in the
        NAS is exactly when the answer changes."""
        m._RESOLVED_FOR_TABLE = None
        calls = []
        before = self._mounts(self.ORBSTACK)
        self._recipe_counting_forks(self.LOCAL_LIB, before, calls)
        after = self._mounts(self.ORBSTACK, "nas:/vol on /nas (nfs)")
        self._recipe_counting_forks(self.LOCAL_LIB, after, calls)
        assert len(calls) == 2, "a changed mount table must re-resolve"

    def test_a_different_library_is_not_served_the_cached_answer(self):
        m._RESOLVED_FOR_TABLE = None
        calls = []
        table = self._mounts(self.ORBSTACK)
        self._recipe_counting_forks("/Volumes/A/lib", table, calls)
        self._recipe_counting_forks("/Volumes/B/lib", table, calls)
        assert calls == ["/Volumes/A/lib", "/Volumes/B/lib"]

    def test_the_guard_still_skips_the_fork_with_no_network_mount_at_all(self):
        """Most installs. They should not fork even once."""
        m._RESOLVED_FOR_TABLE = None
        calls = []
        table = self._mounts("/dev/disk1s1 on / (apfs, local)")
        assert self._recipe_counting_forks(self.LOCAL_LIB, table, calls) is None
        assert calls == []

    def test_a_dead_mount_is_retried_rather_than_remembered_as_hopeless(self):
        """The regression the cache could have introduced, and the one that
        matters most here.

        A mount whose server has gone away hangs the resolver, which times out
        and returns None. That mount is still listed in the table the whole
        time, so the table never changes. Caching the failure would answer
        "cannot resolve" for the rest of the process: the watcher would stop
        looking, and would never remount the share when the server came back,
        at exactly the moment noticing is its entire job.
        """
        m._RESOLVED_FOR_TABLE = None
        table = self._mounts("nas:/vol on /nas (nfs)")
        attempts = []

        def resolver(path, timeout=5):
            attempts.append(path)
            # Dead for the first two cycles, then the server comes back.
            return None if len(attempts) <= 2 else "/nas/immich"

        with patch.object(
            m.subprocess, "run", return_value=MagicMock(stdout=table, returncode=0)
        ), patch.object(m, "_resolve_offthread", side_effect=resolver):
            assert m.mount_recipe_for("/link/to/immich") is None
            assert m.mount_recipe_for("/link/to/immich") is None
            r = m.mount_recipe_for("/link/to/immich")

        assert len(attempts) == 3, "a failed resolve must be retried, not cached"
        assert r and r["mountpoint"] == "/nas", "recovery must be noticed"

    def test_caching_did_not_break_finding_a_real_mount(self):
        """A path that does resolve onto a network mount still matches, and the
        cached answer keeps matching on later cycles."""
        m._RESOLVED_FOR_TABLE = None
        table = self._mounts("nas:/vol on /nas (nfs)")
        def fake_resolve(path, timeout=5):
            return "/nas/immich"
        with patch.object(
            m.subprocess, "run", return_value=MagicMock(stdout=table, returncode=0)
        ), patch.object(m, "_resolve_offthread", side_effect=fake_resolve):
            for _ in range(3):
                r = m.mount_recipe_for("/link/to/immich")
                assert r and r["mountpoint"] == "/nas"


class TestTheWorkerWaitsWhenItsDatabaseIsGone:
    """On a split install Postgres and Redis live on the same box as the
    library, so when that box goes away the worker can do nothing at all. It
    used to sit reconnecting all night, filling its log with one error, while
    status reported it running.

    A TCP connect decides this. That is the distinction 1.11.1 was about: a
    connect answers in milliseconds and cannot hang, unlike the file read that
    stopped a healthy machine.
    """

    CFG = {
        "worker": True,
        "ml": False,
        "db_hostname": "192.0.2.10", "db_port": 15432,
        "redis_hostname": "192.0.2.10", "redis_port": 16379,
    }

    def _drive(self, down_seq, pids=None, cycles=None):
        pids = dict(pids or {})
        clock = {"t": 1000.0}
        seq = list(down_seq)

        def backends(_cfg):
            clock["t"] += 60
            return seq.pop(0) if seq else []

        n = cycles or len(down_seq)
        mocks = {
            "load_config": MagicMock(
                side_effect=[dict(self.CFG)] * (n + 1) + [KeyboardInterrupt()]
            ),
            "backends_down": MagicMock(side_effect=backends),
            "library_mount_gone": MagicMock(return_value=(False, "")),
            "media_io_healthy": MagicMock(return_value=(True, "")),
            "is_mounted": MagicMock(return_value=True),
            "read_pid": MagicMock(side_effect=lambda x: pids.get(x)),
            "kill_pid": MagicMock(side_effect=lambda x, **k: pids.pop(x, None)),
            "cmd_start": MagicMock(),
            "cmd_stop": MagicMock(),
            "reconcile_components": MagicMock(),
            "cap_service_logs": MagicMock(),
            "_upgraded_on_disk": MagicMock(return_value=False),
            "_worker_fd_total": MagicMock(return_value=None),
            "mount_recipe_for": MagicMock(return_value=None),
            "save_config": MagicMock(),
            "_attempt_remount": MagicMock(),
            "diagnose_worker_log": MagicMock(return_value=None),
            "log": MagicMock(),
        }
        with patch.multiple(m, **mocks), patch.object(
            m.time, "monotonic", side_effect=lambda: clock["t"]
        ):
            m._watch_worker(dict(self.CFG))
        return mocks

    def test_a_brief_blip_does_not_stop_the_worker(self, tmp_data_dir):
        """One missed connect is a network hiccup, not an outage."""
        mocks = self._drive([["Postgres"], []], pids={"worker": 4242})
        assert "worker" not in [c.args[0] for c in mocks["kill_pid"].call_args_list]
        assert not m.read_paused()

    def test_a_real_outage_pauses_the_worker(self, tmp_data_dir):
        mocks = self._drive([["Postgres", "Redis"]] * 4, pids={"worker": 4242})
        assert "worker" in [c.args[0] for c in mocks["kill_pid"].call_args_list]
        marker = m.read_paused()
        assert marker and marker["reason"] == "backend-unreachable"
        assert "Postgres" in marker["detail"]

    def test_it_starts_again_when_they_come_back(self, tmp_data_dir):
        mocks = self._drive([["Postgres", "Redis"]] * 3 + [[], []], pids={"worker": 4242})
        assert mocks["cmd_start"].called, "must come back without anyone helping"
        assert not m.read_paused(), "and the marker must be cleared"

    def test_the_watcher_names_a_macos_refusal(self, tmp_data_dir):
        """The helper being right proves nothing if the loop never asks it."""
        with patch.object(m, "local_network_refused", return_value=True):
            mocks = self._drive([["Postgres", "Redis"]] * 2, pids={"worker": 4242})
        said = " ".join(str(c) for c in mocks["log"].warning.call_args_list)
        assert "Local Network" in said

    def test_the_watcher_does_not_blame_macos_for_a_real_outage(self, tmp_data_dir):
        with patch.object(m, "local_network_refused", return_value=False):
            mocks = self._drive([["Postgres", "Redis"]] * 2, pids={"worker": 4242})
        said = " ".join(str(c) for c in mocks["log"].warning.call_args_list)
        assert "Local Network" not in said

    def test_an_ml_only_node_is_never_judged(self, tmp_data_dir):
        """It has no database configured and does not want one."""
        assert m.backends_down({"ml_only": True}) == []

    def test_status_says_which_service_is_missing(self, tmp_data_dir):
        m.set_paused("backend-unreachable", "Postgres, Redis")
        with patch.object(m, "read_pid", return_value=None), patch.object(m, "log") as log:
            m.cmd_status(None)
        said = " ".join(str(c) for c in log.warning.call_args_list)
        assert "Postgres, Redis" in said and "not answering" in said


class TestWeOnlyAdoptTheEngineHoldingOurPort:
    """"Something holds ml_port" and "an engine of ours is running somewhere"
    are not the same fact. Treating them as one adopts the wrong process.

    Both halves happen on the release Mac at once: Docker's own ML container is
    a real holder of 3003, and the preflight gate, which policy says to run on
    that same Mac, starts an engine of ours on a different port.
    """

    NATIVE_3003 = "/opt/homebrew/.../native-ml/immich-ml-native serve 3003"
    NATIVE_3998 = "/opt/homebrew/.../native-ml/immich-ml-native serve 3998"

    def _ps(self, cmd):
        def run(argv, **kw):
            if argv[0].endswith("lsof"):
                raise subprocess.TimeoutExpired("lsof", 10)
            if "-axo" in argv:
                return MagicMock(stdout=f"64933 {cmd}\n1 /sbin/launchd\n")
            return MagicMock(stdout=cmd)

        return patch.object(m.subprocess, "run", side_effect=run)

    def test_an_engine_on_another_port_is_not_adopted(self, tmp_data_dir):
        """The preflight gate's own server, while Docker holds 3003. Adopting it
        meant the watcher could later signal a process it never started, and
        fail the one gate that protects releases."""
        with self._ps(self.NATIVE_3998), patch.object(
            m, "port_in_use", return_value=True
        ), patch.object(m, "log"):
            assert m.adopt_live_ml({"ml_port": 3003}) is None

    def test_the_engine_on_our_port_is_adopted(self, tmp_data_dir):
        with self._ps(self.NATIVE_3003), patch.object(
            m, "port_in_use", return_value=True
        ), patch.object(m, "log"):
            assert m.adopt_live_ml({"ml_port": 3003}) == 64933


class TestTwoPauseReasonsShareOneMarker:
    """The library pause and the database pause stop the same worker and write
    the same marker file, and a NAS going away triggers both: the mount drops
    and the Postgres and Redis on that box stop answering.

    Postgres answers again the moment the box is back. The mount often does not,
    which is why the remount exists. So the database resume routinely arrives
    while the library pause is still in force.
    """

    CFG = {
        "worker": True,
        "ml": False,
        "upload_mount": "/nas/immich",
        "media_id": "abc",
        "mount_recipe": {"fstype": "nfs", "spec": "n:/v", "mountpoint": "/nas"},
        "db_hostname": "192.0.2.10", "db_port": 15432,
        "redis_hostname": "192.0.2.10", "redis_port": 16379,
    }

    def _drive(self, gone_seq, down_seq, pids=None):
        """A worker is running to begin with, so the only cmd_start that can
        appear is a resume: the pre-loop start fires when no pid is found."""
        pids = dict(pids if pids is not None else {"worker": 4242})
        clock = {"t": 1000.0}
        gone, down = list(gone_seq), list(down_seq)
        n = max(len(gone_seq), len(down_seq))

        def mount_gone(_cfg):
            clock["t"] += 60
            return (gone.pop(0), "/nas") if gone else (False, "/nas")

        mocks = {
            "load_config": MagicMock(
                side_effect=[dict(self.CFG)] * (n + 1) + [KeyboardInterrupt()]
            ),
            "library_mount_gone": MagicMock(side_effect=mount_gone),
            "backends_down": MagicMock(
                side_effect=lambda _c: down.pop(0) if down else []
            ),
            "media_io_healthy": MagicMock(return_value=(True, "")),
            "is_mounted": MagicMock(return_value=True),
            "read_pid": MagicMock(side_effect=lambda n: pids.get(n)),
            "kill_pid": MagicMock(side_effect=lambda n, **k: pids.pop(n, None)),
            "cmd_start": MagicMock(),
            "cmd_stop": MagicMock(),
            "reconcile_components": MagicMock(),
            "cap_service_logs": MagicMock(),
            "_upgraded_on_disk": MagicMock(return_value=False),
            "_worker_fd_total": MagicMock(return_value=None),
            "mount_recipe_for": MagicMock(return_value=None),
            "save_config": MagicMock(),
            "_attempt_remount": MagicMock(),
            "diagnose_worker_log": MagicMock(return_value=None),
            "log": MagicMock(),
        }
        with patch.multiple(m, **mocks), patch.object(
            m.time, "monotonic", side_effect=lambda: clock["t"]
        ):
            m._watch_worker(dict(self.CFG))
        return mocks

    def test_the_database_coming_back_does_not_erase_a_library_pause(
        self, tmp_data_dir
    ):
        """The whole box goes, then returns, but the share is not remounted yet.
        Clearing the marker here left status saying "stopped" with no reason for
        the rest of the outage, which is the failure the marker prevents."""
        mocks = self._drive(
            gone_seq=[True] * 8,                       # mount gone throughout
            down_seq=[[], [], ["Postgres"], ["Postgres"], ["Postgres"], [], [], []],
        )
        marker = m.read_paused()
        assert marker, "a worker held down must say why"
        assert marker["reason"] == "library-unreachable"
        mocks["cmd_start"].assert_not_called()

    def test_both_clearing_starts_the_worker_once(self, tmp_data_dir):
        mocks = self._drive(
            gone_seq=[True, True, True, False, False],
            down_seq=[["Postgres"]] * 3 + [[], []],
        )
        assert not m.read_paused(), "marker cleared once both are back"

    def test_a_local_disk_library_never_forks_a_resolver(self):
        """Most installs keep the library on the internal disk, where no
        remountable mount can ever match. Falling through to the child resolver
        anyway spawned an interpreter every cycle, thousands a day, for a result
        that is discarded."""
        local_only = "/dev/disk2s4s1 on / (apfs, sealed, local)\n"

        def run(argv, **kw):
            if str(argv[0]).endswith("mount"):
                return MagicMock(stdout=local_only, returncode=0)
            raise AssertionError("must not spawn a resolver for a local library")

        with patch.object(m.subprocess, "run", side_effect=run):
            assert m.mount_recipe_for("/Users/you/Pictures/immich") is None


class TestASplitInstallDoesNotReadAStrangersContainer:
    """immich_url marks a split install, and the Immich it names is the one this
    install answers to.

    A Mac can also be running an unrelated Immich in Docker. detect_immich
    returns the first container whose name or image looks like Immich, so
    reading configuration out of one compared this install against a stranger:
    it refused to start over a mismatch that did not exist, and copied that
    stranger's database credentials and version into this config and saved them.
    """

    SPLIT = {"immich_url": "http://192.0.2.10:2283", "upload_mount": "/nas/immich"}
    LOCAL = {"upload_mount": "/data/immich"}
    STRANGER = {
        "workers_include": "microservices",   # would fail the local check
        "media_location": "/somewhere/else",  # and so would this
        "version": "9.9.9",
        "container": "someone-elses-immich",
        "db_password": "THEIR-SECRET", "db_username": "them", "db_name": "theirs",
        "db_port": 1111, "redis_port": 2222,
    }

    def test_a_split_install_never_touches_the_local_container(self, tmp_data_dir):
        with patch.object(m, "_find_running_docker") as docker, patch.object(
            m, "detect_immich", return_value=dict(self.STRANGER)
        ) as detect, patch.object(
            m, "_warn_on_path_mismatch", return_value=False
        ), patch.object(m, "log"):
            assert m._preflight_split(dict(self.SPLIT)) is True
        docker.assert_not_called()
        detect.assert_not_called()

    def test_a_strangers_credentials_are_never_saved(self, tmp_data_dir):
        """The part that made the first attempt at this worse than the bug."""
        cfg = dict(self.SPLIT)
        with patch.object(m, "_warn_on_path_mismatch", return_value=False), patch.object(
            m, "save_config"
        ) as save, patch.object(m, "log"):
            m._preflight_split(cfg)
        save.assert_not_called()
        assert "db_password" not in cfg

    def test_a_correctly_configured_split_install_starts(self, tmp_data_dir):
        """The case every real split install is in, and the one my own tests
        missed: api_key and upload_mount both set, and the probe finds nothing
        wrong. A misplaced return here refused every one of them."""
        with patch.object(
            m, "_warn_on_path_mismatch", return_value=False
        ), patch.object(m, "log"):
            assert m._preflight_split(dict(self.SPLIT, api_key="k")) is True

    def test_a_split_install_still_checks_its_path_mapping(self, tmp_data_dir):
        """Skipping the container checks must not mean checking nothing: a
        broken upload path 404s every thumbnail."""
        with patch.object(
            m, "_warn_on_path_mismatch", return_value=True
        ) as probe, patch.object(m, "log"):
            assert m._preflight_split(dict(self.SPLIT, api_key="k")) is False
        probe.assert_called_once()

    def test_a_local_install_still_gets_the_container_checks(self, tmp_data_dir):
        """Where the container really is the server, both guards still apply."""
        with patch.object(m, "_find_running_docker", return_value="/usr/bin/docker"), \
             patch.object(m, "detect_immich", return_value=dict(self.STRANGER)), \
             patch.object(m, "log") as log:
            assert m._preflight_local(dict(self.LOCAL)) is False
        said = " ".join(str(c) for c in log.error.call_args_list)
        assert "still running microservices" in said


class TestTheKillEscalationKnowsWhichServiceItIsKilling:
    """stop_all_fast signals everything, waits, then SIGKILLs whatever is left.

    The escalation loop iterated values() and passed a `name` left bound by the
    loop above it, so every service was escalated as "dashboard". The ownership
    check then compared the worker's command line against the dashboard's,
    concluded the group was not ours, and killed the worker by pid alone,
    leaving its ffmpeg running after the stop reported success.
    """

    def test_a_worker_that_survives_sigterm_is_escalated_as_the_worker(self):
        seen = []
        alive_pids = {111}

        with patch.object(
            m, "read_pid", side_effect=lambda n: {"worker": 111, "ml": 222}.get(n)
        ), patch.object(
            m, "_signal_service", side_effect=lambda p, s, n="": seen.append((n, s))
        ), patch.object(
            m.os, "kill", side_effect=lambda p, s: None if p in alive_pids else (_ for _ in ()).throw(OSError())
        ), patch.object(m, "_kill_all_worker_processes"), patch.object(
            m.time, "sleep"
        ), patch.object(m, "log"):
            m.stop_all_fast()

        escalated = [n for n, sig in seen if sig == signal.SIGKILL]
        assert "worker" in escalated, f"escalated as {escalated}"
        assert "dashboard" not in escalated
class TestSettingsReachableOnAHomebrewInstall:
    """The IMMICH_ACCEL* variables are documented, and on the standard install
    there was no supported way to set any of them: brew services generates the
    plist, it carries no EnvironmentVariables, launchctl setenv does not reach
    the agent, and a hand edit is undone by the next restart. The only way
    through was wrapping the binary in a script. Reported by RxChi1d on #137.
    """

    def test_a_setting_in_config_reaches_a_spawned_service(self, tmp_data_dir):
        cfg = {"env": {"IMMICH_ACCELERATOR_HEIC_DECODE_CONCURRENCY": "3"}}
        with patch.object(m, "load_config", return_value=cfg), patch.object(
            m.subprocess, "Popen"
        ) as popen, patch.object(m, "write_pid"), patch.object(
            m.time, "sleep"
        ), patch.object(m, "log"):
            popen.return_value = MagicMock(pid=4242, poll=MagicMock(return_value=None))
            m.start_service("worker", ["/bin/true"], {"PATH": "/usr/bin"}, "/tmp")
        passed = popen.call_args.kwargs["env"]
        assert passed["IMMICH_ACCELERATOR_HEIC_DECODE_CONCURRENCY"] == "3"
        assert passed["PATH"] == "/usr/bin", "the rest of the environment survives"

    def test_only_our_own_variables_can_be_set_there(self, tmp_data_dir):
        """Everything else a service needs is worked out here. A config file
        that could override the database or the port would be a way to break an
        install from a place nobody thinks to look."""
        cfg = {"env": {"DB_PASSWORD": "nope", "PATH": "/evil", "IMMICH_ACCEL_X": "1"}}
        with patch.object(m, "log"):
            got = m.config_env(cfg)
        assert got == {"IMMICH_ACCEL_X": "1"}

    def test_no_config_at_all_is_not_an_error(self, tmp_data_dir):
        """start_service runs before setup has written anything."""
        with patch.object(m, "load_config", side_effect=RuntimeError("not set up")):
            assert m.config_env() == {}

    def test_the_watcher_reads_its_own_knobs_from_config(self, tmp_data_dir):
        """These are bound at import, so a value in config could never reach
        them however it was set."""
        cfg = {"env": {"IMMICH_ACCEL_FD_RESTART_THRESHOLD": "500"}}
        assert m.int_setting("IMMICH_ACCEL_FD_RESTART_THRESHOLD", 10000, cfg) == 500

    def test_a_value_that_is_not_a_number_falls_back(self, tmp_data_dir):
        cfg = {"env": {"IMMICH_ACCEL_FD_RESTART_THRESHOLD": "lots"}}
        with patch.object(m, "log"):
            assert m.int_setting("IMMICH_ACCEL_FD_RESTART_THRESHOLD", 10000, cfg) == 10000

    def test_a_real_environment_variable_beats_the_config_file(self, tmp_data_dir):
        """The file exists because the environment cannot be reached on a
        Homebrew install, not to outrank it. Someone exporting one in a shell
        and running this by hand means it."""
        cfg = {"env": {"IMMICH_ACCELERATOR_HEIC_DECODE_CONCURRENCY": "3"}}
        with patch.object(m, "load_config", return_value=cfg), patch.object(
            m.subprocess, "Popen"
        ) as popen, patch.object(m, "write_pid"), patch.object(
            m.time, "sleep"
        ), patch.object(m, "log"):
            popen.return_value = MagicMock(pid=1, poll=MagicMock(return_value=None))
            m.start_service(
                "worker", ["/bin/true"],
                {"IMMICH_ACCELERATOR_HEIC_DECODE_CONCURRENCY": "8"}, "/tmp",
            )
        assert popen.call_args.kwargs["env"][
            "IMMICH_ACCELERATOR_HEIC_DECODE_CONCURRENCY"
        ] == "8"

    def test_the_same_holds_for_the_watcher_s_own_knobs(self, tmp_data_dir):
        cfg = {"env": {"IMMICH_ACCEL_FD_RESTART_THRESHOLD": "500"}}
        with patch.dict(m.os.environ, {"IMMICH_ACCEL_FD_RESTART_THRESHOLD": "900"}):
            assert m.int_setting("IMMICH_ACCEL_FD_RESTART_THRESHOLD", 10000, cfg) == 900
class TestEncodeCompare:
    """Encoding the same input both ways is how the quality question gets
    answered with numbers instead of opinions: what the hardware encoder costs
    in quality, what it saves in time, and which setting makes its output match
    what Immich would have produced on its own.
    """

    def test_ffprobe_is_found_next_to_ffmpeg(self, tmp_path):
        """The shipped path is .../jellyfin-ffmpeg/ffmpeg, so replacing every
        occurrence of the name points at a directory that does not exist."""
        d = tmp_path / "jellyfin-ffmpeg"
        d.mkdir()
        (d / "ffmpeg").write_text("")
        probe = d / "ffprobe"
        probe.write_text("")
        with patch.object(
            m.subprocess, "run", return_value=MagicMock(stdout="12.5\n")
        ) as run:
            assert m._ffprobe_duration(str(d / "ffmpeg"), "/x.mov") == 12.5
        assert run.call_args.args[0][0] == str(probe)

    def test_a_missing_ffprobe_is_not_fatal(self, tmp_path):
        (tmp_path / "ffmpeg").write_text("")
        assert m._ffprobe_duration(str(tmp_path / "ffmpeg"), "/x.mov") == 0.0

    def test_a_failed_encode_reports_no_bytes(self, tmp_path):
        with patch.object(
            m.subprocess, "run", return_value=MagicMock(returncode=1, stderr="boom")
        ), patch.object(m, "log"):
            secs, size, cpu = m._encode_once(
                "/bin/ffmpeg", "/in.mov", str(tmp_path / "o.mp4"), []
            )
        assert size == 0

    def test_the_ssim_command_asks_for_the_summary_and_nothing_else(self):
        """The mean only exists in the filter's summary line, and ssim logs that
        at info. Asking for error would drop it, and a stats file would leave
        the per-frame numbers behind for the parser to mistake for the mean."""
        with patch.object(
            m.subprocess, "run", return_value=MagicMock(stdout="", stderr="")
        ) as run:
            m._ssim_against("/bin/ffmpeg", "/a.mp4", "/b.mp4")
        argv = run.call_args.args[0]
        assert argv[argv.index("-loglevel") + 1] == "info"
        assert "stats_file" not in argv[argv.index("-lavfi") + 1]

    def test_the_mean_ssim_comes_from_the_summary_line(self):
        """Real output at this log level, with the per-frame numbers a stats
        file would have added, to show the parser cannot pick one of them."""
        err = (
            "[Parsed_ssim_0 @ 0x1] SSIM Y:0.871987 (8.927451) U:1.000000 (inf) "
            "V:1.000000 (inf) All:0.914658 (10.688364)\n"
        )
        with patch.object(
            m.subprocess,
            "run",
            return_value=MagicMock(stdout="n:1 All:0.9 \nn:2 All:1.0 \n", stderr=err),
        ):
            assert m._ssim_against("/bin/ffmpeg", "/a.mp4", "/b.mp4") == 0.914658

    def test_per_frame_numbers_alone_are_not_a_mean(self):
        """What the old command actually produced: no summary, only frames. The
        last one is the last frame, and a still or dark final frame reads as
        near-perfect quality, so returning it is worse than returning nothing."""
        with patch.object(
            m.subprocess,
            "run",
            return_value=MagicMock(
                stdout="n:1 All:0.9 \nn:2 All:1.000000 \n", stderr=""
            ),
        ):
            assert m._ssim_against("/bin/ffmpeg", "/a.mp4", "/b.mp4") is None

    def test_the_timings_reported_belong_to_the_recommended_setting(self, tmp_path):
        """The closing lines follow the recommendation, so they read as a
        description of it. They have to come from the q:v that was recommended
        and not from whichever one the sweep happened to try last, which is the
        slowest and largest of them under the default --quality."""
        video = tmp_path / "in.mov"
        video.write_text("")
        ffmpeg = tmp_path / "ffmpeg"
        ffmpeg.write_text("")
        args = argparse.Namespace(video=str(video), crf=23, quality=[59, 65, 75])
        with patch.object(m.shutil, "which", return_value=str(ffmpeg)), patch.object(
            m, "CONFIG_FILE", tmp_path / "absent.json"
        ), patch.object(m, "_ffprobe_duration", return_value=10.0), patch.object(
            m,
            "_encode_once",
            side_effect=[
                (10.0, 1000, 20.0),  # stock
                (1.0, 100, 2.0),  # q:v 59
                (2.0, 200, 4.0),  # q:v 65, the one that will be recommended
                (3.0, 300, 6.0),  # q:v 75, tried last
            ],
        ), patch.object(
            m, "_ssim_against", side_effect=[0.99, 0.90, 0.989, 0.80]
        ), patch.object(
            m, "log"
        ) as log:
            m.cmd_encode_compare(args)
        said = [c.args for c in log.info.call_args_list]
        recommended = next(c for c in said if "Closest to the software" in c[0])
        assert recommended[1] == 65
        wall = next(c for c in said if "finished sooner" in c[0])
        assert sorted(a for a in wall if isinstance(a, float)) == [2.0, 10.0]
        assert 65 in wall, "the line does not say which q:v it describes"
        cpu = next(c for c in said if "of cpu against" in c[0])
        assert sorted(a for a in cpu if isinstance(a, float)) == [4.0, 20.0]

    def test_unreadable_ssim_output_is_not_a_number(self):
        with patch.object(
            m.subprocess, "run", return_value=MagicMock(stdout="", stderr="")
        ):
            assert m._ssim_against("/bin/ffmpeg", "/a.mp4", "/b.mp4") is None


class TestTheMountIsOnlyCheckedWhenItMatters:
    """`media_io_healthy` reads a marker file on the mount, so unlike the
    mount-table check beside it this is real I/O against the server. It is
    advisory and never stops the worker, and it was running on every 30s cycle.

    The worker-disabled case needs no test here: _watch_worker returns _SWITCH
    before any of this when the worker is off, handing over to the worker-free
    loop, so an ML-only Mac never reaches the mount code at all. A test for it
    passed with the check present and absent, which is worth nothing.
    """

    CFG = {
        "worker": True,
        "ml": True,
        "upload_mount": "/nas/photos",
        "media_id": "abc123",
    }

    def test_a_worker_mac_still_watches_its_library(self, tmp_data_dir):
        """The other half: this must not have turned the protection off."""
        mocks = drive_watch(self.CFG, [True, True], pids={"worker": 4242})
        assert mocks["is_mounted"].call_count > 0, (
            "a Mac with a worker must still notice its library going away"
        )

    def test_the_advisory_read_is_not_done_every_cycle(self, tmp_data_dir):
        """It is advisory and never acts, so twice a minute against a NAS is
        cost for nothing. Ten cycles is five minutes."""
        cycles = 6
        mocks = drive_watch(self.CFG, [True] * cycles, pids={"worker": 4242})
        assert mocks["media_io_healthy"].call_count <= 1, (
            f"read the mount {mocks['media_io_healthy'].call_count} times in "
            f"{cycles} cycles; it should be once per {m.MEDIA_IO_EVERY}"
        )


class TestTheWatchLoopAsksTheConfiguredImmich:
    """The routing has to hold in the loop, not only in the helper it calls.

    #139's rule lives in _authoritative_version, but the bug it prevents is in
    _watch_worker: reading a version out of a container on this Mac and
    rewriting the worker to match it. A test that only drives the helper stays
    green while the loop reads Docker again, so these drive the loop and fail if
    it touches Docker at all.
    """

    CFG = {
        "immich_url": "http://immich.example:2283",
        "api_key": "k",
        "version": "3.1.0",
        "worker": True,
    }

    def _no_docker(self):
        return patch.object(
            m, "_find_running_docker", side_effect=AssertionError("read local Docker")
        ), patch.object(
            m, "detect_immich", side_effect=AssertionError("read local Docker")
        )

    def test_the_loop_follows_the_api_and_never_reads_a_container(self, tmp_data_dir):
        import pathlib

        find, detect = self._no_docker()
        with find, detect, patch.object(
            m, "_authoritative_version", return_value="3.2.2"
        ) as asked, patch.object(
            m, "_server_build_for", return_value=pathlib.Path("/srv/3.2.2")
        ) as built:
            mocks = drive_watch(self.CFG, ready=[True] * 10, pids={"worker": 123})

        assert asked.called, "the loop never asked the configured Immich"
        assert built.call_args[0][0] == "3.2.2"
        assert mocks["save_config"].call_args[0][0]["version"] == "3.2.2"

    def test_a_split_install_notices_a_new_server_on_the_very_next_cycle(
        self, tmp_data_dir
    ):
        """With a floating image tag the NAS can upgrade overnight. Waiting the
        old five minutes left the previous worker running against a database
        the new server had just migrated."""
        import pathlib

        find, detect = self._no_docker()
        with find, detect, patch.object(
            m, "_authoritative_version", return_value="3.2.4"
        ), patch.object(
            m, "_server_build_for", return_value=pathlib.Path("/srv/3.2.4")
        ):
            mocks = drive_watch(self.CFG, ready=[True], pids={"worker": 123})

        assert mocks["cmd_stop"].called, "the old worker was not stopped in the first cycle"
        assert mocks["save_config"].call_args[0][0]["version"] == "3.2.4"

    def test_a_failed_switch_backs_off_instead_of_retrying_every_cycle(
        self, tmp_data_dir
    ):
        """A new server version whose build will not download (a registry rate
        limit) used to be retried every five minutes. Checking every cycle must
        not turn that into a 0.5 GB attempt, and a log line, every 30 seconds."""
        with patch.object(m, "_authoritative_version", return_value="3.2.4"), patch.object(
            m, "_server_build_for", side_effect=RuntimeError("ghcr.io 429")
        ) as build:
            mocks = drive_watch(self.CFG, ready=[True] * 5, pids={"worker": 123})
        assert build.call_count == 1, f"retried the download {build.call_count} times in 5 cycles"
        assert mocks["cmd_stop"].called, "the old worker must stay stopped meanwhile"
        assert not mocks["save_config"].called, "a build that never arrived must not be recorded"

    def test_the_every_cycle_check_uses_a_short_timeout(self, tmp_data_dir):
        """The loop sleeps 30s after its work, so a hung server would stretch
        every cycle by the whole request timeout."""
        with patch.object(m, "_query_immich_api", return_value={"version": "3.1.0"}) as q:
            drive_watch(self.CFG, ready=[True] * 2, pids={"worker": 123})
        assert q.called
        assert q.call_args.kwargs.get("timeout", 10) <= 5

    def test_a_split_install_asks_every_cycle(self, tmp_data_dir):
        with patch.object(m, "_authoritative_version", return_value="3.1.0") as asked:
            drive_watch(self.CFG, ready=[True] * 4, pids={"worker": 123})
        assert asked.call_count == 4

    def test_a_local_install_keeps_the_slow_timer(self, tmp_data_dir):
        """Its check shells out to Docker several times; not every 30s."""
        cfg = {"version": "3.1.0", "worker": True}
        with patch.object(m, "_authoritative_version", return_value="3.1.0") as asked:
            drive_watch(cfg, ready=[True] * 6, pids={"worker": 123})
        assert asked.call_count == 0, "a local install asked before its ten cycles"

    def test_the_github_update_check_stays_throttled_on_a_split_install(
        self, tmp_data_dir
    ):
        """GitHub allows 60 unauthenticated requests an hour; every cycle is 120."""
        import urllib.request

        with patch.object(m, "_authoritative_version", return_value="3.1.0"), patch.object(
            urllib.request, "urlopen", side_effect=AssertionError("asked GitHub")
        ) as gh:
            drive_watch(self.CFG, ready=[True] * 6, pids={"worker": 123})
        assert gh.call_count == 0

    def test_a_version_the_loop_cannot_read_leaves_the_worker_alone(
        self, tmp_data_dir
    ):
        # No api_key: _authoritative_version raises, and the cycle must do
        # nothing rather than fall back to whatever Docker says.
        cfg = {k: v for k, v in self.CFG.items() if k != "api_key"}
        find, detect = self._no_docker()
        with find, detect, patch.object(
            m, "_server_build_for", side_effect=AssertionError("re-extracted")
        ):
            mocks = drive_watch(cfg, ready=[True] * 10, pids={"worker": 123})

        assert not mocks["save_config"].called


class TestAServiceRefusedByMacOSIsNamedAsSuch:
    """macOS's Local Network privacy can refuse the accelerator's own processes
    while the NAS is perfectly healthy, most visibly right after an upgrade,
    since the permission follows the path the service runs from. It used to be
    reported only as "Postgres and Redis not answering", which sends you to the
    NAS. The fix is a switch in System Settings, so say that.
    """

    CFG = {"db_hostname": "192.0.2.10", "db_port": 15432,
           "redis_hostname": "192.0.2.10", "redis_port": 16379}

    def _refused(self, exc, elapsed):
        clock = iter([100.0, 100.0 + elapsed])
        with patch.object(m.socket, "create_connection", side_effect=exc), \
                patch.object(m.time, "monotonic", side_effect=lambda: next(clock)):
            return m.local_network_refused(self.CFG)

    def test_an_instant_no_route_to_host_is_macos_refusing(self):
        import errno
        assert self._refused(OSError(errno.EHOSTUNREACH, "No route to host"), 0.0005)

    def test_a_slow_no_route_to_host_is_not_counted(self):
        """A router's unreachable reply can arrive late; only instant counts."""
        import errno
        assert not self._refused(OSError(errno.EHOSTUNREACH, "No route to host"), 3.0)

    def test_a_dead_host_answering_from_the_arp_cache_is_not_mistaken_for_it(self):
        """Measured on the release Mac against an unused LAN address: the first
        connect times out, and every one after that fails in under a
        millisecond from the ARP cache. That is fast enough to pass the timing
        test, so it is the errno that has to tell it apart: EHOSTDOWN there,
        EHOSTUNREACH from a macOS refusal."""
        import errno
        assert not self._refused(OSError(errno.EHOSTDOWN, "Host is down"), 0.0005)

    def test_a_refused_port_is_not_mistaken_for_it(self):
        import errno
        assert not self._refused(OSError(errno.ECONNREFUSED, "refused"), 0.0005)

    def test_a_timeout_is_not_mistaken_for_it(self):
        assert not self._refused(socket.timeout("timed out"), 2.0)

    def test_nothing_to_judge_without_a_database_host(self):
        assert m.local_network_refused({}) is False

    def _status(self, caplog, down_from_here):
        import logging
        with patch.object(m, "read_paused",
                          return_value={"reason": "backend-unreachable", "detail": "Postgres, Redis"}), \
                patch.object(m, "load_config", return_value=dict(self.CFG)), \
                patch.object(m, "CONFIG_FILE"), \
                patch.object(m, "backends_down", return_value=down_from_here), \
                patch.object(m, "read_pid", return_value=None), \
                patch.object(m, "brew_refuses_our_tap", return_value=False), \
                caplog.at_level(logging.INFO, logger="accelerator"):
            m.cmd_status(None)
        return "\n".join(r.getMessage() for r in caplog.records)

    def test_status_names_macos_when_the_database_answers_from_the_terminal(self, caplog):
        """A terminal is exempt and the service is not, so this proves it."""
        text = self._status(caplog, down_from_here=[])
        assert "Local Network" in text
        assert "starts again on its own when they are back" not in text

    def test_status_blames_the_database_when_it_is_really_down(self, caplog):
        text = self._status(caplog, down_from_here=["Postgres", "Redis"])
        assert "Local Network" not in text
        assert "starts again on its own when they are back" in text


class TestAPendingPermissionIsNamed:
    """2026-10-26: brew upgraded Python, macOS put a network-volume prompt on a
    screen nobody was watching, and every read of the NAS in the service blocked
    on it. The watcher saw the read time out and said so only in a log file.
    Now it tells that apart from a stuck NAS and leaves a notice that status,
    the menu bar and the dashboard show."""

    CFG = {
        "worker": True,
        "ml": False,
        "upload_mount": "/nas/immich",
        "media_id": "abc123",
        "mount_recipe": {"fstype": "nfs", "spec": "nas:/x", "mountpoint": "/nas"},
    }

    def _drive(self, reads, answers=True):
        """Run the watch loop with the worker up and the mount present, the
        marker read giving `reads` in turn, statfs answering or not."""
        cycles = len(reads)
        mocks = {
            "load_config": MagicMock(
                side_effect=[dict(self.CFG)] * (cycles + 1) + [KeyboardInterrupt()]
            ),
            "is_mounted": MagicMock(return_value=True),
            "media_io_healthy": MagicMock(side_effect=reads),
            # True/False for every call, or a list answered in turn.
            "mount_answers": MagicMock(
                **(
                    {"side_effect": answers}
                    if isinstance(answers, list)
                    else {"return_value": answers}
                )
            ),
            "read_pid": MagicMock(return_value=4242),
            "kill_pid": MagicMock(),
            "cmd_start": MagicMock(),
            "cmd_stop": MagicMock(),
            "reconcile_components": MagicMock(),
            "cap_service_logs": MagicMock(),
            "backends_down": MagicMock(return_value=[]),
            "_upgraded_on_disk": MagicMock(return_value=False),
            "_worker_fd_total": MagicMock(return_value=None),
            "_worker_version_stale": MagicMock(return_value=False),
            "mount_recipe_for": MagicMock(return_value=self.CFG["mount_recipe"]),
            "save_config": MagicMock(),
            "_attempt_remount": MagicMock(),
            "diagnose_worker_log": MagicMock(return_value=None),
            "time": MagicMock(sleep=MagicMock(), monotonic=MagicMock(return_value=0.0), time=MagicMock(return_value=0.0)),
            "MEDIA_IO_EVERY": 1,
            "log": MagicMock(),
        }
        mocks = {k: v for k, v in mocks.items() if hasattr(m, k)}
        with patch.multiple(m, **mocks):
            try:
                m._watch_worker(dict(self.CFG))
            except KeyboardInterrupt:
                pass
        return mocks

    def test_a_read_held_by_macos_leaves_a_notice_naming_who_to_allow(self, tmp_data_dir):
        self._drive([(False, "probe timed out after 10s")])
        notice = m.read_notice()
        assert notice["reason"] == "media-permission"
        assert notice["detail"] == "/nas/immich"
        assert notice["who"] == "Python"

    def test_under_the_launcher_the_notice_names_the_launcher(self, tmp_data_dir, monkeypatch):
        monkeypatch.setenv("IMMICH_ACCELERATOR_LAUNCHER", "/x/Immich Accelerator Service.app")
        self._drive([(False, "probe timed out after 10s")])
        assert m.read_notice()["who"] == "Immich Accelerator Service"

    def test_a_stuck_nas_is_not_blamed_on_macos(self, tmp_data_dir):
        """A server that stopped answering blocks statfs too. Telling that user
        to go click Allow would send them to the wrong machine."""
        self._drive([(False, "probe timed out after 10s")], answers=False)
        assert m.read_notice() is None

    def test_a_refused_read_is_not_a_pending_prompt(self, tmp_data_dir):
        self._drive([(False, "PermissionError: [Errno 13]")])
        assert m.read_notice() is None

    def test_the_notice_clears_on_the_first_clean_read(self, tmp_data_dir):
        mocks = self._drive([(False, "probe timed out after 10s"), (True, "")])
        assert m.read_notice() is None
        assert mocks["media_io_healthy"].call_count == 2

    def test_a_clean_read_does_not_clear_someone_elses_notice(self, tmp_data_dir):
        m.set_notice("local-network", "nas")
        m.clear_notice("media-permission")
        assert m.read_notice()["reason"] == "local-network"

    def test_a_prompt_that_turns_into_a_stuck_nas_drops_the_advice(self, tmp_data_dir):
        """statfs answered, then stopped answering: the NAS is now the problem,
        and "click Allow" is the wrong thing to tell anyone."""
        mocks = self._drive([(False, "probe timed out after 10s")] * 2, answers=[True, False])
        assert mocks["mount_answers"].call_count == 2
        assert m.read_notice() is None

    def test_stopping_clears_it(self, tmp_data_dir):
        m.set_notice("media-permission", "/nas/immich")
        with patch.object(m, "read_pid", return_value=None), patch.object(m, "log"):
            m.cmd_stop(argparse.Namespace())
        assert m.read_notice() is None

    def test_a_watcher_with_no_worker_clears_it(self, tmp_data_dir):
        m.set_notice("media-permission", "/nas/immich")
        m.set_paused("library-unreachable", "/nas/immich")
        # Stop at the first thing it does after starting up.
        with patch.object(m, "_start_without_worker", side_effect=KeyboardInterrupt()), \
             patch.object(m, "load_config", side_effect=KeyboardInterrupt()), \
             patch.object(m, "log"), patch.object(m.signal, "signal"):
            try:
                m._watch_without_worker({"worker": False})
            except KeyboardInterrupt:
                pass
        assert m.read_notice() is None
        assert m.read_paused() is None

    def test_since_is_when_it_started_not_the_last_cycle(self, tmp_data_dir):
        with patch.object(m.time, "time", return_value=100.0):
            m.set_notice("media-permission", "/nas/immich")
        with patch.object(m.time, "time", return_value=500.0):
            m.set_notice("media-permission", "/nas/immich")
        assert m.read_notice()["since"] == 100.0

    def test_start_names_a_pending_permission_instead_of_full_disk_access(self, tmp_data_dir):
        cfg = dict(self.CFG)
        with patch.object(m, "_media_probe", return_value=(False, [], "probe timed out after 15s")), \
             patch.object(m, "mount_recipe_for", return_value=cfg["mount_recipe"]), \
             patch.object(m, "is_mounted", return_value=True), \
             patch.object(m, "mount_answers", return_value=True), \
             patch.object(m, "log") as log:
            assert m.ensure_media_ready(cfg) is True
        said = " ".join(str(c.args[0]) for c in log.warning.call_args_list)
        assert "Files & Folders" in said
        assert "Full Disk Access" not in said
        assert m.read_notice()["reason"] == "media-permission"

    def test_statfs_is_the_only_thing_the_tell_does_to_the_mount(self, tmp_data_dir):
        """It runs while reads are blocked; anything that opens a file would
        block with them."""
        with patch.object(m.subprocess, "run", return_value=MagicMock(returncode=0)) as run:
            assert m.mount_answers("/nas/immich") is True
        argv = run.call_args.args[0]
        assert argv[-1] == "/nas/immich"
        assert argv[2] == "import os,sys; os.statvfs(sys.argv[1])"
        assert run.call_args.kwargs["timeout"] == 3

    def test_status_says_what_to_click(self, tmp_data_dir, monkeypatch):
        monkeypatch.setenv("IMMICH_ACCELERATOR_LAUNCHER", "/x")
        m.set_notice("media-permission", "/nas/immich")
        with patch.object(m, "read_pid", return_value=None), \
             patch.object(m, "log") as log:
            m.cmd_status(argparse.Namespace())
        said = " ".join(str(c.args) for c in log.warning.call_args_list)
        assert "waiting for permission to read the library" in said
        assert "Immich Accelerator Service" in said


class TestTheServiceMovesOntoTheLauncher:
    """brew upgrade installs the launcher but leaves launchd's plist starting
    the CLI directly; only `brew services restart` rewrites it."""

    def _run(self, tmp_path, monkeypatch, *, label="sh.brew.immich-accelerator",
             launcher=True, under=False, tried=None, brew_rc=0):
        proc = MagicMock()
        proc.wait.return_value = brew_rc
        popen_kw = {"return_value": proc}
        opt = tmp_path / "opt"
        (opt / "libexec").mkdir(parents=True)
        if launcher:
            (opt / "libexec" / m.LAUNCHER_APP).mkdir()
        if label:
            monkeypatch.setenv("XPC_SERVICE_NAME", label)
        else:
            monkeypatch.delenv("XPC_SERVICE_NAME", raising=False)
        if under:
            monkeypatch.setenv("IMMICH_ACCELERATOR_LAUNCHER", "/x")
        else:
            monkeypatch.delenv("IMMICH_ACCELERATOR_LAUNCHER", raising=False)
        if tried:
            m.LAUNCHER_MOVE_FILE.write_text(tried)
        with patch.object(m, "_opt_dir", return_value=opt), \
             patch.object(m, "_installed_version", return_value="1.18.0"), \
             patch.object(m, "_brew_prefix", return_value="/opt/homebrew"), \
             patch.object(m.subprocess, "Popen", **popen_kw) as popen, \
             patch.object(m.time, "sleep") as sleep, \
             patch.object(m, "stop_all_fast") as self.stop, \
             patch.object(m, "log"):
            m._move_onto_launcher()
        return popen, sleep

    def test_restarts_the_brew_service_once_in_its_own_session(self, tmp_path, monkeypatch, tmp_data_dir):
        popen, sleep = self._run(tmp_path, monkeypatch)
        # Whatever was left running comes back under the launcher too.
        self.stop.assert_called_once()
        argv = popen.call_args.args[0]
        assert argv == ["/opt/homebrew/bin/brew", "services", "restart", "immich-accelerator"]
        assert popen.call_args.kwargs["start_new_session"] is True
        # Waits to be stopped rather than starting a worker brew is about to kill.
        sleep.assert_called_once()
        assert m.LAUNCHER_MOVE_FILE.read_text() == "1.18.0"

    def test_a_failed_restart_does_not_wait_out_the_minute(self, tmp_path, monkeypatch, tmp_data_dir):
        popen, sleep = self._run(tmp_path, monkeypatch, brew_rc=1)
        popen.assert_called_once()
        sleep.assert_not_called()

    def test_not_tried_twice_for_the_same_version(self, tmp_path, monkeypatch, tmp_data_dir):
        popen, _ = self._run(tmp_path, monkeypatch, tried="1.18.0")
        popen.assert_not_called()

    def test_tried_again_after_the_next_upgrade(self, tmp_path, monkeypatch, tmp_data_dir):
        popen, _ = self._run(tmp_path, monkeypatch, tried="1.17.14")
        popen.assert_called_once()

    @pytest.mark.parametrize(
        "kw",
        [
            {"under": True},  # already there
            {"label": None},  # run from a shell, not the service
            {"label": "com.immich.accelerator"},  # the source-install plist
            {"launcher": False},  # a release without it
        ],
    )
    def test_left_alone(self, tmp_path, monkeypatch, tmp_data_dir, kw):
        popen, sleep = self._run(tmp_path, monkeypatch, **kw)
        popen.assert_not_called()
        sleep.assert_not_called()
class TestTheWatcherQueuesMissingWorkDaily:
    """Nothing in Immich goes back for work that fell out of its queue. On the
    release Mac that left 40,162 photos without search, faces or text for
    months behind queues that all said idle."""

    CFG = {"api_key": "k", "immich_url": "http://immich:2283"}

    def _run(self, cfg=None, busy=False, worker=4242, last=None, now=1_000_000.0):
        if last is not None:
            m.AUTO_REQUEUE_FILE.write_text(json.dumps({"last": last}))
        with patch.object(m, "immich_busy", return_value=busy), patch.object(
            m, "requeue_missing", return_value={"smartSearch": "ok"}
        ) as rq, patch.object(m, "read_pid", return_value=worker), patch.object(m, "log"):
            m._auto_requeue(dict(self.CFG if cfg is None else cfg), now=now)
        return rq

    def test_asks_immich_when_it_is_idle_and_remembers_when(self, tmp_data_dir):
        rq = self._run()
        rq.assert_called_once_with("http://immich:2283", "k")
        assert json.loads(m.AUTO_REQUEUE_FILE.read_text())["last"] == 1_000_000.0

    def test_once_a_day_across_restarts(self, tmp_data_dir):
        assert not self._run(last=1_000_000.0 - 3600).called
        assert self._run(last=1_000_000.0 - m.AUTO_REQUEUE_EVERY).called

    @pytest.mark.parametrize("busy", [True, None])
    def test_never_on_top_of_real_work_or_blind(self, tmp_data_dir, busy):
        rq = self._run(busy=busy)
        rq.assert_not_called()
        assert not m.AUTO_REQUEUE_FILE.exists(), "a skipped day must be retried"

    def test_a_refused_stage_is_asked_again_next_cycle_not_tomorrow(self, tmp_data_dir):
        with patch.object(m, "immich_busy", return_value=False), patch.object(
            m, "requeue_missing", return_value={"smartSearch": "failed", "ocr": "ok"}
        ), patch.object(m, "read_pid", return_value=4242), patch.object(m, "log"):
            m._auto_requeue(dict(self.CFG), now=1_000_000.0)
        assert not m.AUTO_REQUEUE_FILE.exists()

    def test_switched_off_means_off(self, tmp_data_dir):
        (tmp_data_dir["data_dir"] / "auto-requeue.off").touch()
        assert not self._run().called

    def test_a_local_install_asks_the_immich_on_this_mac(self, tmp_data_dir):
        """Local setup records no immich_url. Skipping on that left the switch
        saying On while nothing ever ran."""
        rq = self._run(cfg={"api_key": "k"})
        rq.assert_called_once_with("http://127.0.0.1:2283", "k")

    def test_not_without_a_worker_to_do_it(self, tmp_data_dir):
        assert not self._run(worker=None).called

    def test_metadata_leads_the_stages(self):
        """An asset that never had metadata never gets a thumbnail, and so
        nothing after it. 251 on the release Mac were stuck exactly there."""
        from immich_accelerator.common import MISSING_QUEUES

        assert MISSING_QUEUES[0] == "metadataExtraction"
        assert MISSING_QUEUES.index("thumbnailGeneration") < MISSING_QUEUES.index("smartSearch")


class TestImmichBusy:
    """The daily re-queue only runs when this says False; anything it cannot
    be sure of must come back None."""

    def _busy(self, jobs):
        from immich_accelerator import common

        with patch.object(common, "_immich", return_value=jobs):
            return common.immich_busy("http://immich", "k")

    def test_an_empty_answer_is_not_idle(self):
        assert self._busy({}) is None

    def test_retries_waiting_out_a_backoff_count_as_work(self):
        assert self._busy({"ocr": {"jobCounts": {"active": 0, "waiting": 0, "delayed": 3}}}) is True

    def test_idle_is_idle(self):
        assert self._busy({"ocr": {"jobCounts": {"active": 0, "waiting": 0, "delayed": 0}}}) is False


class TestHousekeepingFailureStillSupervises:
    """A housekeeping step that raises every cycle must not stop the worker
    crash-check behind it. Before, the whole cycle ended at the exception, so
    the watcher stayed alive (launchd saw nothing wrong) while a crashed
    worker was never restarted."""

    def test_crashed_worker_is_restarted_although_reconcile_raises(self):
        with patch.object(m, "time") as fake_time:
            fake_time.sleep = MagicMock()
            fake_time.monotonic = MagicMock(return_value=1000.0)
            mocks = {
                "load_config": MagicMock(
                    side_effect=[{"worker": True}] * 3 + [KeyboardInterrupt()]
                ),
                "reconcile_components": MagicMock(side_effect=ValueError("bad entry")),
                "cap_service_logs": MagicMock(side_effect=OSError("disk")),
                "read_pid": MagicMock(return_value=None),
                "cmd_start": MagicMock(),
                "_upgraded_on_disk": MagicMock(return_value=False),
                "_worker_fd_total": MagicMock(return_value=None),
                "is_mounted": MagicMock(return_value=True),
                "media_io_healthy": MagicMock(return_value=(True, "")),
                "mount_recipe_for": MagicMock(return_value=None),
                "diagnose_worker_log": MagicMock(return_value=None),
                "log": MagicMock(),
            }
            with patch.multiple(m, **mocks):
                m._watch_worker({"worker": True})
        # One start at launch (startup reads one config), then one restart in
        # each of the two cycles that follow.
        assert mocks["cmd_start"].call_count == 3
        assert mocks["log"].exception.called

    def test_ml_is_reconciled_although_the_dashboard_raises(self):
        with patch.object(m, "reconcile_dashboard", side_effect=OSError("port")), \
                patch.object(m, "reconcile_ml") as ml, patch.object(m, "log"):
            m.reconcile_components({"ml": True})
        ml.assert_called_once()
