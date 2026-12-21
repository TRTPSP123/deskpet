"""SQLite 数据库层：连接管理、schema 初始化（含 FTS5）、WAL 模式。

设计要点（对应文档第 5 节）：
- 启用 PRAGMA journal_mode=WAL；
- 时间统一为 Unix 毫秒（INTEGER）；
- messages 用 TEXT 主键 + 唯一索引 (session_id, seq) + 唯一索引 (client_msg_id)；
- FTS5 采用独立虚拟表 + jieba 预分词（写 search_text），解决中文 1~2 字短查询失效。
"""
from __future__ import annotations
from .core.safe import log_exc as _log_exc  # 静默异常留痕

import sqlite3
import threading
import weakref
from pathlib import Path

from .config import config

# 每线程一条连接（2026-11-22 修 sqlite3.InterfaceError）。
# 原来是"全局单连接 + check_same_thread=False"，被 FastAPI 线程池里多个请求同时用，
# 一边 fetchall 一边再 execute 就会 `bad parameter or other API misuse`。
# 现在按线程各开一条，schema 初始化只做一次；WAL 下多读单写 + busy_timeout 足够。
# 2026-12-21 K627：AnyIO 工作线程空闲 10 秒就退出，线程退出时它开过的连接必须跟着关。
# 旧实现 `_all_conns` / `_root_conns` 强引用所有连接，线程没了连接还活着，轮询越久
# 句柄和内存越涨。改成线程本地 `_ConnHolder` + 全局只存弱引用，线程退出自动 close。
_lock = threading.RLock()
_inited = False
_inited_paths: set[str] = set()   # K537：按库路径记录已建表，角色库无需靠全局复位重新初始化
_gen = 0                 # 2.1.23：close_conn 后递增；别的线程下次取连接发现代数变了会重开

# 全局根库（多角色 K517）：API Key / 模型默认 / 搜索 / 总管等全局设置固定存在
# 程序最初打开的那个库里；角色切换只换「当前角色库」，不能把这些全局设置也搬走。
# 根库路径在第一次需要时锁定，之后不再跟随 config.db_path 变化（除非显式 rebase）。
_root_path: Path | None = None
_root_gen = 0
_holder_local = threading.local()
_holder_refs: dict[int, weakref.ReferenceType] = {}


class _ConnHolder:
    """一个线程当前持有的全部 SQLite 连接。

    线程本地只留一个 holder；全局 `_holder_refs` 只存它的弱引用：
    - 线程活着：`close_conn()` / `set_root_db_path()` 能顺着弱引用找到它并关连接；
    - 线程退出：thread-local 释放 → holder 引用归零 → `__del__` 自动关掉所有连接。
    """

    __slots__ = ("role", "role_gen", "root", "root_gen", "__weakref__")

    def __init__(self) -> None:
        self.role: dict[str, sqlite3.Connection] = {}
        self.role_gen = -1
        self.root: sqlite3.Connection | None = None
        self.root_gen = -1

    def close_role(self) -> None:
        conns = list(self.role.values())
        self.role.clear()
        for c in conns:
            try:
                c.close()
            except Exception:
                pass

    def close_root(self) -> None:
        c, self.root = self.root, None
        if c is not None:
            try:
                c.close()
            except Exception:
                pass

    def close_all(self) -> None:
        self.close_role()
        self.close_root()

    def __del__(self) -> None:
        try:
            self.close_all()
        except Exception:
            pass


def _drop_holder_ref(key: int, ref) -> None:
    try:
        with _lock:
            if _holder_refs.get(key) is ref:
                _holder_refs.pop(key, None)
    except Exception:
        pass


def _holder() -> _ConnHolder:
    h = getattr(_holder_local, "holder", None)
    if h is None:
        h = _ConnHolder()
        _holder_local.holder = h
        with _lock:
            key = id(h)
            _holder_refs[key] = weakref.ref(
                h, lambda ref, k=key: _drop_holder_ref(k, ref)
            )
    return h


