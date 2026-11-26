import base64
import os
import unittest

os.environ.setdefault("DATABASE_URL", "sqlite+pysqlite:///:memory:")
os.environ.setdefault("JWT_SECRET", "integration-test-secret")
os.environ.setdefault("DEMO_PASSWORD", "Demo-DbWorkbench-2026")
os.environ["SEED_DEMO"] = "false"

from sqlalchemy import create_engine, insert, select, text
from sqlalchemy.pool import StaticPool

# 全模块共享的单一内存 engine：StaticPool 让所有连接复用同一个底层
# sqlite 连接，因此 services 以 ``from resources import engine`` 绑定的
# 引用与 TestClient、worker 始终看到同一份内存库。
import src.config.resources as resources

TEST_ENGINE = create_engine(
    "sqlite+pysqlite:///:memory:",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
resources.engine = TEST_ENGINE

from src.constants.job_state import JobState
from src.constants.roles import Role
from src.constants.version_state import VersionStatus
from src.domain.page import HEADER_BYTES, SLOT_BYTES, SlottedPage
from src.models.audit import audit
from src.models.base import metadata
from src.models.cases import cases
from src.models.reviews import reviews
from src.models.runs import runs
from src.models.users import users
from src.models.versions import case_versions
from src.utils.passwords import hash_password


class FakeRedis:
    def __init__(self):
        self.kv = {}

    def ping(self):
        return True

    def get(self, key):
        return self.kv.get(key)

    def set(self, key, value, ex=None):
        self.kv[key] = value

    def lpush(self, key, value):
        self.kv.setdefault(key, []).insert(0, value)

    def ltrim(self, key, start, end):
        if key in self.kv:
            self.kv[key] = self.kv[key][:end + 1]

    def blpop(self, key, timeout=0):
        return None


resources.cache = FakeRedis()


def snapshot_from_page(page):
    directory = []
    for index, item in enumerate(page.slots):
        directory.append(None if item is None
                         else {"offset": item.offset, "length": item.length, "key": item.key})
    return {
        "page_size": page.size,
        "free_boundary": HEADER_BYTES + SLOT_BYTES * len(page.slots),
        "slot_directory": directory,
        "raw_bytes": base64.b64encode(bytes(page.data)).decode("ascii"),
    }


def make_snapshot(size=192):
    page = SlottedPage(size)
    page.insert("GM-071", "首件合格；模温 184C".encode())
    page.insert("GM-072", "空跑，传感器抖动".encode())
    page.insert("GM-073", "更换下压块，待复核".encode())
    # 扩写触发迁移留下空洞，再删除中间槽，制造真实碎片与空闲边界。
    page.update("GM-071", "首件合格；模温 184C。裂纹复测通过，主管盖印。".encode())
    page.delete("GM-072")
    return snapshot_from_page(page)


def overlap_snapshot():
    page = SlottedPage(192)
    page.insert("GM-071", "首件合格；模温 184C".encode())
    page.insert("GM-073", "更换下压块".encode())
    snapshot = snapshot_from_page(page)
    live = [item for item in snapshot["slot_directory"] if item]
    live[1]["offset"] = live[0]["offset"] + 1  # 让两条活槽字节区间重叠
    return snapshot


# 在任何 service/route/main 模块 import 之前完成建表，保证绑定的 engine 有效。
with TEST_ENGINE.begin() as db:
    metadata.create_all(db)


class IntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        from src.main import app
        cls.client_factory = TestClient
        cls.app = app

    def setUp(self):
        self.engine = TEST_ENGINE
        # 清掉所有业务表，保留表结构；每个用例从干净数据起跑。
        with self.engine.begin() as db:
            for table in (audit, runs, reviews, case_versions, cases, users):
                db.execute(table.delete())
            for role in Role:
                db.execute(insert(users).values(
                    username=role.value, role=role.value,
                    password_hash=hash_password("Demo-DbWorkbench-2026"),
                ))
        self.client = self.client_factory(self.app)
        self.token = self.login(Role.OPERATOR.value)
        self.headers = {"Authorization": f"Bearer {self.token}"}

    def login(self, username):
        response = self.client.post("/auth/login", json={
            "username": username, "password": "Demo-DbWorkbench-2026"})
        assert response.status_code == 200, response.text
        return response.json()["token"]

    def run_next_job(self, run_id):
        """模拟 worker：FIFO 处理直到指定批次离开队列，失败则走 fail() 落库。"""
        from src.services.execution import JobFailure, fail, service_one
        while True:
            try:
                handled = service_one()
            except JobFailure as exc:
                fail(exc)
                handled = True
            status = self.engine.connect().execute(
                select(runs.c.status).where(runs.c.id == run_id)
            ).scalar_one()
            if status != JobState.QUEUED:
                return status
            if not handled:
                self.fail(f"批次 {run_id} 一直停留在队列中")

    def create_case(self, payload=None, title="C4 三号模具清班"):
        payload = payload or {"operations": [
            {"op": "insert", "key": "GM-071", "note": "06:50 首件合格"},
            {"op": "compact"},
        ]}
        response = self.client.post("/cases", headers=self.headers, json={
            "title": title, "description": "集成测试资料", "payload": payload})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def version_id(self, case_id, number):
        rows = self.client.get(f"/cases/{case_id}/versions", headers=self.headers).json()
        return next(v["id"] for v in rows if v["number"] == number)

    def versions(self, case_id):
        rows = self.client.get(f"/cases/{case_id}/versions", headers=self.headers).json()
        return {v["number"]: v for v in rows}

    def test_first_version_pending_blocks_normal_run_until_verified(self):
        case = self.create_case()
        self.assertIsNone(case["active_version"])
        self.assertEqual(case["pending_version"], 1)
        blocked = self.client.post(f"/cases/{case['id']}/runs", headers=self.headers,
                                   json={"parameter": 192})
        self.assertEqual(blocked.status_code, 409)

        trial = self.client.post(f"/cases/{case['id']}/runs", headers=self.headers,
                                 json={"parameter": 192, "version_id": self.version_id(case["id"], 1),
                                       "trial": True})
        self.assertEqual(trial.status_code, 202, trial.text)
        self.assertEqual(trial.json()["promotion"], "trial")
        self.assertEqual(self.run_next_job(trial.json()["id"]), JobState.DONE)

        run = self.client.get(f"/runs/{trial.json()['id']}", headers=self.headers).json()
        self.assertEqual(run["status"], JobState.DONE)
        self.assertEqual(run["version_number"], 1)
        self.assertEqual(run["pinned"], 1)
        self.assertEqual(run["result"]["provenance"]["version_number"], 1)

        refreshed = self.client.get(f"/cases/{case['id']}", headers=self.headers).json()
        self.assertEqual(refreshed["active_version"], 1)
        self.assertIsNone(refreshed["pending_version"])

    def test_snapshot_revision_round_trip_and_promotion(self):
        case = self.create_case()
        first = self.client.post(f"/cases/{case['id']}/runs", headers=self.headers,
                                 json={"parameter": 192, "version_id": self.version_id(case["id"], 1),
                                       "trial": True})
        self.assertEqual(self.run_next_job(first.json()["id"]), JobState.DONE)

        snapshot = make_snapshot()
        revision = self.client.post(f"/cases/{case['id']}/versions", headers=self.headers,
                                    json={"payload": {"snapshot": snapshot, "operations": [
                                        {"op": "insert", "key": "GM-074", "note": "08:20 清班"}]},
                                        "note": "检修带回副本"})
        self.assertEqual(revision.status_code, 202, revision.text)
        self.assertEqual(revision.json()["number"], 2)
        self.assertEqual(revision.json()["status"], VersionStatus.PENDING)

        # 等验期间照常接单：旧生效版 v1 仍可跑普通批次。
        during = self.client.post(f"/cases/{case['id']}/runs", headers=self.headers,
                                  json={"parameter": 192})
        self.assertEqual(during.status_code, 202, during.text)
        self.assertEqual(during.json()["version_number"], 1)

        # 坏副本整份退回，不落任何版本。
        bad = self.client.post(f"/cases/{case['id']}/versions", headers=self.headers,
                               json={"payload": {"snapshot": overlap_snapshot()}, "note": "坏副本"})
        self.assertEqual(bad.status_code, 422)
        self.assertEqual([v["number"] for v in
                          self.client.get(f"/cases/{case['id']}/versions",
                                          headers=self.headers).json()], [1, 2])

        trial = self.client.post(f"/cases/{case['id']}/runs", headers=self.headers,
                                 json={"parameter": 192, "version_id": self.version_id(case["id"], 2),
                                       "trial": True})
        self.assertEqual(self.run_next_job(trial.json()["id"]), JobState.DONE)
        run = self.client.get(f"/runs/{trial.json()['id']}", headers=self.headers).json()
        provenance = run["result"]["provenance"]
        self.assertEqual(provenance["origin"], "收页副本")
        self.assertEqual(provenance["version_number"], 2)
        self.assertTrue(provenance["start_fragmented"] > 0)
        start = {d["key"]: d for d in provenance["start_slot_directory"] if d["live"]}
        self.assertEqual(start["GM-071"]["key"], "GM-071")

        versions = self.versions(case["id"])
        self.assertEqual(versions[1]["status"], VersionStatus.RETIRED)
        self.assertEqual(versions[2]["status"], VersionStatus.ACTIVE)

        exported = self.client.get(f"/runs/{run['id']}/export", headers=self.headers)
        self.assertEqual(exported.status_code, 200)
        self.assertIn("lineage", exported.json()["result"])
        self.assertEqual(exported.json()["version_digest"], versions[2]["digest"])

    def test_failed_correction_keeps_old_version(self):
        case = self.create_case()
        first = self.client.post(f"/cases/{case['id']}/runs", headers=self.headers,
                                 json={"parameter": 192, "version_id": self.version_id(case["id"], 1),
                                       "trial": True})
        self.assertEqual(self.run_next_job(first.json()["id"]), JobState.DONE)

        revision = self.client.post(f"/cases/{case['id']}/versions", headers=self.headers,
                                    json={"payload": {"operations": [
                                        {"op": "insert", "key": "X", "note": "更正内容"}]}})
        self.assertEqual(revision.status_code, 202)
        # 页容量小于页头，run 直接失败，触发版本退回。
        trial = self.client.post(f"/cases/{case['id']}/runs", headers=self.headers,
                                 json={"parameter": 8, "version_id": self.version_id(case["id"], 2),
                                       "trial": True})
        self.assertEqual(self.run_next_job(trial.json()["id"]), JobState.FAILED)
        run = self.client.get(f"/runs/{trial.json()['id']}", headers=self.headers).json()
        self.assertTrue(run["failure"])

        statuses = {number: v["status"] for number, v in self.versions(case["id"]).items()}
        self.assertEqual(statuses[1], VersionStatus.ACTIVE)
        self.assertEqual(statuses[2], VersionStatus.REJECTED)

        # 旧版继续接单。
        again = self.client.post(f"/cases/{case['id']}/runs", headers=self.headers,
                                 json={"parameter": 192})
        self.assertEqual(again.status_code, 202)
        self.assertEqual(again.json()["version_number"], 1)

    def test_queued_run_keeps_submitted_version_after_promotion(self):
        case = self.create_case()
        first = self.client.post(f"/cases/{case['id']}/runs", headers=self.headers,
                                 json={"parameter": 192, "version_id": self.version_id(case["id"], 1),
                                       "trial": True})
        self.assertEqual(self.run_next_job(first.json()["id"]), JobState.DONE)

        # 先排一个钉住 v1 的普通批次（不处理）。
        queued = self.client.post(f"/cases/{case['id']}/runs", headers=self.headers,
                                  json={"parameter": 192})
        self.assertEqual(queued.json()["version_id"], self.version_id(case["id"], 1))

        # 再提交 v2 试跑并让它排队；FIFO 下 v1 批次先执行。
        self.client.post(f"/cases/{case['id']}/versions", headers=self.headers,
                         json={"payload": {"operations": [
                             {"op": "insert", "key": "Y", "note": "第二版"}]}})
        trial2 = self.client.post(f"/cases/{case['id']}/runs", headers=self.headers,
                                  json={"parameter": 192, "version_id": self.version_id(case["id"], 2),
                                        "trial": True})

        # 先排空到普通批次，确认它仍用送单时的 v1。
        self.assertEqual(self.run_next_job(queued.json()["id"]), JobState.DONE)
        first_done = self.client.get(f"/runs/{queued.json()['id']}", headers=self.headers).json()
        self.assertEqual(first_done["result"]["provenance"]["version_number"], 1)

        # 再处理试跑，v2 转正。
        self.assertEqual(self.run_next_job(trial2.json()["id"]), JobState.DONE)
        self.assertEqual(self.versions(case["id"])[2]["status"], VersionStatus.ACTIVE)

    def test_parallel_trial_runs_on_same_snapshot_are_independent(self):
        snapshot = make_snapshot()
        case = self.create_case(payload={"snapshot": snapshot, "operations": []})
        first = self.client.post(f"/cases/{case['id']}/runs", headers=self.headers,
                                 json={"parameter": 192, "version_id": self.version_id(case["id"], 1),
                                       "trial": True})
        self.assertEqual(self.run_next_job(first.json()["id"]), JobState.DONE)
        # v1 生效后，用同一副本结构提交两份不同更正并各自试跑。
        r2 = self.client.post(f"/cases/{case['id']}/versions", headers=self.headers,
                              json={"payload": {"snapshot": snapshot, "operations": [
                                  {"op": "insert", "key": "GM-090", "note": "甲批"}]}})
        r3 = self.client.post(f"/cases/{case['id']}/versions", headers=self.headers,
                              json={"payload": {"snapshot": snapshot, "operations": [
                                  {"op": "delete", "key": "GM-071"}]}})
        run2 = self.client.post(f"/cases/{case['id']}/runs", headers=self.headers,
                                json={"parameter": 192, "version_id": r2.json()["id"], "trial": True})
        run3 = self.client.post(f"/cases/{case['id']}/runs", headers=self.headers,
                                json={"parameter": 192, "version_id": r3.json()["id"], "trial": True})
        self.assertEqual(self.run_next_job(run2.json()["id"]), JobState.DONE)
        self.assertEqual(self.run_next_job(run3.json()["id"]), JobState.DONE)
        out2 = self.client.get(f"/runs/{run2.json()['id']}", headers=self.headers).json()
        out3 = self.client.get(f"/runs/{run3.json()['id']}", headers=self.headers).json()
        keys2 = {d["key"] for d in out2["result"]["provenance"]["end_slot_directory"]}
        keys3 = {d["key"] for d in out3["result"]["provenance"]["end_slot_directory"]}
        self.assertIn("GM-090", keys2)
        self.assertNotIn("GM-090", keys3)
        self.assertNotIn("GM-071", keys3)
        self.assertIn("GM-071", keys2)

    def test_duplicate_trial_runs_on_one_version_resolve_without_conflict(self):
        case = self.create_case()
        first = self.client.post(f"/cases/{case['id']}/runs", headers=self.headers,
                                 json={"parameter": 192, "version_id": self.version_id(case["id"], 1),
                                       "trial": True})
        self.assertEqual(self.run_next_job(first.json()["id"]), JobState.DONE)

        # 同一待校正版本 v2 提交两个试跑：一个注定失败（页容量过小），一个正常。
        self.client.post(f"/cases/{case['id']}/versions", headers=self.headers,
                         json={"payload": {"operations": [
                             {"op": "insert", "key": "Z", "note": "更正"}]}})
        v2 = self.version_id(case["id"], 2)
        bad = self.client.post(f"/cases/{case['id']}/runs", headers=self.headers,
                               json={"parameter": 8, "version_id": v2, "trial": True})
        good = self.client.post(f"/cases/{case['id']}/runs", headers=self.headers,
                                json={"parameter": 192, "version_id": v2, "trial": True})
        # 失败的试跑先把版本退回；成功的试跑不应再因状态冲突报错。
        self.assertEqual(self.run_next_job(bad.json()["id"]), JobState.FAILED)
        self.assertEqual(self.run_next_job(good.json()["id"]), JobState.DONE)
        self.assertEqual(self.versions(case["id"])[2]["status"], VersionStatus.REJECTED)
        # 旧生效版始终未受影响。
        self.assertEqual(self.versions(case["id"])[1]["status"], VersionStatus.ACTIVE)


if __name__ == "__main__":
    unittest.main()
