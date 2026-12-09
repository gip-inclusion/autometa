"""Tests for web/memory_introspect — diagnostic RSS/heap stats."""

import asyncio

import pytest

from web import memory_introspect


def test_process_memory_parses_proc_status(mocker):
    mocker.patch("builtins.open", mocker.mock_open(read_data="VmRSS:\t 2048 kB\nVmSwap:\t 512 kB\n"))
    assert memory_introspect.process_memory() == {"rss_bytes": 2048 * 1024, "swap_bytes": 512 * 1024}


def test_process_memory_handles_missing_proc(mocker):
    mocker.patch("builtins.open", side_effect=OSError)
    assert memory_introspect.process_memory() == {"rss_bytes": 0, "swap_bytes": 0}


def test_malloc_arenas_returns_int_or_none():
    result = memory_introspect.malloc_arenas()
    assert result is None or isinstance(result, int)


def test_live_object_count_is_positive():
    assert memory_introspect.live_object_count() > 0


def test_running_task_count_none_outside_loop():
    assert memory_introspect.running_task_count() is None


def test_running_task_count_inside_loop():
    async def _count():
        return memory_introspect.running_task_count()

    assert asyncio.run(_count()) >= 1


def test_top_types_returns_name_count_tuples():
    result = memory_introspect.top_types(limit=5)
    assert len(result) <= 5
    assert all(isinstance(name, str) and isinstance(count, int) for name, count in result)


def test_tracemalloc_top_empty_when_not_tracing(mocker):
    mocker.patch.object(memory_introspect.tracemalloc, "is_tracing", return_value=False)
    assert memory_introspect.tracemalloc_top() == []


def test_gather_cheap_omits_heavy_keys(mocker):
    mocker.patch.object(memory_introspect, "malloc_arenas", return_value=2)
    data = memory_introspect.gather(tasks=3)
    assert data["malloc_arenas"] == 2
    assert data["tasks"] == 3
    assert {"rss_bytes", "swap_bytes", "gc_objects"} <= data.keys()
    assert "top_types" not in data and "tracemalloc_top" not in data


def test_gather_deep_adds_heap(mocker):
    mocker.patch.object(memory_introspect, "malloc_arenas", return_value=None)
    mocker.patch.object(memory_introspect, "top_types", return_value=[("dict", 10)])
    mocker.patch.object(memory_introspect, "tracemalloc_top", return_value=["site"])
    data = memory_introspect.gather(deep=True)
    assert data["top_types"] == [("dict", 10)]
    assert data["tracemalloc_top"] == ["site"]


@pytest.mark.parametrize("deep", [False, True])
def test_log_snapshot_emits_and_returns(mocker, deep):
    mocker.patch.object(memory_introspect, "malloc_arenas", return_value=2)
    mocker.patch.object(memory_introspect, "top_types", return_value=[("dict", 1)])
    mocker.patch.object(memory_introspect, "tracemalloc_top", return_value=["site"])
    info = mocker.spy(memory_introspect.logger, "info")
    data = memory_introspect.log_snapshot(deep=deep, tasks=2)
    assert {"rss_bytes", "malloc_arenas", "gc_objects", "tasks"} <= data.keys()
    assert info.called


def test_container_memory_reads_cgroup_v2(mocker, tmp_path):
    mocker.patch("web.memory_introspect.CGROUP", tmp_path)
    (tmp_path / "memory.max").write_text("536870912\n")
    (tmp_path / "memory.current").write_text("536862720\n")
    (tmp_path / "memory.peak").write_text("536870912\n")
    (tmp_path / "memory.events").write_text("low 0\nhigh 0\nmax 12\noom 1\noom_kill 1\n")
    assert memory_introspect.container_memory() == {
        "limit": "536870912",
        "used": "536862720",
        "peak": "536870912",
        "oom_kill": "1",
    }


def test_container_memory_falls_back_to_cgroup_v1(mocker, tmp_path):
    mocker.patch("web.memory_introspect.CGROUP", tmp_path)
    (tmp_path / "memory").mkdir()
    (tmp_path / "memory" / "memory.limit_in_bytes").write_text("1073741824")
    (tmp_path / "memory" / "memory.oom_control").write_text("oom_kill_disable 0\nunder_oom 0\noom_kill 2\n")
    assert memory_introspect.container_memory() == {
        "limit": "1073741824",
        "used": None,
        "peak": None,
        "oom_kill": "2",
    }


def test_container_memory_outside_a_container_is_all_none(mocker, tmp_path):
    mocker.patch("web.memory_introspect.CGROUP", tmp_path / "absent")
    assert set(memory_introspect.container_memory().values()) == {None}


def write_cgroup(root, files):
    for name, content in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(content)


V2_STAT = "anon 1500\nfile 900\nactive_file 300\ninactive_file 600\n"
V1_STAT = "cache 900\ninactive_file 10\ntotal_inactive_file 600\nswap 5\ntotal_swap 200\n"


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        (
            {
                "memory.max": "4000\n",
                "memory.current": "2400\n",
                "memory.stat": V2_STAT,
                "memory.swap.current": "200\n",
            },
            (2000, 4000),
        ),
        ({"memory.max": "4000\n", "memory.current": "2400\n", "memory.stat": V2_STAT}, (1800, 4000)),
        (
            {
                "memory/memory.limit_in_bytes": "4000\n",
                "memory/memory.usage_in_bytes": "2400\n",
                "memory/memory.stat": V1_STAT,
            },
            (2000, 4000),
        ),
        ({"memory.max": "max\n", "memory.current": "2400\n", "memory.stat": V2_STAT}, None),
        ({}, None),
    ],
    ids=["v2-avec-swap", "v2-sans-swap", "v1", "v2-sans-limite", "hors-conteneur"],
)
def test_container_pressure_is_ram_without_reclaimable_cache_plus_swap(mocker, tmp_path, files, expected):
    mocker.patch("web.memory_introspect.CGROUP", tmp_path)
    write_cgroup(tmp_path, files)
    assert memory_introspect.container_pressure() == expected