def _live_holder_count() -> int:
    """当前仍存活的线程连接持有者数量（测试/排查用）。"""
    with _lock:
        dead = [k for k, ref in _holder_refs.items() if ref() is None]
        for k in dead:
            _holder_refs.pop(k, None)
        return len(_holder_refs)


def root_db_path() -> Path:
    """全局根库路径（首次调用时锁定为当前 config.db_path）。"""
    global _root_path
    with _lock:
        if _root_path is None:
            _root_path = Path(config.db_path).resolve()
        return _root_path


def set_root_db_path(path) -> None:
    """数据整体搬家后重定根库路径；普通角色切换不会调用。"""
    global _root_path, _root_gen
    newp = Path(path).resolve()
    with _lock:
        if _root_path is not None and newp == _root_path:
            return
        _root_gen += 1
        _root_path = newp
        for ref in list(_holder_refs.values()):
            h = ref()
            if h is not None:
                h.close_root()
                h.root_gen = -1


def get_root_conn() -> sqlite3.Connection:
    """全局根库连接（每线程一条，与当前角色库连接互不干扰）。"""
    global _root_path
    with _lock:
        if _root_path is None:
            _root_path = Path(config.db_path).resolve()
        h = _holder()
        conn = h.root
        if conn is not None and h.root_gen != _root_gen:
            h.close_root()
            conn = None
        if conn is None:
            _root_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(_root_path), check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute("PRAGMA busy_timeout=5000;")
            h.root = conn
            h.root_gen = _root_gen
            try:
                has = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='settings'"
                ).fetchone()
                if not has:
                    _init_schema(conn)
            except Exception:
                pass
        return conn


def init_db_file(path) -> Path:
    """在任意路径初始化一份新库（新宠物角色的独立库），不切换当前连接。"""
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=5000;")
        _init_schema(conn)
    finally:
        try:
            conn.close()
        except Exception:
            pass
    return p


def _new_conn(data_dir=None, db_path=None) -> sqlite3.Connection:
    data_dir = Path(data_dir if data_dir is not None else config.data_dir)
    db_path = Path(db_path if db_path is not None else config.db_path)
    data_dir.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA busy_timeout=5000;")   # 撞上写锁就等 5 秒，别立刻抛
    return conn


def current_paths() -> tuple[Path, Path]:
    """当前线程该连哪个库（K537）：群聊线程可临时处于某个角色上下文，不污染别线程。"""
    try:
        from .core import characters as _chars
        p = _chars.context_paths()
        return Path(p["data_dir"]), Path(p["db_path"])
    except Exception:
        return Path(config.data_dir), Path(config.db_path)


def get_conn() -> sqlite3.Connection:
    """获取本线程当前角色上下文的连接（按库路径分桶，线程互不干扰）。

    K537：原来群聊用全局切 config.data_dir/db_path + close_conn 所有连接的办法，
    群聊等模型回复期间别的线程会读到群聊角色的库（串库）。现在角色上下文是线程本地的，
    每个线程按「当前上下文对应的库路径」各开各的连接；普通线程始终连当前出场角色。
    """
    global _inited
    data_dir, db_path = current_paths()
    key = str(db_path.resolve())
    h = _holder()
    if h.role_gen != _gen:
        # close_conn 已经关过这批连接；这里再收一次尾，防止手工改代数时有残留
        h.close_role()
        h.role_gen = _gen
    conn = h.role.get(key)
    if conn is None:
        with _lock:
            if not _inited:
                # 兼容旧测试手工 db._inited=False：要求当前库重新建表/迁移
                _inited_paths.clear()
            conn = _new_conn(data_dir, db_path)
            h.role[key] = conn
            if key not in _inited_paths:
                try:
                    _init_schema(conn)
                    _inited_paths.add(key)
                    _inited = True
                except Exception:
                    h.role.pop(key, None)
                    try:
                        conn.close()
                    except Exception:
                        pass
                    raise
    return conn


