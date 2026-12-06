"""Pre-gen that has finished must let go of its borrowed cores, and a settings save must not
start it again. (A finished server was put back into pre-gen by every settings save, then
"continued" a task Chunky no longer had, and held the cores forever.)"""
import asyncio

import pytest
from fastapi.testclient import TestClient

from app import config, dockerctl, main, pregen, servers, state, topology, users


class Hub:
    def __init__(self):
        self.lines = []
        self.seq = 0

    def since(self, seq):
        return [(i + 1, l) for i, l in enumerate(self.lines) if i + 1 > seq]


class Alloc:
    def __init__(self):
        self.burst = {}
        self.returned = []

    def lend_burst(self, sid, n, m):
        self.burst[sid] = [3]
        return [3]

    def return_burst(self, sid):
        self.burst.pop(sid, None)
        self.returned.append(sid)

    def cpus_for(self, sid, include_burst=True):
        return [0, 1] + ([6, 7] if sid in self.burst else [])


@pytest.fixture
def srv(monkeypatch):
    hub, alloc, said = Hub(), Alloc(), []
    chunky = {"progress": "", "running": False}
    state.put({"id": "c", "name": "create", "kind": "forge", "loader": "forge", "phase": "online", "mc_version": "1.19.2",
               "pregen": {"stage": "background", "method": "chunky", "percent": 99.98, "full_radius": 5000,
                          "spawn_radius": 750, "chunky_task": 5000}})
    monkeypatch.setattr(pregen, "POLL_S", 0.01)
    monkeypatch.setattr(dockerctl, "hub", lambda sid: hub)
    monkeypatch.setattr(dockerctl, "status", lambda sid: "running")
    monkeypatch.setattr(dockerctl, "set_cpuset", lambda sid, cpus: None)
    monkeypatch.setattr(topology, "allocator", lambda: alloc)

    async def arcmd(s, cmd):
        said.append(cmd)
        if cmd == "chunky progress":
            return "[Chunky] Task running for minecraft:overworld. Processed: 10 chunks (12.00%)" if chunky["running"] else "[Chunky] No tasks running."
        if cmd == "chunky start":
            chunky["running"] = True
        return "[Chunky] ok"

    async def tick(s):
        return {"avg": 5.0, "p95": 8.0}

    async def players(s):
        return 0

    async def nothing(*a, **k):
        return None
    monkeypatch.setattr(servers, "arcmd", arcmd)
    monkeypatch.setattr(pregen, "_tick", tick)
    monkeypatch.setattr(pregen, "_players", players)
    monkeypatch.setattr(pregen, "_map_now", nothing)
    monkeypatch.setattr(pregen, "asyncio", _FastAsyncio())
    return hub, alloc, said, chunky


class _FastAsyncio:
    """asyncio, with the 3 s wait after 'continue' made instant."""
    def __getattr__(self, k):
        return getattr(asyncio, k)

    async def sleep(self, t):
        await asyncio.sleep(min(t, 0.01))


def test_continuing_a_finished_task_ends_it_and_gives_the_cores_back(srv):
    hub, alloc, said, chunky = srv
    asyncio.run(asyncio.wait_for(pregen.background("c"), 5))
    p = state.get("c")["pregen"]
    assert p["stage"] == "done" and p["percent"] == 100.0
    assert "chunky continue" in said and "chunky progress" in said and "chunky start" not in said
    assert alloc.returned == ["c"] and "c" not in alloc.burst


def test_a_lost_task_that_hadnt_finished_starts_again(srv):
    hub, alloc, said, chunky = srv
    state.get("c")["pregen"]["percent"] = 40.0

    async def go():
        t = asyncio.create_task(pregen.background("c"))
        for _ in range(200):
            await asyncio.sleep(0.01)
            if "chunky start" in said:
                break
        hub.lines.append("[Chunky] Task finished for minecraft:overworld. Processed: 390000 chunks (100.00%)")
        await asyncio.wait_for(t, 5)
    asyncio.run(go())
    assert "chunky start" in said and state.get("c")["pregen"]["stage"] == "done"


def test_quiet_task_that_ended_without_saying_so(srv, monkeypatch):
    """The 'finished' line was missed while it ran: after a quiet spell, ask Chunky."""
    hub, alloc, said, chunky = srv
    monkeypatch.setattr(pregen, "QUIET_S", 0.05)
    chunky["running"] = True                           # 'continue' finds a task...
    state.get("c")["pregen"]["percent"] = 99.9

    async def go():
        t = asyncio.create_task(pregen.background("c"))
        await asyncio.sleep(0.03)
        chunky["running"] = False                      # ...which then ends without a line we saw
        await asyncio.wait_for(t, 5)
    asyncio.run(go())
    assert state.get("c")["pregen"]["stage"] == "done" and alloc.returned == ["c"]


def test_settings_save_doesnt_restart_a_finished_pregen(srv, monkeypatch):
    hub, alloc, said, chunky = srv
    monkeypatch.setattr(config, "ADMIN_PASSWORD", "pw")
    users._fails.clear(); users.ensure_bootstrap()
    state.update("c", pregen={**state.get("c")["pregen"], "stage": "done", "percent": 100.0},
                 memory={"max_gb": 8, "init_gb": 4, "auto": True}, java_tag="java17", rcon_password="x")
    started = []
    monkeypatch.setattr(pregen, "background", lambda sid, start_new=False: started.append(sid) or asyncio.sleep(0))
    c = TestClient(main.app)
    c.post("/api/login", json={"username": "admin", "password": "pw"})
    r = c.patch("/api/servers/c", json={"full_radius": 5000, "auto_memory": True})   # same radius
    assert r.status_code == 200, r.text
    assert state.get("c")["pregen"]["stage"] == "done" and started == []

    r = c.patch("/api/servers/c", json={"full_radius": 8000})                         # bigger: goes now
    assert state.get("c")["pregen"]["stage"] == "background" and state.get("c")["pregen"]["full_radius"] == 8000
    assert started == ["c"]

    alloc.burst["c"] = [3]
    r = c.patch("/api/servers/c", json={"full_radius": 0})                             # 0: off
    p = state.get("c")["pregen"]
    assert p["stage"] == "done" and p["full_radius"] == 0 and alloc.returned == ["c"]


def test_radius_set_to_zero_while_it_runs_stops_it(srv):
    hub, alloc, said, chunky = srv
    state.get("c")["pregen"].update(percent=30.0, chunky_task=5000)
    chunky["running"] = True

    async def go():
        t = asyncio.create_task(pregen.background("c"))
        await asyncio.sleep(0.05)
        state.get("c")["pregen"].update(full_radius=0, stage="done")       # what the settings save does
        await asyncio.wait_for(t, 5)
    asyncio.run(go())
    assert any(c.startswith("chunky cancel") for c in said) and alloc.returned == ["c"]
