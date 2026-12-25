# -*- coding: utf-8 -*-
"""S432：SAP 自控长期记忆存储层 sap_mem（去 mem0/faiss 化第一阶段）。

设计要旨（2026-12-25 审计定案）：
- 单一 SQLite（WAL）即唯一真相：memories / vec / audit 同库同事务——
  pkl/faiss/history.db 三处分居导致的失同步事故类（S133/S431）在结构上
  消失；审计表把 mem0 的 ~/.mem0/history.db「公共地界」收编进 SAP 数据目录。
- numpy 常驻矩阵暴力召回：8K 量级 <5ms，不需要 ANN（n>5万再议）；
  metric 默认 l2，与现网 mem0 IndexFlatL2 语义一致，影子对比才有意义。
- embed-model 指纹入 meta：换货即拒写（防 S431 预检防的那种「端点换模型」）。
- 五方法门面（add/get_all/update/delete/search）对齐 mem0 返回形状，
  routers/transfer/前端零改动。

阶段 1 只做影子：env SAP_SHADOW_MEM=1 时经 wire() 包住 mem0 实例方法，
把 add/update/delete 的结果镜像进来、把 search 的 id 序差异记 JSONL。
影子永远不许弄坏主路（一切异常吞掉记日志）。
"""
import hashlib
import json
import logging
import os
import sqlite3
import threading
import time
import uuid as _uuid
from datetime import datetime, timezone

import numpy as np

SCHEMA_VERSION = 1
_ENV_SHADOW = "SAP_SHADOW_MEM"


def shadow_enabled() -> bool:
    return os.environ.get(_ENV_SHADOW, "") == "1"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _norm_iso(ts) -> str:
    """把任意来源的时间值统一成 ISO 串（mem0 镜像传 ISO；naive 串照抄）。"""
    if not ts:
        return _now_iso()
    s = str(ts).strip()
    return s or _now_iso()