def _migrate_constraints(conn: sqlite3.Connection) -> None:
    """老库补列（幂等）。表结构升级不靠"重装"——用户的数据不能因为改结构就丢。"""
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(constraints)").fetchall()}
        for col in ("user_id", "pet_id"):
            if cols and col not in cols:
                conn.execute(f"ALTER TABLE constraints ADD COLUMN {col} TEXT DEFAULT ''")
        conn.commit()
    except Exception as _exc:  # 留痕，不再静默
        _log_exc('db.py.L46', _exc)


def close_conn() -> None:
    """关掉本进程打开的数据库连接（2.1.23 修：原来引用不存在的全局 `_conn`，退出必抛 NameError）。

    切换数据目录（设置页搬家）或正常退出都会走到这里：
    - 所有线程开过的连接一起关，别的线程下次 get_conn() 发现代数变了会自动重开；
    - `_inited` 复位，重开后会在新库上重新跑建表/迁移（幂等）。
    """
    global _gen, _inited
    with _lock:
        _gen += 1
        _inited = False
        _inited_paths.clear()
        for ref in list(_holder_refs.values()):
            h = ref()
            if h is not None:
                h.close_role()
                h.role_gen = _gen


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------

_SCHEMA = """
-- 5.1 会话与消息
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY,
  created_at INTEGER NOT NULL,
  last_active_at INTEGER NOT NULL,
  persona_id TEXT NOT NULL DEFAULT 'default',
  relationship_stage TEXT NOT NULL DEFAULT 'stranger',
  status TEXT NOT NULL DEFAULT 'active'
);

CREATE TABLE IF NOT EXISTS messages (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  seq INTEGER NOT NULL,
  role TEXT NOT NULL,
  content TEXT NOT NULL,
  content_type TEXT NOT NULL DEFAULT 'text',
  input_mode TEXT DEFAULT 'text',
  client_msg_id TEXT,
  client_id TEXT,
  client_ts INTEGER,
  time INTEGER NOT NULL,
  topic TEXT,
  domain TEXT,
  emotion TEXT,
  source TEXT DEFAULT '',   -- 本条回复用到的外部资料（web:豆瓣 / web:微博 / web:微信读书 / ''）
  origin TEXT DEFAULT 'self',   -- self=本人发的；peer=别人借这台机器发的（2026-11-19）
  context_tag TEXT DEFAULT 'fact',
  bracket TEXT DEFAULT '',   -- 气泡上方状态栏（不进正文，不朗读）
  attachments TEXT DEFAULT '', -- K314：用户消息附件 JSON（[{name,path,size}]）
  status TEXT NOT NULL DEFAULT 'normal',
  FOREIGN KEY(session_id) REFERENCES sessions(id)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_session_seq ON messages(session_id, seq);
CREATE UNIQUE INDEX IF NOT EXISTS idx_messages_client ON messages(client_msg_id) WHERE client_msg_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS message_seq (
  session_id TEXT PRIMARY KEY,
  next_seq INTEGER NOT NULL DEFAULT 1
);

-- 5.2 记忆层
CREATE TABLE IF NOT EXISTS summaries (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  from_seq INTEGER NOT NULL,
  to_seq INTEGER NOT NULL,
  summary TEXT NOT NULL,
  source_ids TEXT,
  status TEXT DEFAULT 'active',
  zone TEXT DEFAULT 'hot',
  created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS episodes (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  who TEXT,
  when_time INTEGER,
  what TEXT NOT NULL,
  result TEXT,
  unfinished INTEGER DEFAULT 0,
  source_ids TEXT,
  salience REAL DEFAULT 0.5,
  confidence REAL DEFAULT 0.5,
  version INTEGER DEFAULT 1,
  valid_until INTEGER,
  superseded_by TEXT,
  status TEXT DEFAULT 'active',
  zone TEXT DEFAULT 'hot',
  tag TEXT DEFAULT '',           -- 一级受控标签（工作/家庭/身体/读书…），时间只做排序键
  extraction_strength REAL DEFAULT 1.0,
  last_accessed_at INTEGER,
  facets TEXT DEFAULT '',       -- 五组 facet 的 JSON
  created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS profile_cards (
  id TEXT PRIMARY KEY,
  type TEXT NOT NULL,
  key TEXT NOT NULL,
  value TEXT NOT NULL,
  source_ids TEXT,
  confidence REAL DEFAULT 0.5,
  status TEXT DEFAULT 'active',
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);

-- 用户画像事实卡（2026-11-19，V1 设计）：跨会话单用户空间。
-- 与 profile_cards（只存领域频次）分开，专存"用户是谁"的具体事实。
-- 同一 category+facet 只留一条 active；新值写入时旧的转 superseded，历史留痕。
CREATE TABLE IF NOT EXISTS user_profile (
  id TEXT PRIMARY KEY,
  category TEXT NOT NULL,          -- 一级大标签：A1 身份 / B1 家庭 / D1 兴趣...
  facet TEXT NOT NULL,             -- 二级小标签：称呼 / 子女 / 爱好...
  value TEXT NOT NULL,             -- 归一化后的值
  detail_level INTEGER DEFAULT 1,  -- 1存在 2事实 3细节
  confidence REAL DEFAULT 0.5,     -- 用户明说=0.9，推断=0.5
  source_text TEXT DEFAULT '',     -- 用户原话
  source_seq INTEGER,
  status TEXT DEFAULT 'active',    -- active/superseded
  sensitivity TEXT DEFAULT 'normal',  -- normal/private：私密项将来可单独删而不动人格（2026-11-26）
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_user_profile_active ON user_profile(category, facet, status);

CREATE TABLE IF NOT EXISTS user_lexicon (
  id TEXT PRIMARY KEY,
  term TEXT NOT NULL,
  meaning TEXT NOT NULL,
  source_ids TEXT,
  input_mode TEXT,
  confidence REAL DEFAULT 0.5,
  occurrences INTEGER DEFAULT 1,
  status TEXT DEFAULT 'candidate',
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS intent_corrections (
  id TEXT PRIMARY KEY,
  user_phrase TEXT NOT NULL,
  misunderstood_as TEXT,
  corrected_to TEXT NOT NULL,
  source_ids TEXT,
  occurrences INTEGER DEFAULT 1,
  confidence REAL DEFAULT 0.5,
  status TEXT DEFAULT 'active',
  created_at INTEGER NOT NULL
);

-- 显式约束表（2026-11-19，对应《关系松绑与显式约束表》A/B/D/E 组的落点）
-- 规矩：用户亲口说的、改的是"它怎么说话"的，落这里，每轮无条件注入 system 前缀。
-- 不进召回、不衰减、不参与人格漂移——"每轮都改掉"是结构性保证，不是记性好。
CREATE TABLE IF NOT EXISTS constraints (
  id TEXT PRIMARY KEY,
  raw TEXT NOT NULL,              -- 用户原话
  kind TEXT NOT NULL,             -- alias/brevity/no_bullets/banned_word/emoji/tone/lang
  value TEXT NOT NULL DEFAULT '', -- 归一化后的值
  status TEXT DEFAULT 'active',   -- active/overridden/void
  source_seq INTEGER,
  user_id TEXT DEFAULT '',        -- 作用域：只对"这一对"生效
  pet_id TEXT DEFAULT '',
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);

-- 画像变更记录（2026-11-19，记忆层 v3 的"画像 diff"）
-- 只记慢变量（婚姻/工作/常驻地/家庭结构/长期兴趣）；心情这类波动不记——
-- 那是情绪，不是版本。比了就成了硬凑，正是文档要挡的东西。
CREATE TABLE IF NOT EXISTS profile_changes (
  id TEXT PRIMARY KEY,
  category TEXT NOT NULL,          -- 婚姻/工作/住处/家庭/兴趣
  old_value TEXT DEFAULT '',
  new_value TEXT NOT NULL,
  source_text TEXT DEFAULT '',     -- 原话，方便回指
  said_at INTEGER NOT NULL,
  created_at INTEGER NOT NULL
);

-- 熟悉感版本链（2026-11-19，D 组松绑闸门）
-- 只按"共享历史厚度"慢漂，一次最多动一档，每次变动都留痕、能回滚。
-- 不靠单次指令直接改——「你随意点吧」不等于把所有客套一次性全开。
CREATE TABLE IF NOT EXISTS familiarity_log (
  id TEXT PRIMARY KEY,
  day TEXT NOT NULL,              -- YYYY-MM-DD，一天最多评一次
  from_level INTEGER NOT NULL,
  to_level INTEGER NOT NULL,
  depth INTEGER NOT NULL,         -- 当天的共享历史厚度
  reason TEXT DEFAULT '',
  created_at INTEGER NOT NULL,
  session_id TEXT DEFAULT '',     -- 留下当时在哪个会话（排查用，不参与作用域）
  user_id TEXT DEFAULT '',        -- 这一对「你 ↔ 它」（2026-11-21）
  pet_id  TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS capabilities (
  key TEXT PRIMARY KEY,            -- 能力 id（注册表里定死，不由模型生成）
  state TEXT NOT NULL DEFAULT 'off',   -- off / once / on
  updated_at INTEGER NOT NULL,
  last_used_at INTEGER,
  uses INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS cap_audit (
  id TEXT PRIMARY KEY,
  key TEXT NOT NULL,
  action TEXT NOT NULL,            -- grant / use / revoke
  detail TEXT DEFAULT '',
  created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS preference_cards (
  id TEXT PRIMARY KEY,
  category TEXT NOT NULL,
  entity_id TEXT NOT NULL,
  reason TEXT,
  source_ids TEXT,
  status TEXT DEFAULT 'active',
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS external_mentions (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  type TEXT NOT NULL,
  mentioned_at INTEGER NOT NULL,
  user_reaction TEXT,
  source_msg_id TEXT,
  detail_level TEXT DEFAULT 'meta',
  created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS emotion_memory (
  id TEXT PRIMARY KEY,
  trigger_text TEXT,
  emotion TEXT NOT NULL,
  intensity REAL DEFAULT 0.5,
  event_id TEXT,
  later TEXT,
  source_msg_id TEXT,
  created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS dreams (
  id TEXT PRIMARY KEY,
  content TEXT NOT NULL,
  source_ids TEXT,
  context_tag TEXT DEFAULT 'dream',
  extraction_strength REAL DEFAULT 1.0,
  created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_dependencies (
  id TEXT PRIMARY KEY,
  memory_type TEXT NOT NULL,
  memory_id TEXT NOT NULL,
  depends_on_msg_id TEXT NOT NULL,
  created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS memory_versions (
  id TEXT PRIMARY KEY,
  memory_type TEXT NOT NULL,
  memory_id TEXT NOT NULL,
  old_value TEXT,
  new_value TEXT,
  reason TEXT,
  status TEXT DEFAULT 'applied',
  created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS deletion_audit (
  id TEXT PRIMARY KEY,
  target_type TEXT NOT NULL,
  target_ids TEXT NOT NULL,
  mode TEXT NOT NULL,
  affected_memories TEXT,
  rebuilt INTEGER DEFAULT 0,
  confirmed_by TEXT,
  created_at INTEGER NOT NULL
);

-- 5.3 实体卡与真实性
CREATE TABLE IF NOT EXISTS entity_cards (
  id TEXT PRIMARY KEY,
  type TEXT NOT NULL,
  name TEXT NOT NULL,
  real_id TEXT,
  verified_status TEXT NOT NULL,
  hard_info TEXT,
  context_tag TEXT DEFAULT 'fact',
  source TEXT,
  confidence REAL DEFAULT 0.5,
  created_at INTEGER NOT NULL
);

-- 5.4 人格、主动、设置、安全
CREATE TABLE IF NOT EXISTS persona_cards (
  id TEXT PRIMARY KEY,
  persona_id TEXT NOT NULL,
  card_text TEXT NOT NULL,
  constraints TEXT,
  locked INTEGER DEFAULT 1
);

CREATE TABLE IF NOT EXISTS proactive_rules (
  id TEXT PRIMARY KEY,
  type TEXT NOT NULL,
  condition TEXT NOT NULL,
  cooldown_sec INTEGER,
  daily_limit INTEGER,
  enabled INTEGER DEFAULT 1,
  last_fired_at INTEGER
);

CREATE TABLE IF NOT EXISTS feature_toggles (
  key TEXT PRIMARY KEY,
  enabled INTEGER NOT NULL DEFAULT 0,
  label TEXT,
  description_on TEXT,
  description_off TEXT,
  updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS compliance_exemptions (
  id TEXT PRIMARY KEY,
  expression TEXT NOT NULL,
  explanation TEXT,
  source_msg_id TEXT,
  confidence REAL DEFAULT 0.5,
  status TEXT DEFAULT 'active',
  created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS violation_log (
  id TEXT PRIMARY KEY,
  violation_type TEXT NOT NULL,
  expression TEXT,
  severity TEXT NOT NULL,
  explained INTEGER DEFAULT 0,
  corrected INTEGER DEFAULT 0,
  repeat_after_correction INTEGER DEFAULT 0,
  created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS user_compliance_state (
  user_id TEXT PRIMARY KEY,
  level INTEGER DEFAULT 0,
  cooldown_until INTEGER,
  restriction TEXT,
  review_status TEXT DEFAULT 'none',
  updated_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS safety_settings (
  key TEXT PRIMARY KEY,
  value TEXT
);

CREATE TABLE IF NOT EXISTS safety_events (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  level TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  followup_count INTEGER DEFAULT 0,
  last_followup_at INTEGER,
  closed INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT
);

-- 调教指令归档（2026-11-19）：用户一句话定下的说话规矩，自动写进 persona.speaking_rules。
-- 每次学到的规则留一条痕（原话 + 归一化规则 + 是否真的并入），去重/回退都靠它。
CREATE TABLE IF NOT EXISTS teaching_log (
  id TEXT PRIMARY KEY,
  raw TEXT NOT NULL,              -- 用户原话
  rule TEXT NOT NULL,             -- 归一化后并入 speaking_rules 的那句
  applied INTEGER DEFAULT 1,      -- 1 真的并入 0 判重跳过
  source_seq INTEGER,
  created_at INTEGER NOT NULL
);

-- 5.4 手机配对：一台设备一条记录，只存 token 的哈希
CREATE TABLE IF NOT EXISTS devices (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  token_hash TEXT NOT NULL UNIQUE,
  created_at INTEGER NOT NULL,
  last_seen_at INTEGER,
  last_ip TEXT DEFAULT '',
  revoked_at INTEGER
);

-- 5.5 FTS5 检索（独立虚拟表 + jieba 预分词）
CREATE TABLE IF NOT EXISTS diary_archive(
  id          TEXT PRIMARY KEY,
  session_id  TEXT NOT NULL,
  day         TEXT NOT NULL,
  title       TEXT NOT NULL DEFAULT '',
  text        TEXT NOT NULL,
  model       TEXT NOT NULL DEFAULT '',
  created_at  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS diary_marks(
    id         TEXT PRIMARY KEY,
    day        TEXT NOT NULL,
    start_off  INTEGER NOT NULL,
    end_off    INTEGER NOT NULL,
    snippet    TEXT NOT NULL DEFAULT '',
    color      TEXT NOT NULL DEFAULT 'gold',
    note       TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_diary_marks_day ON diary_marks(day);

CREATE TABLE IF NOT EXISTS diaries(
    session_id TEXT NOT NULL,
    day        TEXT NOT NULL,
    title      TEXT NOT NULL DEFAULT '',
    title_src  TEXT NOT NULL DEFAULT '',
    text       TEXT NOT NULL DEFAULT '',
    model      TEXT DEFAULT '',
    source_ids TEXT DEFAULT '',
    created_at INTEGER NOT NULL,
    PRIMARY KEY(session_id, day)
);

CREATE TABLE IF NOT EXISTS pending_thoughts (
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL,
  day TEXT NOT NULL,
  subject_type TEXT DEFAULT '',
  subject_ref TEXT DEFAULT '',
  parts TEXT DEFAULT '',
  tries INTEGER DEFAULT 0,
  due_at INTEGER,
  status TEXT DEFAULT 'pending',
  created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pending_due ON pending_thoughts(status, due_at);

CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
  search_text,
  message_id UNINDEXED,
  tokenize='unicode61'
);

-- #27 事件关键词索引：事件层以前没有索引，检索靠 SQL LIKE 全表扫，
-- 事件攒到几万条就会明显变慢。这里用 FTS5 单独存一份可搜的文本。
-- 注意：unicode61 会把连续汉字当成一个整词（「伟大长征」= 1 个 token），
-- 直接存原文就搜不到里面的「长征」。所以写入时存"逐字空格"的形式
-- （`长 征`），查询也按同样格式组 phrase，才能做到子串命中。
CREATE VIRTUAL TABLE IF NOT EXISTS episodes_fts USING fts5(
  search_text,
  episode_id UNINDEXED,
  tokenize='unicode61'
);

CREATE TRIGGER IF NOT EXISTS episodes_fts_ad AFTER DELETE ON episodes BEGIN
  DELETE FROM episodes_fts WHERE episode_id = old.id;
END;

-- 朋友圈（小桌自己发的动态圈）：纯本地，每条可追溯到素材
CREATE TABLE IF NOT EXISTS moments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  content TEXT NOT NULL,
  sticker TEXT,
  mood TEXT,
  source_type TEXT,
  source_ref TEXT,
  time_slot TEXT,
  created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS moment_comments (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  moment_id INTEGER NOT NULL,
  role TEXT NOT NULL,
  content TEXT,
  audio_path TEXT,
  audio_sec REAL,
  sticker TEXT,
  created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_moment_comments_mid ON moment_comments(moment_id);
CREATE TABLE IF NOT EXISTS moment_likes (
  moment_id INTEGER NOT NULL,
  created_at INTEGER NOT NULL,
  PRIMARY KEY (moment_id)
);
"""

