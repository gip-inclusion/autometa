"""Tests for web/process_tree — arbre de processus d'un agent, sa mémoire et son arrêt."""

import os
import signal
import subprocess
import time
from pathlib import Path

import pytest

from web import process_tree
from web.process_tree import Process

MIB = 1024 * 1024
LINUX = Path("/proc/self/status").exists()


def make_proc(root, pid, ppid, pgid, rss_kb, swap_kb=0):
    folder = root / str(pid)
    folder.mkdir()
    (folder / "status").write_text(
        f"Name:\tproc{pid}\nPPid:\t{ppid}\nNSpgid:\t{pgid}\t{pgid + 1000}\n"
        f"VmRSS:\t {rss_kb} kB\nVmSwap:\t {swap_kb} kB\nThreads:\t1\n"
    )


@pytest.fixture
def fake_proc(mocker, tmp_path):
    mocker.patch.object(process_tree, "PROC", tmp_path)
    (tmp_path / "self").mkdir()
    make_proc(tmp_path, 1, 0, 1, 2048)
    make_proc(tmp_path, 100, 1, 100, 250 * 1024)
    make_proc(tmp_path, 200, 100, 200, 100 * 1024)
    make_proc(tmp_path, 300, 200, 300, 400 * 1024, swap_kb=100 * 1024)
    make_proc(tmp_path, 301, 300, 300, 50 * 1024)
    make_proc(tmp_path, 400, 100, 400, 10 * 1024)
    make_proc(tmp_path, 500, 1, 500, 900 * 1024)
    folder = tmp_path / "600"
    folder.mkdir()
    (folder / "status").write_text("Name:\tkthreadd\nPPid:\t0\nNSpgid:\t0\n")
    return tmp_path


def test_processes_reads_parent_group_and_memory_with_swap(fake_proc):
    assert Process(300, 200, 300, 500 * MIB) in process_tree.processes()


def test_a_kernel_thread_without_memory_counts_zero(fake_proc):
    assert Process(600, 0, 0, 0) in process_tree.processes()


def test_tree_is_the_root_and_all_its_descendants(fake_proc):
    assert sorted(p.pid for p in process_tree.tree(200)) == [200, 300, 301]


def test_tree_memory_sums_the_whole_tree(fake_proc):
    assert process_tree.tree_memory(200) == (100 + 400 + 100 + 50) * MIB


def test_tree_of_a_vanished_process_is_empty(fake_proc):
    assert process_tree.tree(999) == []


def test_kill_tree_signals_every_group_of_the_tree(fake_proc, mocker):
    killpg = mocker.patch("web.process_tree.os.killpg")
    mocker.patch("web.process_tree.os.getpgrp", return_value=1)

    process_tree.kill_tree(100, signal.SIGKILL)

    assert sorted(call.args for call in killpg.call_args_list) == [
        (100, signal.SIGKILL),
        (200, signal.SIGKILL),
        (300, signal.SIGKILL),
        (400, signal.SIGKILL),
    ]


def test_kill_tree_never_signals_the_server_own_group(fake_proc, mocker):
    killpg = mocker.patch("web.process_tree.os.killpg")
    mocker.patch("web.process_tree.os.getpgrp", return_value=200)

    process_tree.kill_tree(200, signal.SIGKILL)

    assert sorted(call.args[0] for call in killpg.call_args_list) == [300]


def test_kill_tree_ignores_groups_already_gone(fake_proc, mocker):
    killpg = mocker.patch("web.process_tree.os.killpg", side_effect=ProcessLookupError)
    mocker.patch("web.process_tree.os.getpgrp", return_value=1)

    process_tree.kill_tree(100, signal.SIGKILL)

    assert killpg.call_count == 4


def wait_dead(pid):
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.1)
    return False


def spawn_with_children(tmp_path, children):
    """Un shell dans son propre groupe, qui lance des enfants en arrière-plan et écrit leurs pid."""
    pids = tmp_path / "children"
    script = "".join(f"{child} & echo $! >> {pids}\n" for child in children) + "wait\n"
    process = subprocess.Popen(["sh", "-c", script], start_new_session=True)
    for _ in range(50):
        if pids.exists() and len(pids.read_text().split()) == len(children):
            break
        time.sleep(0.1)
    return process, [int(pid) for pid in pids.read_text().split()]


def test_kill_tree_kills_a_background_child_of_the_group(tmp_path):
    process, [child] = spawn_with_children(tmp_path, ["sleep 300"])

    process_tree.kill_tree(process.pid, signal.SIGKILL)

    assert process.wait(timeout=5) == -signal.SIGKILL
    assert wait_dead(child)


@pytest.mark.skipif(not LINUX, reason="l'arbre des descendants se lit dans /proc (Linux)")
def test_kill_tree_kills_a_child_that_left_the_group(tmp_path):
    """Le Bash de Claude CLI tourne dans sa propre session : tuer le seul groupe du CLI ne l'atteint pas."""
    process, [child] = spawn_with_children(tmp_path, ["setsid sleep 300"])
    assert os.getpgid(child) != process.pid

    process_tree.kill_tree(process.pid, signal.SIGKILL)

    assert process.wait(timeout=5) == -signal.SIGKILL
    assert wait_dead(child)


def test_without_proc_there_is_no_process(mocker, tmp_path):
    mocker.patch.object(process_tree, "PROC", tmp_path / "absent")
    assert process_tree.processes() == []
