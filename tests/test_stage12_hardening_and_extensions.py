"""阶段 12：并发锁、分布式 Redis Pub/Sub SSE、原子 Lua 限流、缓存防穿透、MySQL 兼容与 Copilot 上下文压缩测试。"""

from __future__ import annotations

import asyncio
import queue as thread_queue
import threading
import uuid
from types import SimpleNamespace

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, text

from backend.enterprise.agents.analytics_agent import ask_finance_analytics, compact_conversation_history
from backend.enterprise.agents.critic import run_critic_review
from backend.enterprise.agents.event_bus import AGENT_EVENT_BUS, ClaimEventBus
from backend.enterprise.agents.investigate import InvestigationReport, _build_user_payload, _extract_usage
from backend.enterprise.company_data import employee_map, load_company
from backend.enterprise.models import Approval, AuditLog, EpisodicMemory, User
from backend.enterprise.service import ServiceError, decide_claim
from backend.enterprise.worker import run_worker_forever
from backend.shared.cache import CacheClient, MemoryCacheBackend
from backend.shared.middleware import RedisRateLimitBackend
from backend.shared.schema import _normalize_column_ddl, ensure_indexes
from tests.test_iteration1 import _apps, _auth, _login, _upload_xml


def test_decide_claim_concurrent_atomic_lock(tmp_path):
    enterprise, _ = _apps(tmp_path)
    with TestClient(enterprise) as client:
        emp = _login(client, "e012@example.com")
        fid = _upload_xml(client, emp, "12120001", "80.00")
        created = client.post(
            "/api/claims",
            headers=_auth(emp),
            json={
                "reason": "研发日常交通并发审批测试",
                "lines": [{"amount": "80.00", "spent_date": "2026-03-02", "category": "交通", "file_id": fid}],
            },
        )
        assert created.status_code == 201
        claim_id = created.json()["id"]
        assert created.json()["status"] == "mgr_review"

    factory = enterprise.state.factory
    company = enterprise.state.company
    with factory() as db:
        mgr_user = db.scalars(select(User).where(User.employee_id == "E010")).first()
        assert mgr_user is not None

    n_threads = 8
    barrier = threading.Barrier(n_threads)
    results: list[tuple[str, int | str]] = []
    lock = threading.Lock()

    def _worker() -> None:
        barrier.wait()
        with factory() as session:
            try:
                out = decide_claim(
                    session,
                    company,
                    claim_id=claim_id,
                    actor=mgr_user,
                    decision="reject",
                    reason="并发审批单次生效测试",
                    version=1,
                    confirm=True,
                )
                with lock:
                    results.append(("ok", out["status"]))
            except ServiceError as exc:
                with lock:
                    results.append(("err", exc.status_code))

    threads = [threading.Thread(target=_worker) for _ in range(n_threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)

    oks = [r for r in results if r[0] == "ok"]
    errs = [r for r in results if r[0] == "err"]
    assert len(oks) == 1
    assert oks[0][1] == "rejected"
    assert len(errs) == n_threads - 1
    assert all(code in {403, 409} for _, code in errs)

    with factory() as db:
        assert int(db.scalar(select(func.count()).select_from(Approval).where(Approval.claim_id == claim_id)) or 0) == 1
        assert (
            int(
                db.scalar(
                    select(func.count())
                    .select_from(AuditLog)
                    .where(AuditLog.object_id == claim_id, AuditLog.action == "reject")
                )
                or 0
            )
            == 1
        )
        assert (
            int(
                db.scalar(
                    select(func.count()).select_from(EpisodicMemory).where(EpisodicMemory.claim_id == claim_id)
                )
                or 0
            )
            == 1
        )


def test_redis_lua_rate_limiter_atomic_script():
    class _FakeLuaRedis:
        def __init__(self) -> None:
            self.calls: list[tuple] = []
            self.zsets: dict[str, list[tuple[str, int]]] = {}
            self.broken = False

        def eval(self, script: str, numkeys: int, key: str, now_ms: int, cutoff_ms: int, limit: int, window_sec: int, member: str):
            assert numkeys == 1
            assert "ZREMRANGEBYSCORE" in script and "ZCARD" in script
            if self.broken:
                raise ConnectionError("redis unreachable")
            self.calls.append((key, limit, window_sec))
            bucket = [(m, s) for m, s in self.zsets.get(key, []) if s > cutoff_ms]
            self.zsets[key] = bucket
            if len(bucket) >= int(limit):
                return [0, max(1, int(window_sec))]
            bucket.append((member, int(now_ms)))
            return [1, 0]

    fake = _FakeLuaRedis()
    limiter = RedisRateLimitBackend("", client=fake)
    assert limiter.check_and_hit("ip1:/api/auth/login", 3, 60) == (True, 0)
    assert limiter.check_and_hit("ip1:/api/auth/login", 3, 60) == (True, 0)
    assert limiter.check_and_hit("ip1:/api/auth/login", 3, 60) == (True, 0)
    allowed, retry = limiter.check_and_hit("ip1:/api/auth/login", 3, 60)
    assert allowed is False
    assert retry >= 1

    fake.broken = True
    assert limiter.check_and_hit("ip1:/api/auth/login", 3, 60) == (True, 0)


def test_redis_event_bus_cross_instance_pubsub_and_replay():
    class _FakePubSub:
        def __init__(self, broker) -> None:
            self._broker = broker
            self._channels: set[str] = set()
            self._q: thread_queue.Queue = thread_queue.Queue()

        def subscribe(self, channel: str) -> None:
            self._channels.add(channel)
            with self._broker.lock:
                self._broker.subs.setdefault(channel, []).append(self._q)

        def get_message(self, timeout: float = 0.1):
            try:
                return self._q.get(timeout=timeout)
            except thread_queue.Empty:
                return None

        def unsubscribe(self, channel: str) -> None:
            self._channels.discard(channel)

        def close(self) -> None:
            with self._broker.lock:
                for lst in self._broker.subs.values():
                    if self._q in lst:
                        lst.remove(self._q)

    class _FakeRedisBroker:
        def __init__(self) -> None:
            self.lock = threading.Lock()
            self.counters: dict[str, int] = {}
            self.lists: dict[str, list[str]] = {}
            self.subs: dict[str, list[thread_queue.Queue]] = {}

        def incr(self, key: str) -> int:
            with self.lock:
                self.counters[key] = self.counters.get(key, 0) + 1
                return self.counters[key]

        def expire(self, key: str, ttl: int) -> None:
            del key, ttl

        def rpush(self, key: str, val: str) -> None:
            with self.lock:
                self.lists.setdefault(key, []).append(val)

        def ltrim(self, key: str, start: int, end: int) -> None:
            with self.lock:
                items = self.lists.get(key, [])
                if start < 0 and end == -1:
                    self.lists[key] = items[start:]

        def lrange(self, key: str, start: int, end: int) -> list[str]:
            del start, end
            with self.lock:
                return list(self.lists.get(key, []))

        def publish(self, channel: str, val: str) -> None:
            with self.lock:
                targets = list(self.subs.get(channel, []))
            for q in targets:
                q.put({"type": "message", "channel": channel, "data": val})

        def delete(self, *keys: str) -> None:
            with self.lock:
                for k in keys:
                    self.counters.pop(k, None)
                    self.lists.pop(k, None)

        def pubsub(self, ignore_subscribe_messages: bool = True):
            del ignore_subscribe_messages
            return _FakePubSub(self)

    broker = _FakeRedisBroker()
    worker_bus = ClaimEventBus()
    api_bus = ClaimEventBus()
    assert worker_bus.configure_redis(client=broker) is True
    assert api_bus.configure_redis(client=broker) is True
    assert api_bus.backend_name == "redis"

    async def _verify() -> None:
        async with api_bus.subscribe("claim-cross-1") as (replay, q):
            assert replay == []
            t = threading.Thread(
                target=lambda: (
                    worker_bus.publish("claim-cross-1", "tool_call", {"tool": "query_travel"}),
                    worker_bus.publish("claim-cross-1", "completed", {"status": "mgr_review"}),
                )
            )
            t.start()
            evt1 = await asyncio.wait_for(q.get(), timeout=2.0)
            evt2 = await asyncio.wait_for(q.get(), timeout=2.0)
            t.join(timeout=2.0)
            assert evt1["event"] == "tool_call"
            assert evt2["event"] == "completed"
            assert evt1["seq"] == 1 and evt2["seq"] == 2

        late_history = api_bus.history("claim-cross-1")
        assert [item["event"] for item in late_history] == ["tool_call", "completed"]

    asyncio.run(_verify())


def test_cache_penetration_null_sentinel():
    cache = CacheClient(MemoryCacheBackend(), name="penetration-test")
    db_calls = 0

    def _missing_loader():
        nonlocal db_calls
        db_calls += 1
        return None

    for _ in range(50):
        out = cache.get_or_load("claim:not_exist", 60, _missing_loader, cache_none=True, null_ttl_seconds=15)
        assert out is None

    assert db_calls == 1
    assert cache.stats()["null_hits"] == 49
    assert cache.stats()["misses"] == 1


def test_critic_revision_reuses_prior_tool_results():
    company = load_company()
    case = {
        "employee_id": "E012",
        "claim_id": "c-rev-1",
        "adapters_disabled": [],
        "claim": {"reason": "客户现场支持", "lines": [{"amount": "120.00", "category": "交通"}]},
        "context": {"similar_cases": []},
        "tool_trace": [
            {"tool": "query_travel", "input": {"date_filter": "2026-03-14"}, "output": '[{"id":"tr-1"}]'},
            {"tool": "critic_review", "input": {"phase": "initial"}, "output": "need crm"},
            {"tool": "query_policy", "input": {"question": "交通标准"}, "output": "交通每天 150 元"},
        ],
    }
    judged = {"flags": ["spacetime_conflict"], "prediction": {"risk": "high", "unverified": []}}
    payload = _build_user_payload(
        case,
        judged,
        company,
        round_num=1,
        max_rounds=2,
        critic_feedback={"issues": [], "missing_checks": ["query_crm"], "comment": "请补查 CRM"},
    )
    trusted = payload["TRUSTED_SYSTEM_CONTEXT"]
    assert "PRIOR_ROUND_TOOL_RESULTS" in trusted
    reused_names = [item["tool"] for item in trusted["PRIOR_ROUND_TOOL_RESULTS"]]
    assert reused_names == ["query_travel", "query_policy"]


def test_schema_dialect_compat_sqlite_and_mysql(tmp_path):
    assert _normalize_column_ddl("mysql", "TEXT DEFAULT ''") == "TEXT"
    assert _normalize_column_ddl("postgresql", "TEXT DEFAULT ''") == "TEXT DEFAULT ''"

    engine = create_engine(f"sqlite:///{tmp_path / 'schema_compat.sqlite'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE sample_items (id TEXT PRIMARY KEY, dept TEXT, month TEXT)"))
    stmts = ["CREATE INDEX IF NOT EXISTS ix_sample_dept_month ON sample_items (dept, month)"]
    ensure_indexes(engine, stmts)
    ensure_indexes(engine, stmts)  # 第二次幂等跳过不报错