# 默认功能开关（对应文档 20.9 闸门总表）
_DEFAULT_FEATURES = [
    ("proactive_greeting", 1, "规则式主动问候（早/中/晚）", "会在设定时段主动打招呼", "不会主动发问候"),
    ("proactive_reunion", 1, "久未联系主动关心", "长时间没聊会主动关心一句", "不会主动提「好久没见」"),
    ("anniversary_reminder", 1, "纪念日/约定提醒", "会提前一天提醒约定日期", "不提醒"),
    ("contextual_followup", 0, "情境式主动跟进（基于记忆）", "相关话题会自然提起旧事", "只在用户主动问时才召回"),
    ("safety_followup", 1, "安全回访（高风险后）", "高风险后会温和回访", "不主动回访，但红线仍触发安全提示"),
    ("dreaming", 0, "睡眠/做梦", "睡眠时段可能生成梦境", "不做梦、不生成梦境"),
    ("external_share", 0, "外部信息分享（新闻/书/影视）", "会主动分享外部内容", "不主动分享外部内容"),
    ("interest_expand", 1, "兴趣深挖与话题扩展", "会顺着话题自然延展", "只接用户话题，不主动延展"),
    ("tts", 1, "语音播报（TTS）", "回复会转语音播报", "只出文字"),
    ("weather", 0, "天气播报（需先设城市）", "相关话题会带一句本地天气", "不查天气、不提天气"),
    ("proactive_interval", 0, "定时陪你坐会儿", "隔一阵主动说句话（默认 60 分钟，最少 30 分钟）", "不做定时陪伴"),
    ("moments", 1, "小桌的朋友圈", "它会把真实聊过的事偶尔发成动态", "不发朋友圈"),
    ("moments.debug", 0, "朋友圈调试模式", "时间窗缩到分钟级，方便看完整流程", "按正常早中晚发"),
]