class SapMem:
    """单卡一库。写路径全部单事务（text+vec+audit 原子落）；读走 WAL。"""

    def __init__(self, db_path: str, embed_fn, model_tag: str, metric: str = "l2"):
        self.db_path = db_path
        self._embed = embed_fn
        self.model_tag = model_tag
        self.metric = metric
        self._lock = threading.RLock()
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False, isolation_level=None)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._init_schema()
        self._cache = None  # (ids list, M float32 n×d, sq float64 n)
        row = self._conn.execute(
            "SELECT value FROM meta WHERE key='query_instruct'").fetchone()
        self.query_instruct = str(row[0]) if row else ""

    def _init_schema(self):
        with self._lock:
            c = self._conn
            c.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE IF NOT EXISTS memories(
                  id TEXT PRIMARY KEY, text TEXT NOT NULL, hash TEXT,
                  created_at TEXT, updated_at TEXT, timetamp TEXT,
                  kind TEXT DEFAULT 'text', enabled INTEGER DEFAULT 1);
                CREATE TABLE IF NOT EXISTS vec(
                  mid TEXT PRIMARY KEY REFERENCES memories(id),
                  blob BLOB, dims INTEGER);
                CREATE TABLE IF NOT EXISTS audit(
                  seq INTEGER PRIMARY KEY AUTOINCREMENT,
                  mid TEXT, event TEXT, old_text TEXT, new_text TEXT,
                  source TEXT, at TEXT);
                """
            )
            have = dict(c.execute("SELECT key, value FROM meta").fetchall())
            if "embed_model" in have:
                if have["embed_model"] != self.model_tag:
                    raise ValueError(
                        f"sap_mem 嵌入指纹不符：库={have['embed_model']!r} 现配置="
                        f"{self.model_tag!r}——换模型必须走全量重建脚本")
            else:
                c.executemany("INSERT INTO meta VALUES(?,?)", [
                    ("embed_model", self.model_tag), ("metric", self.metric),
                    ("schema_version", str(SCHEMA_VERSION)),
                ])
            c.commit()

    # ---------- 写 ----------

    def add_raw(self, text: str, mid: str = "", created_at: str = "",
                timetamp: str = "", source: str = "api") -> str:
        text = str(text or "").strip()
        if not text:
            raise ValueError("add_raw: 空文本")
        mid = mid or str(_uuid.uuid4())
        vec = self._embed([text])[0]
        blob = np.asarray(vec, dtype="float32").tobytes()
        now = _now_iso()
        with self._lock:
            try:
                self._conn.execute("BEGIN")
                self._conn.execute(
                    "INSERT INTO memories(id,text,hash,created_at,updated_at,timetamp) "
                    "VALUES(?,?,?,?,?,?)",
                    (mid, text, hashlib.sha256(text.encode("utf-8")).hexdigest(),
                     _norm_iso(created_at), now, str(timetamp or "")))
                self._conn.execute("INSERT INTO vec(mid,blob,dims) VALUES(?,?,?)",
                                   (mid, blob, int(len(vec))))
                self._conn.execute(
                    "INSERT INTO audit(mid,event,new_text,source,at) VALUES(?,?,?,?,?)",
                    (mid, "ADD", text, source, now))
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        self._cache = None
        return mid

    def import_raw(self, text: str, vec, mid: str = "", created_at: str = "",
                   updated_at: str = "", timetamp: str = "",
                   source: str = "import") -> str:
        """S432 迁移专用：外部算好的向量直接入库（同 hash 已存在则跳过）。

        批量导入请自管事务（外层 BEGIN/COMMIT）；单条调用自带事务。
        """
        text = str(text or "").strip()
        if not text:
            return ""
        h = hashlib.sha256(text.encode("utf-8")).hexdigest()
        if self._conn.execute("SELECT 1 FROM memories WHERE hash=?", (h,)).fetchone():
            return ""
        mid = str(mid or _uuid.uuid4())
        vec = np.asarray(vec, dtype="float32")
        now = _now_iso()
        with self._lock:
            own = not self._conn.in_transaction
            try:
                if own:
                    self._conn.execute("BEGIN")
                self._conn.execute(
                    "INSERT INTO memories(id,text,hash,created_at,updated_at,timetamp) "
                    "VALUES(?,?,?,?,?,?)",
                    (mid, text, h, _norm_iso(created_at) or now,
                     _norm_iso(updated_at) or _norm_iso(created_at) or now,
                     str(timetamp or "")))
                self._conn.execute("INSERT INTO vec(mid,blob,dims) VALUES(?,?,?)",
                                   (mid, vec.tobytes(), int(vec.shape[0])))
                self._conn.execute(
                    "INSERT INTO audit(mid,event,new_text,source,at) VALUES(?,?,?,?,?)",
                    (mid, "ADD", text, source, now))
                if own:
                    self._conn.commit()
            except Exception:
                if own:
                    self._conn.rollback()
                raise
        self._cache = None
        return mid

    def apply_ops(self, ops: list, source: str = "extract") -> dict:
        """S432 提取管线入口：一轮 ADD/UPDATE/DELETE 批量单事务落库。

        op = {"op":"ADD","text":t} | {"op":"UPDATE","id":i,"text":t}
             | {"op":"DELETE","id":i}。坏 op（缺字段/库中无此 id）跳过并
        计数，不拖垮整轮。返回 {"applied": n, "skipped": [(op, 原因), ...]}。
        """
        ops = [o for o in (ops or []) if isinstance(o, dict)]
        texts = [t for t in (str(o.get("text") or "").strip() for o in ops
                             if str(o.get("op") or "").upper() in ("ADD", "UPDATE")) if t]
        vecs = self._embed(texts) if texts else []
        now = _now_iso()
        applied, skipped, vi = 0, [], 0
        with self._lock:
            try:
                self._conn.execute("BEGIN")
                for o in ops:
                    kind = str(o.get("op") or "").upper()
                    mid = str(o.get("id") or "")
                    text = str(o.get("text") or "").strip()
                    if kind == "ADD" and text:
                        new_id = str(o.get("id") or "") or str(_uuid.uuid4())
                        v = vecs[vi]
                        vi += 1
                        self._conn.execute(
                            "INSERT OR REPLACE INTO memories"
                            "(id,text,hash,created_at,updated_at,timetamp) "
                            "VALUES(?,?,?,?,?,?)",
                            (new_id, text,
                             hashlib.sha256(text.encode("utf-8")).hexdigest(),
                             now, now, str(o.get("timetamp") or "")))
                        self._conn.execute(
                            "INSERT OR REPLACE INTO vec(mid,blob,dims) VALUES(?,?,?)",
                            (new_id, np.asarray(v, dtype="float32").tobytes(),
                             int(len(v))))
                        self._conn.execute(
                            "INSERT INTO audit(mid,event,new_text,source,at) "
                            "VALUES(?,?,?,?,?)", (new_id, "ADD", text, source, now))
                        applied += 1
                    elif kind == "UPDATE" and mid and text:
                        old = self._conn.execute(
                            "SELECT text FROM memories WHERE id=?", (mid,)).fetchone()
                        if old is None:
                            skipped.append((o, "no-such-id"))
                            continue
                        v = vecs[vi]
                        vi += 1
                        self._conn.execute(
                            "UPDATE memories SET text=?, hash=?, updated_at=? WHERE id=?",
                            (text, hashlib.sha256(text.encode("utf-8")).hexdigest(), now, mid))
                        self._conn.execute(
                            "INSERT OR REPLACE INTO vec(mid,blob,dims) VALUES(?,?,?)",
                            (mid, np.asarray(v, dtype="float32").tobytes(), int(len(v))))
                        self._conn.execute(
                            "INSERT INTO audit(mid,event,old_text,new_text,source,at) "
                            "VALUES(?,?,?,?,?,?)", (mid, "UPDATE", old[0], text, source, now))
                        applied += 1
                    elif kind == "DELETE" and mid:
                        old = self._conn.execute(
                            "SELECT text FROM memories WHERE id=?", (mid,)).fetchone()
                        if old is None:
                            skipped.append((o, "no-such-id"))
                            continue
                        self._conn.execute("DELETE FROM vec WHERE mid=?", (mid,))
                        self._conn.execute("DELETE FROM memories WHERE id=?", (mid,))
                        self._conn.execute(
                            "INSERT INTO audit(mid,event,old_text,source,at) "
                            "VALUES(?,?,?,?,?)", (mid, "DELETE", old[0], source, now))
                        applied += 1
                    else:
                        skipped.append((o, "bad-op"))
                        if kind in ("ADD", "UPDATE") and text:
                            vi += 1  # 预嵌的向量作废但不串位
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        self._cache = None
        return {"applied": applied, "skipped": skipped}

    def apply_mem0_results(self, res, metadata: dict | None = None) -> int:
        """镜像 mem0 add() 返回的 results：ADD 入库 / UPDATE 改文 / DELETE 删。"""
        items = res.get("results") if isinstance(res, dict) else res
        if not isinstance(items, list):
            return 0
        n = 0
        tt = (metadata or {}).get("timetamp", "")
        for it in items:
            if not isinstance(it, dict):
                continue
            ev = str(it.get("event") or "").upper()
            mid = str(it.get("id") or "")
            if not mid or ev == "NONE":
                continue
            if ev == "ADD":
                try:
                    self.add_raw(str(it.get("memory") or ""), mid=mid,
                                 timetamp=tt, source="mirror")
                    n += 1
                except sqlite3.IntegrityError:
                    self.update(mid, str(it.get("memory") or ""), source="mirror")
                    n += 1
            elif ev == "UPDATE":
                if self.update(mid, str(it.get("memory") or ""), source="mirror"):
                    n += 1
            elif ev == "DELETE":
                if self.delete(mid, source="mirror"):
                    n += 1
        return n

    def update(self, mid: str, text: str, source: str = "api") -> bool:
        text = str(text or "").strip()
        if not mid or not text:
            return False
        vec = self._embed([text])[0]
        blob = np.asarray(vec, dtype="float32").tobytes()
        now = _now_iso()
        with self._lock:
            row = self._conn.execute("SELECT text FROM memories WHERE id=?", (mid,)).fetchone()
            if row is None:
                return False
            try:
                self._conn.execute("BEGIN")
                self._conn.execute(
                    "UPDATE memories SET text=?, hash=?, updated_at=? WHERE id=?",
                    (text, hashlib.sha256(text.encode("utf-8")).hexdigest(), now, mid))
                self._conn.execute(
                    "INSERT OR REPLACE INTO vec(mid,blob,dims) VALUES(?,?,?)",
                    (mid, blob, int(len(vec))))
                self._conn.execute(
                    "INSERT INTO audit(mid,event,old_text,new_text,source,at) "
                    "VALUES(?,?,?,?,?,?)", (mid, "UPDATE", row[0], text, source, now))
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        self._cache = None
        return True

    def delete(self, mid: str, source: str = "api") -> bool:
        if not mid:
            return False
        now = _now_iso()
        with self._lock:
            row = self._conn.execute("SELECT text FROM memories WHERE id=?", (mid,)).fetchone()
            if row is None:
                return False
            try:
                self._conn.execute("BEGIN")
                self._conn.execute("DELETE FROM vec WHERE mid=?", (mid,))
                self._conn.execute("DELETE FROM memories WHERE id=?", (mid,))
                self._conn.execute(
                    "INSERT INTO audit(mid,event,old_text,source,at) VALUES(?,?,?,?,?)",
                    (mid, "DELETE", row[0], source, now))
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        self._cache = None
        return True

    # ---------- 读 ----------

    def _rows(self, limit: int):
        return self._conn.execute(
            "SELECT id,text,hash,created_at,updated_at FROM memories "
            "WHERE enabled=1 ORDER BY created_at LIMIT ?", (int(limit),)).fetchall()

    def get_all(self, user_id: str = "", limit: int = 10000) -> dict:
        with self._lock:
            rows = self._rows(limit)
        return {"results": [{"id": r[0], "memory": r[1], "hash": r[2],
                             "created_at": r[3], "updated_at": r[4]} for r in rows]}

    def _matrix(self):
        if self._cache is not None:
            return self._cache
        with self._lock:
            rows = self._conn.execute(
                "SELECT m.id, v.blob FROM memories m JOIN vec v ON v.mid=m.id "
                "WHERE m.enabled=1").fetchall()
        if not rows:
            self._cache = ([], None, None)
            return self._cache
        ids = [r[0] for r in rows]
        d = len(rows[0][1]) // 4
        M = np.frombuffer(b"".join(r[1] for r in rows), dtype="<f4").reshape(len(rows), d)
        sq = np.einsum("ij,ij->i", M, M).astype("float64")
        self._cache = (ids, np.ascontiguousarray(M, dtype=np.float32), sq)
        return self._cache

    def search(self, query: str, user_id: str = "", limit: int = 10) -> dict:
        ids, M, sq = self._matrix()
        if M is None:
            return {"results": []}
        qt = str(query or "")
        if self.query_instruct:
            qt = self.query_instruct + qt
        q = np.asarray(self._embed([qt])[0], dtype="float32")
        if q.shape[0] != M.shape[1]:
            raise ValueError(f"sap_mem 维度不符：查询 {q.shape[0]} vs 库 {M.shape[1]}")
        dist2 = sq + float(q @ q) - 2.0 * (M @ q)
        k = max(1, min(int(limit), len(ids)))
        top = np.argpartition(dist2, k - 1)[:k]
        top = top[np.argsort(dist2[top])]
        with self._lock:
            ph = ",".join("?" * len(top))
            got = {r[0]: r for r in self._conn.execute(
                f"SELECT id,text,created_at FROM memories WHERE id IN ({ph})",
                tuple(str(ids[i]) for i in top)).fetchall()}
        out = []
        for i in top:
            r = got.get(str(ids[i]))
            if r is None:
                continue
            out.append({"id": r[0], "memory": r[1], "created_at": r[2],
                        "score": float(np.sqrt(max(dist2[i], 0.0)))})
        return {"results": out}

    def set_query_instruct(self, text: str):
        """查询侧指令策略（非对称 MRL 用法：只包 query 不包语料）。"""
        with self._lock:
            self._conn.execute("INSERT OR REPLACE INTO meta VALUES('query_instruct', ?)",
                               (str(text or ""),))
            self._conn.commit()
        self.query_instruct = str(text or "")

    def count(self) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0])

    def audit_rows(self, limit: int = 50):
        with self._lock:
            return self._conn.execute(
                "SELECT mid,event,old_text,new_text,source,at FROM audit "
                "ORDER BY seq DESC LIMIT ?", (int(limit),)).fetchall()

    def close(self):
        with self._lock:
            try:
                self._conn.close()
            except Exception:
                pass


# ---------- 真实嵌入工厂 + 实例缓存 ----------

_instances: dict = {}
_inst_lock = threading.Lock()


_AUTH_MODE: dict = {}  # base_url -> "xkey" | "bearer"（401 自动协商，进程内记住）


def _auth_hook(key: str, mode: str):
    def hook(request):
        if mode == "xkey":
            # 本地端点实测：无效 Bearer 头本身即触发 401，必须摘除
            # （2026-12-25）；经典 OpenAI 端点走 bearer 模式不受影响。
            request.headers.pop("Authorization", None)
            request.headers["x-api-key"] = key
    return hook


def openai_client(base_url: str, api_key: str, timeout: float = 60):
    """x-api-key 优先的 OpenAI 客户端；AuthenticationError 即降级 Bearer 重试。"""
    import httpx
    from openai import OpenAI
    key = api_key or "x"
    mode = _AUTH_MODE.get(base_url, "xkey")
    return OpenAI(base_url=base_url, api_key=key, timeout=timeout,
                  http_client=httpx.Client(event_hooks={"request": [_auth_hook(key, mode)]}))


def call_with_auth_fallback(base_url: str, api_key: str, do_call, timeout: float = 60):
    from openai import AuthenticationError
    try:
        return do_call(openai_client(base_url, api_key, timeout))
    except AuthenticationError:
        if _AUTH_MODE.get(base_url, "xkey") == "xkey":
            _AUTH_MODE[base_url] = "bearer"
            return do_call(openai_client(base_url, api_key, timeout))
        raise


def openai_embed_fn(model: str, base_url: str, api_key: str):
    def fn(texts):
        # S432：同步 LLM 出口按 T-5 语义登记在飞量（enter/leave 纯计数器，
        # 重入安全）——与 @llm_gate.gated/gate() 同效，wait_chat_idle 可感知。
        from py import llm_gate
        llm_gate.enter()
        try:
            resp = call_with_auth_fallback(
                base_url, api_key,
                lambda c: c.embeddings.create(model=model, input=list(texts)))
        finally:
            llm_gate.leave()
        return [np.asarray(item.embedding, dtype="float32") for item in resp.data]

    return fn


def get_sapmem(memory_id: str, card: dict, settings: dict | None = None) -> SapMem:
    from py.get_setting import MEMORY_CACHE_DIR
    key = (memory_id, card.get("model"), card.get("base_url"))
    with _inst_lock:
        hit = _instances.get(key)
        if hit is not None:
            return hit
        sm = SapMem(
            os.path.join(MEMORY_CACHE_DIR, memory_id, "sapmem.db"),
            openai_embed_fn(card.get("model"), card.get("base_url"), card.get("api_key")),
            model_tag=f"{card.get('model')}@{card.get('base_url')}")
        _instances[key] = sm
        return sm


def drop_sapmem(memory_id: str):
    with _inst_lock:
        for k in [k for k in _instances if k[0] == memory_id]:
            inst = _instances.pop(k)
            try:
                inst.close()
            except Exception:
                pass


# ---------- 主路门面（settings.memorySettings.backend == "sap_mem" 时） ----------


class SapMemFacade:
    """mem0 兼容门面：现有调用方（两引擎/CRUD/transfer/stream_prep）零改动。

    仅实现 SAP 实际用到的 5 个方法；infer=True 时走 sap_extract 自研提取
    管线（两阶段 LLM），infer=False 原文入库。返回形状对齐 mem0 消费现场。
    """

    def __init__(self, sm: SapMem, card: dict, settings: dict | None = None):
        self.sm = sm
        self.card = card
        self.settings = settings or {}

    def add(self, messages, *, user_id: str = "", metadata: dict | None = None,
            infer: bool = True, **kw) -> dict:
        if infer:
            from py.sap_extract import default_llm_fn, run_round
            user, reply = "", ""
            for m in messages or []:
                if not isinstance(m, dict):
                    continue
                if m.get("role") == "user":
                    user = str(m.get("content") or "")
                elif m.get("role") == "assistant":
                    reply = str(m.get("content") or "")
            r = run_round(self.sm, user, reply, llm_fn=default_llm_fn(self.settings))
            return {"results": [], **r}
        text = messages if isinstance(messages, str) else str(
            (messages or [{}])[0].get("content") or "")
        mid = self.sm.add_raw(text, timetamp=(metadata or {}).get("timetamp", ""),
                              source="api")
        return {"results": [{"id": mid, "memory": text, "event": "ADD"}]}

    def get_all(self, *, user_id: str = "", limit: int = 10000) -> dict:
        return self.sm.get_all(user_id=user_id, limit=limit)

    def update(self, memory_id: str = "", data: str = "", **kw) -> dict:
        ok = self.sm.update(str(memory_id), str(data))
        return {"results": [{"id": memory_id, "event": "UPDATE" if ok else "NONE"}]}

    def delete(self, memory_id: str = "", **kw) -> dict:
        ok = self.sm.delete(str(memory_id))
        return {"message": "deleted" if ok else "not-found"}

    def search(self, query: str, *, user_id: str = "", limit: int = 10, **kw) -> dict:
        return self.sm.search(query, limit=limit)


# ---------- mem0 实例影子接线（llm_gate 构建时调用） ----------


def wire(m0, memory_id: str, card: dict, settings: dict | None = None):
    """包 mem0 实例 add/update/delete/search：镜像写 + 对比读。

    每次调用时检查 env——实例缓存期间开关可热切换；任何影子异常只记日志，
    绝不影响 mem0 主路。
    """
    orig_add, orig_update = m0.add, m0.update
    orig_delete, orig_search = m0.delete, m0.search
    tag = f"[SapShadow {memory_id[:8]}]"

    def _sm():
        try:
            return get_sapmem(memory_id, card, settings)
        except Exception as e:  # noqa: BLE001
            logging.getLogger("app").warning(f"{tag} 影子库构建失败: {e}")
            return None

    def add(*a, **kw):
        res = orig_add(*a, **kw)
        if shadow_enabled():
            try:
                sm = _sm()
                if sm is not None:
                    kw_meta = kw.get("metadata") if isinstance(kw.get("metadata"), dict) else {}
                    n = sm.apply_mem0_results(res, metadata=kw_meta)
                    if n:
                        logging.getLogger("app").info(f"{tag} 镜像 add {n} 事件")
            except Exception as e:  # noqa: BLE001
                logging.getLogger("app").warning(f"{tag} 镜像 add 失败: {e}")
        return res

    def update(memory_id=None, data=None, **kw):  # noqa: ANN001
        res = orig_update(memory_id=memory_id, data=data, **kw)
        if shadow_enabled() and memory_id and data:
            try:
                sm = _sm()
                if sm is not None and not sm.update(str(memory_id), str(data), source="mirror"):
                    logging.getLogger("app").info(f"{tag} update 镜像未命中(库里无此 id): {memory_id}")
            except Exception as e:  # noqa: BLE001
                logging.getLogger("app").warning(f"{tag} 镜像 update 失败: {e}")
        return res

    def delete(memory_id=None, **kw):  # noqa: ANN001
        res = orig_delete(memory_id=memory_id, **kw)
        if shadow_enabled() and memory_id:
            try:
                sm = _sm()
                if sm is not None:
                    sm.delete(str(memory_id), source="mirror")
            except Exception as e:  # noqa: BLE001
                logging.getLogger("app").warning(f"{tag} 镜像 delete 失败: {e}")
        return res

    def search(query, **kw):
        res = orig_search(query, **kw)
        if shadow_enabled():
            try:
                sm = _sm()
                if sm is not None:
                    _diff_search(tag, sm, query, kw, res)
            except Exception as e:  # noqa: BLE001
                logging.getLogger("app").warning(f"{tag} 影子 search 失败: {e}")
        return res

    m0.add, m0.update, m0.delete, m0.search = add, update, delete, search
    return m0


def _diff_search(tag: str, sm: SapMem, query, kw: dict, res) -> None:
    def _ids(obj):
        items = obj.get("results") if isinstance(obj, dict) else obj
        return [str(it.get("id")) for it in items if isinstance(it, dict)]

    sap = sm.search(query, limit=int(kw.get("limit") or 10))
    a, b = _ids(res), _ids(sap)
    if a == b:
        return
    rec = {"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "query": str(query)[:120],
           "mem0": a, "sap": b}
    try:
        with open(sm.db_path.replace("sapmem.db", "shadow_diff.jsonl"), "a",
                  encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass
    logging.getLogger("app").info(f"{tag} 召回差异 mem0={len(a)} sap={len(b)}（详情 shadow_diff.jsonl）")