def test_copilot_multi_turn_and_context_compaction(tmp_path):
    uid = str(uuid.uuid4())
    history = []
    for idx in range(5):
        history.append({"role": "user", "content": f"第{idx + 1}问：请核对 2026-03 研发部单据 {uid} 金额 ¥1280.00"})
        history.append({"role": "assistant", "content": f"第{idx + 1}答：已查实单据 {uid}，总额 ¥1280.00。"})

    comp = compact_conversation_history(history, keep_recent_messages=4, max_tokens=200)
    assert comp["compacted"] is True
    assert comp["dropped_messages"] == 6
    assert len(comp["recent"]) == 4
    assert "2026-03" in comp["summary"]
    assert "¥1280.00" in comp["summary"]
    assert uid in comp["summary"]

    enterprise, _ = _apps(tmp_path)
    with TestClient(enterprise) as client:
        fin = _login(client, "e003@example.com")
        resp = client.post(
            "/api/finance/ask",
            headers=_auth(fin),
            json={
                "question": "基于刚才的对话，其中研发部情况如何？",
                "history": history,
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["compacted"] is True
        assert body["history_turns_used"] == 6
        assert "¥1280.00" in body["conversation_summary"]

    with enterprise.state.factory() as db:
        fin_user = db.scalars(select(User).where(User.employee_id == "E003")).first()
        assert fin_user is not None
        out = ask_finance_analytics(
            db,
            enterprise.state.company,
            employee_map(enterprise.state.company),
            actor=fin_user,
            question="继续核对",
            history=history,
            runner=lambda p: {"answer": f"摘要长度={len(p['conversation_summary'])}", "highlights": [], "cited_claim_ids": []},
        )
        assert out["compacted"] is True


def test_external_worker_wires_redis_cache_and_event_bus(tmp_path, monkeypatch):
    captured: dict[str, object] = {}

    def _fake_build_cache(url: str = "", *, name: str = "default", max_entries: int = 512):
        del max_entries
        captured["cache_url"] = url
        captured["cache_name"] = name
        return CacheClient(MemoryCacheBackend(), name=name)

    def _fake_cfg_redis(redis_url: str = "", **_kwargs):
        captured["bus_url"] = redis_url
        return True

    def _fake_loop(factory, company, stop, executor, pool_size, lease, poll_interval, runner, cache=None):
        del factory, company, stop, executor, pool_size, lease, poll_interval, runner
        captured["loop_cache"] = cache

    import backend.shared.cache as cache_mod
    import backend.enterprise.worker as worker_mod

    monkeypatch.setattr(cache_mod, "build_cache", _fake_build_cache)
    monkeypatch.setattr(AGENT_EVENT_BUS, "configure_redis", _fake_cfg_redis)
    monkeypatch.setattr(worker_mod, "_loop", _fake_loop)

    run_worker_forever(
        database_url=f"sqlite:///{tmp_path / 'worker_wire.sqlite'}",
        redis_url="redis://127.0.0.1:6379/9",
    )
    assert captured["cache_url"] == "redis://127.0.0.1:6379/9"
    assert captured["bus_url"] == "redis://127.0.0.1:6379/9"
    assert isinstance(captured["loop_cache"], CacheClient)
    _ = SimpleNamespace()


def test_extract_usage_handles_agentscope_pydantic_usage():
    usage_obj = SimpleNamespace(input_tokens=320, output_tokens=48, cache_input_tokens=128)
    reply = SimpleNamespace(usage=usage_obj)
    parsed = _extract_usage(reply)
    assert parsed["prompt_tokens"] == 320
    assert parsed["completion_tokens"] == 48
    assert parsed["cache_input_tokens"] == 128
    assert parsed["total_tokens"] == 368


def test_critic_short_circuits_deterministic_issues_without_llm(monkeypatch):
    import backend.enterprise.agents.critic as critic_mod

    llm_called = False

    async def _fail_if_called(*_args, **_kwargs):
        nonlocal llm_called
        llm_called = True
        raise AssertionError("确定性质检命中时不应再调用 LLM Critic")

    monkeypatch.setattr(critic_mod, "_run_llm_critic", _fail_if_called)
    monkeypatch.setenv("EXPENSE_MODEL_ENABLED", "1")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy-key-should-not-be-called")

    case = {
        "claim": {"reason": "研发采购", "lines": [{"amount": "120.00", "category": "办公"}]},
        "context": {},
        "tool_trace": [],
        "adapters_disabled": [],
    }
    judged = {"flags": [], "prediction": {"risk": "low", "unverified": []}}
    bad_report = InvestigationReport(
        risk="low",
        recommendation="通过建议",
        summary="疑似错误引用",
        evidence_refs=["non-existent-id-999"],
    )
    verdict = run_critic_review(case, judged, bad_report)
    assert llm_called is False
    assert verdict.approved is False
    assert verdict.recommended_action == "revise"
    assert any("non-existent-id-999" in x for x in verdict.issues)


def test_payload_category_scoping_and_verified_disambig_fast_accept(monkeypatch):
    import backend.enterprise.agents.critic as critic_mod

    company = load_company()
    case = {
        "employee_id": "E012",
        "claim": {
            "reason": "杭州客户现场出差住宿",
            "lines": [
                {
                    "amount": "380.00",
                    "spent_date": "2026-03-14",
                    "category": "住宿",
                    "city": "杭州",
                    "file_id": "f-noise-123",
                    "primary_voucher": {
                        "id": "v-1",
                        "kind": "einvoice_xml",
                        "trust": "L1",
                        "sha256": "abc123",
                        "raw_text": "very long xml body",
                    },
                }
            ],
        },
        "context": {
            "attendance": [{"id": "att-1", "date": "2026-03-14", "city": "上海"}],
            "travel_orders": [{"id": "tr-hz-1", "city": "杭州", "start": "2026-03-14", "end": "2026-03-15"}],
            "calendar": [{"id": "cal-hz-1", "date": "2026-03-14", "city": "杭州"}],
        },
        "tool_trace": [{"tool": "query_travel", "output": "ok"}],
        "adapters_disabled": [],
    }
    judged = {"flags": ["spacetime_conflict"], "prediction": {"risk": "high", "unverified": []}}
    payload = _build_user_payload(case, judged, company, round_num=1, max_rounds=2, enable_prefetch=True)
    emp_pol = payload["TRUSTED_SYSTEM_CONTEXT"]["employee_policy"]
    assert list(emp_pol["standards"].keys()) == ["住宿"]
    assert "no_invoice_limits" not in emp_pol
    untrusted_line = payload["UNTRUSTED_CLAIM_DATA"]["claim"]["lines"][0]
    assert "file_id" not in untrusted_line
    assert "raw_text" not in untrusted_line["primary_voucher"]

    # 已通过代码层消歧核验的 <2000 元 L1 差旅住宿单，应免调冗余 LLM Critic
    called = False

    async def _fail_if_llm_called(*_args, **_kwargs):
        nonlocal called
        called = True
        raise AssertionError("verified disambiguation <2000 L1/L2 travel should fast_accept without LLM")

    monkeypatch.setattr(critic_mod, "_run_llm_critic", _fail_if_llm_called)
    monkeypatch.setenv("EXPENSE_MODEL_ENABLED", "1")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "dummy-key")
    good_disambig = InvestigationReport(
        risk="low",
        recommendation="通过建议",
        summary="上午上海打卡下午赴杭住宿合理",
        evidence_refs=["tr-hz-1", "cal-hz-1"],
        disambiguated=True,
        disambiguation_evidence_ids=["tr-hz-1", "cal-hz-1"],
    )
    v1 = run_critic_review(case, judged, good_disambig)
    assert called is False
    assert v1.approved is True

    # >=2000 元办公大额放行仍必须触发 LLM Critic 质检，绝不跳过
    high_office_case = {
        "employee_id": "E010",
        "claim": {
            "reason": "研发服务器采购",
            "lines": [
                {
                    "amount": "2200.00",
                    "spent_date": "2026-03-14",
                    "category": "办公",
                    "primary_voucher": {"id": "v-2", "kind": "einvoice_xml", "trust": "L1", "item_name": "高端足浴卡"},
                }
            ],
        },
        "context": {},
        "tool_trace": [{"tool": "query_policy", "output": "ok"}],
        "adapters_disabled": [],
    }
    captured_high = False

    async def _mock_high_critic(*_args, **_kwargs):
        nonlocal captured_high
        captured_high = True
        return critic_mod.CriticVerdict(approved=False, recommended_action="escalate_human", comment="可疑"), {"prompt_tokens": 100, "completion_tokens": 20, "cache_input_tokens": 0}

    monkeypatch.setattr(critic_mod, "_run_llm_critic", _mock_high_critic)
    bad_pass = InvestigationReport(risk="low", recommendation="通过建议", summary="办公采购", evidence_refs=["v-2"])
    v2 = run_critic_review(high_office_case, {"flags": [], "prediction": {"risk": "medium", "unverified": []}}, bad_pass)
    assert captured_high is True
    assert v2.approved is False