def _init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA)
    _migrate(conn)
    # #27 老库补索引：触发器只对"以后"的写入生效，已有事件要回填一次
    try:
        backfill_episodes_fts(conn)
    except Exception:  # noqa: BLE001 - 索引补不上不该拦启动，检索会退回 LIKE
        pass
    # 初始化默认功能开关（不存在才插入）
    now = _now_ms()
    for key, enabled, label, on, off in _DEFAULT_FEATURES:
        conn.execute(
            "INSERT OR IGNORE INTO feature_toggles(key, enabled, label, description_on, description_off, updated_at) "
            "VALUES(?,?,?,?,?,?)",
            (key, enabled, label, on, off, now),
        )
    conn.commit()


def fts_text(*parts) -> str:
    """把文本变成 FTS 好用的形式：汉字逐字空格，其他字符原样。

    「伟大的长征」→「伟 大 的 长 征」，这样 MATCH '"长 征"' 才能命中。
    """
    out = []
    for p in parts:
        if not p:
            continue
        for ch in str(p):
            if "\u4e00" <= ch <= "\u9fff":
                out.append(ch)
            elif ch.strip():
                out.append(ch)
    return " ".join(out)


def backfill_episodes_fts(conn: sqlite3.Connection) -> int:
    """把 episodes 里已有的事件补进 FTS（#27）。只在数量对不上时做，幂等。"""
    try:
        have = conn.execute("SELECT COUNT(*) FROM episodes_fts").fetchone()[0]
        want = conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
        if have == want:
            return 0
        conn.execute("DELETE FROM episodes_fts")
        rows = conn.execute("SELECT id, what, tag FROM episodes").fetchall()
        conn.executemany(
            "INSERT INTO episodes_fts(search_text, episode_id) VALUES(?,?)",
            [(fts_text(r["what"], r["tag"]), r["id"]) for r in rows],
        )
        conn.commit()
        return len(rows)
    except Exception:  # noqa: BLE001
        return 0


def _migrate(conn: sqlite3.Connection) -> None:
    """对已有库补冷区字段（新库由 CREATE TABLE 直接建，此处兜底旧库）。

    注意：本函数名历史上被定义过两次，后者覆盖前者，导致 constraints 迁移
    长期是死代码（2026-11-19 修复）。所有老库补列都收敛到这里。
    """
    _migrate_constraints(conn)
    migrations = [
        ("episodes", "zone TEXT DEFAULT 'hot'"),
        ("episodes", "facets TEXT DEFAULT ''"),
        ("episodes", "extraction_strength REAL DEFAULT 1.0"),
        ("episodes", "last_accessed_at INTEGER"),
        ("summaries", "zone TEXT DEFAULT 'hot'"),
        ("messages", "source TEXT DEFAULT ''"),
        ("messages", "origin TEXT DEFAULT 'self'"),
        ("messages", "bracket TEXT DEFAULT ''"),
        ("messages", "attachments TEXT DEFAULT ''"),
        ("familiarity_log", "session_id TEXT DEFAULT ''"),
        ("familiarity_log", "user_id TEXT DEFAULT ''"),
        ("familiarity_log", "pet_id TEXT DEFAULT ''"),
        ("diaries", "title TEXT NOT NULL DEFAULT ''"),
        ("diaries", "title_src TEXT NOT NULL DEFAULT ''"),
        ("user_profile", "sensitivity TEXT DEFAULT 'normal'"),
    ]
    for table, col in migrations:
        col_name = col.split()[0]
        exists = conn.execute(f"PRAGMA table_info({table})").fetchall()
        if not any(r[1] == col_name for r in exists):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col}")
    # 记忆/情绪 3.0 增量表与列（幂等；老库第一次升级时归一 episodes.confidence）
    try:
        from .memory.schema_v3 import ensure_schema as _ensure_v3_schema
        _ensure_v3_schema(conn)
    except Exception as _exc:  # 留痕；schema 升级失败不能静默
        _log_exc('db.migrate_v3', _exc)
        raise
    conn.commit()


def _now_ms() -> int:
    import time
    return int(time.time() * 1000)
