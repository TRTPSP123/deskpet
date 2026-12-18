"""记忆/情绪 3.0 增量 schema（幂等迁移）。

设计依据：`小桌记忆系统3.0改良设计-20261217.md` 第 10 节。
原则：
- 只增表、只增列，不改旧列语义；可在 2.1.23 老库上重复执行。
- 第一次迁移时把旧 episodes.confidence 的占位值 0.5 归一到 0.9，
  避免新权重公式 `× confidence` 把所有旧记忆无端砍半。
"""
from __future__ import annotations

import sqlite3

V3_TABLES: dict[str, str] = {
    "memory_candidates": """
CREATE TABLE IF NOT EXISTS memory_candidates (
  id TEXT PRIMARY KEY,
  session_id TEXT DEFAULT '',
  source_msg_id TEXT DEFAULT '',
  kind TEXT NOT NULL,
  text TEXT NOT NULL,
  evidence_quote TEXT DEFAULT '',
  confidence REAL DEFAULT 0.5,
  importance INTEGER DEFAULT 3,
  sensitivity TEXT DEFAULT 'normal',
  source_kind TEXT DEFAULT 'user_stated',
  principal TEXT DEFAULT 'owner',
  is_inference INTEGER DEFAULT 0,
  trust_level TEXT DEFAULT 'user',
  lineage_json TEXT DEFAULT '[]',
  payload TEXT DEFAULT '{}',
  status TEXT DEFAULT 'pending',
  created_at INTEGER NOT NULL,
  decided_at INTEGER
)""",
    "commitments": """
CREATE TABLE IF NOT EXISTS commitments (
  id TEXT PRIMARY KEY,
  session_id TEXT DEFAULT '',
  source_msg_id TEXT DEFAULT '',
  text TEXT NOT NULL,
  kind TEXT DEFAULT 'promise',
  who_from TEXT DEFAULT 'user',
  who_to TEXT DEFAULT 'pet',
  due_at INTEGER,
  status TEXT DEFAULT 'open',
  evidence_quote TEXT DEFAULT '',
  source_kind TEXT DEFAULT 'user_stated',
  created_by TEXT DEFAULT 'user',
  reminded_at INTEGER,
  resolution_evidence TEXT DEFAULT '',
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  resolved_at INTEGER
)""",
    "affect_state": """
CREATE TABLE IF NOT EXISTS affect_state (
  id TEXT PRIMARY KEY,
  valence REAL DEFAULT 0,
  arousal REAL DEFAULT 0.35,
  dominance REAL DEFAULT 0.5,
  emotions_json TEXT DEFAULT '{}',
  emotion_guide TEXT DEFAULT '',
  baseline_valence REAL DEFAULT 0.1,
  baseline_arousal REAL DEFAULT 0.35,
  baseline_dominance REAL DEFAULT 0.5,
  confidence REAL DEFAULT 0.5,
  source TEXT DEFAULT 'rule',
  cause_event_id TEXT DEFAULT '',
  updated_at INTEGER NOT NULL,
  last_llm_at INTEGER
)""",
    "affect_events": """
CREATE TABLE IF NOT EXISTS affect_events (
  id TEXT PRIMARY KEY,
  session_id TEXT DEFAULT '',
  message_id TEXT DEFAULT '',
  event_memory_id TEXT DEFAULT '',
  trigger_text TEXT DEFAULT '',
  cause_span TEXT DEFAULT '',
  emotion TEXT NOT NULL,
  intensity REAL DEFAULT 0.5,
  valence REAL DEFAULT 0,
  arousal REAL DEFAULT 0.35,
  dominance REAL DEFAULT 0.5,
  appraisal_json TEXT DEFAULT '{}',
  relationship_delta_json TEXT DEFAULT '{}',
  confidence REAL DEFAULT 0.5,
  source TEXT DEFAULT 'rule',
  source_kind TEXT DEFAULT 'user_stated',
  crisis INTEGER DEFAULT 0,
  created_at INTEGER NOT NULL
)""",
    "relationship_ledger": """
CREATE TABLE IF NOT EXISTS relationship_ledger (
  id TEXT PRIMARY KEY,
  person TEXT DEFAULT 'user',
  topic TEXT DEFAULT '',
  warmth REAL DEFAULT 0.5,
  trust REAL DEFAULT 0.5,
  tension REAL DEFAULT 0,
  evidence_event_id TEXT DEFAULT '',
  updated_at INTEGER NOT NULL
)""",
    "injection_audit": """
CREATE TABLE IF NOT EXISTS injection_audit (
  id TEXT PRIMARY KEY,
  turn_id TEXT DEFAULT '',
  session_id TEXT DEFAULT '',
  message_id TEXT DEFAULT '',
  memory_ids_json TEXT DEFAULT '[]',
  channels_json TEXT DEFAULT '{}',
  policy_filtered_json TEXT DEFAULT '[]',
  dropped_json TEXT DEFAULT '[]',
  budget_chars INTEGER DEFAULT 0,
  prompt_hash TEXT DEFAULT '',
  created_at INTEGER NOT NULL
)""",
    "dream_proposals": """
CREATE TABLE IF NOT EXISTS dream_proposals (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL,
  payload_json TEXT DEFAULT '{}',
  diff_text TEXT DEFAULT '',
  evidence_ids_json TEXT DEFAULT '[]',
  confidence REAL DEFAULT 0.5,
  status TEXT DEFAULT 'pending',
  created_at INTEGER NOT NULL,
  decided_at INTEGER
)""",
    "user_pins": """
CREATE TABLE IF NOT EXISTS user_pins (
  id TEXT PRIMARY KEY,
  target_type TEXT NOT NULL,
  target_id TEXT DEFAULT '',
  text TEXT NOT NULL,
  note TEXT DEFAULT '',
  created_at INTEGER NOT NULL
)""",
    "memory_lineage": """
CREATE TABLE IF NOT EXISTS memory_lineage (
  id TEXT PRIMARY KEY,
  parent_type TEXT NOT NULL,
  parent_id TEXT NOT NULL,
  child_type TEXT NOT NULL,
  child_id TEXT NOT NULL,
  transform TEXT DEFAULT 'derive',
  created_at INTEGER NOT NULL
)""",
    "memory_ledger": """
CREATE TABLE IF NOT EXISTS memory_ledger (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  event_type TEXT NOT NULL,
  target_type TEXT DEFAULT '',
  target_id TEXT DEFAULT '',
  payload_hash TEXT DEFAULT '',
  prev_hash TEXT DEFAULT '',
  hash TEXT NOT NULL,
  created_at INTEGER NOT NULL
)""",
    "emotion_transitions": """
CREATE TABLE IF NOT EXISTS emotion_transitions (
  id TEXT PRIMARY KEY,
  user_key TEXT NOT NULL DEFAULT 'default',
  session_id TEXT DEFAULT '',
  from_state TEXT DEFAULT '',
  to_state TEXT NOT NULL DEFAULT 'calm',
  reason TEXT DEFAULT '',
  intensity REAL DEFAULT 0,
  trigger_emotion TEXT DEFAULT '',
  cause_span TEXT DEFAULT '',
  event_id TEXT DEFAULT '',
  created_at INTEGER NOT NULL
)""",
    # 世界模型 v0.5 / 记忆 3+2：System 2 夜间整理产物（只写派生结论，不覆盖 RAW/FACT）
    "memory_schemas": """
CREATE TABLE IF NOT EXISTS memory_schemas (
  id TEXT PRIMARY KEY,
  dedup_key TEXT NOT NULL DEFAULT '',
  kind TEXT NOT NULL DEFAULT 'pattern',
  statement TEXT NOT NULL,
  evidence_ids_json TEXT DEFAULT '[]',
  confidence REAL DEFAULT 0.5,
  status TEXT DEFAULT 'active',
  supersedes TEXT DEFAULT '',
  source_kind TEXT DEFAULT 'model_inferred',
  sensitivity TEXT DEFAULT 'normal',
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  last_verified_at INTEGER
)""",
    "memory_intents": """
CREATE TABLE IF NOT EXISTS memory_intents (
  id TEXT PRIMARY KEY,
  dedup_key TEXT NOT NULL DEFAULT '',
  statement TEXT NOT NULL,
  evidence_ids_json TEXT DEFAULT '[]',
  confidence REAL DEFAULT 0.5,
  status TEXT DEFAULT 'active',
  due_at INTEGER,
  expires_at INTEGER,
  supersedes TEXT DEFAULT '',
  source_kind TEXT DEFAULT 'model_inferred',
  sensitivity TEXT DEFAULT 'normal',
  demoted_to_episode_id TEXT DEFAULT '',
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
)""",
    "memory_evolve_runs": """
CREATE TABLE IF NOT EXISTS memory_evolve_runs (
  id TEXT PRIMARY KEY,
  day_key TEXT NOT NULL,
  status TEXT DEFAULT 'done',
  stats_json TEXT DEFAULT '{}',
  created_at INTEGER NOT NULL,
  finished_at INTEGER NOT NULL
)""",
    "proactive_decision_audit": """
CREATE TABLE IF NOT EXISTS proactive_decision_audit (
  id TEXT PRIMARY KEY,
  session_id TEXT DEFAULT '',
  rule_type TEXT DEFAULT '',
  allow INTEGER DEFAULT 0,
  reason TEXT DEFAULT '',
  score REAL DEFAULT 0,
  posture_card TEXT DEFAULT '',
  shadow INTEGER DEFAULT 1,
  features_json TEXT DEFAULT '{}',
  reasons_json TEXT DEFAULT '[]',
  created_at INTEGER NOT NULL
)""",
    # ===== M1（v0.2 合并定稿）：全局关系档 / 状态核 / 记忆核对 / 许可与边界 =====
    "relationship_profile": """
CREATE TABLE IF NOT EXISTS relationship_profile (
  user_id TEXT NOT NULL DEFAULT '',
  pet_id TEXT NOT NULL DEFAULT '',
  familiarity_level INTEGER NOT NULL DEFAULT 0,
  familiarity_depth INTEGER NOT NULL DEFAULT 0,
  last_eval_day TEXT DEFAULT '',
  updated_at INTEGER NOT NULL,
  source TEXT DEFAULT 'global_messages_v1',
  PRIMARY KEY (user_id, pet_id)
)""",
    "world_state": """
CREATE TABLE IF NOT EXISTS world_state (
  id TEXT PRIMARY KEY DEFAULT 'default',
  energy REAL DEFAULT 0.78,
  valence REAL DEFAULT 0.05,
  arousal REAL DEFAULT 0.35,
  social REAL DEFAULT 0.45,
  rest REAL DEFAULT 0.35,
  curiosity REAL DEFAULT 0.55,
  competence REAL DEFAULT 0.5,
  autonomy REAL DEFAULT 0.5,
  mood_label TEXT DEFAULT 'calm',
  mood_intensity REAL DEFAULT 0.3,
  baseline_json TEXT DEFAULT '{}',
  tick_count INTEGER DEFAULT 0,
  last_tick_at INTEGER NOT NULL,
  last_interaction_at INTEGER,
  cause_event_id TEXT DEFAULT '',
  cause_type TEXT DEFAULT '',
  version TEXT DEFAULT 'world-v0.1',
  mode TEXT DEFAULT 'shadow',
  updated_at INTEGER NOT NULL
)""",
    "world_ticks": """
CREATE TABLE IF NOT EXISTS world_ticks (
  id TEXT PRIMARY KEY,
  tick_at INTEGER NOT NULL,
  cause_event_id TEXT DEFAULT '',
  cause_type TEXT DEFAULT 'noise',
  before_json TEXT DEFAULT '{}',
  after_json TEXT DEFAULT '{}',
  deltas_json TEXT DEFAULT '{}',
  mode TEXT DEFAULT 'shadow',
  created_at INTEGER NOT NULL
)""",
    "persona_baseline": """
CREATE TABLE IF NOT EXISTS persona_baseline (
  id TEXT PRIMARY KEY DEFAULT 'default',
  persona_name TEXT DEFAULT '',
  baseline_json TEXT DEFAULT '{}',
  prompt_sha256 TEXT DEFAULT '',
  model_key TEXT DEFAULT '',
  param_version TEXT DEFAULT '',
  locked INTEGER DEFAULT 1,
  locked_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
)""",
    "memory_claims": """
CREATE TABLE IF NOT EXISTS memory_claims (
  id TEXT PRIMARY KEY,
  kind TEXT NOT NULL DEFAULT 'semantic_fact',
  content TEXT NOT NULL,
  summary TEXT DEFAULT '',
  source_type TEXT NOT NULL DEFAULT 'user_stated',
  evidence_msg_id TEXT DEFAULT '',
  confidence REAL DEFAULT 0.6,
  importance REAL DEFAULT 0.5,
  valid_from INTEGER,
  valid_to INTEGER,
  superseded_by TEXT DEFAULT '',
  permission TEXT DEFAULT 'retain',
  barred_scope_json TEXT DEFAULT '[]',
  sensitivity TEXT DEFAULT 'normal',
  last_confirmed_at INTEGER,
  use_count INTEGER DEFAULT 0,
  last_used_at INTEGER,
  emotional_arousal REAL DEFAULT 0,
  status TEXT DEFAULT 'active',
  pinned_by_user INTEGER DEFAULT 0,
  topic_key TEXT DEFAULT '',
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
)""",
    "permission_locks": """
CREATE TABLE IF NOT EXISTS permission_locks (
  id TEXT PRIMARY KEY,
  scope_type TEXT NOT NULL DEFAULT 'topic',
  scope_key TEXT DEFAULT '',
  raw_text TEXT DEFAULT '',
  session_id TEXT DEFAULT '',
  active INTEGER DEFAULT 1,
  locked_until INTEGER,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
)""",
    "open_loops": """
CREATE TABLE IF NOT EXISTS open_loops (
  id TEXT PRIMARY KEY,
  session_id TEXT DEFAULT '',
  content TEXT NOT NULL,
  follow_up_after INTEGER,
  expire_at INTEGER,
  status TEXT DEFAULT 'open',
  source_msg_id TEXT DEFAULT '',
  mentioned_count INTEGER DEFAULT 0,
  last_mentioned_at INTEGER,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL
)""",
    "m1_meta": """
CREATE TABLE IF NOT EXISTS m1_meta (
  key TEXT PRIMARY KEY,
  value_json TEXT DEFAULT '{}',
  updated_at INTEGER NOT NULL
)""",
    # ===== M2-Prep：D1 修复闭环 + D2 微型目标影子（只增表/列） =====
    "repair_log": """
CREATE TABLE IF NOT EXISTS repair_log (
  id TEXT PRIMARY KEY,
  session_id TEXT DEFAULT '',
  message_id TEXT DEFAULT '',
  kind TEXT NOT NULL,
  topic_key TEXT DEFAULT '',
  status TEXT DEFAULT 'pending',
  created_at INTEGER NOT NULL,
  resolved_at INTEGER
)""",
    "micro_goals": """
CREATE TABLE IF NOT EXISTS micro_goals (
  id TEXT PRIMARY KEY,
  day_key TEXT NOT NULL,
  title TEXT NOT NULL,
  action TEXT DEFAULT 'breathe',
  source TEXT DEFAULT 'template',
  status TEXT DEFAULT 'open',
  progress_ticks INTEGER DEFAULT 0,
  target_ticks INTEGER DEFAULT 20,
  created_at INTEGER NOT NULL,
  updated_at INTEGER NOT NULL,
  finished_at INTEGER
)""",
    # D3：每日小仪式触发记录（每天每个仪式最多一次，窗口内只维持 12 秒）
    "ritual_log": """
CREATE TABLE IF NOT EXISTS ritual_log (
  day_key TEXT NOT NULL,
  ritual_id TEXT NOT NULL,
  fired_at INTEGER NOT NULL,
  PRIMARY KEY (day_key, ritual_id)
)""",
    # D4：事件分段影子并行对照记录（只落盘，不参与回复）
    "event_seg_shadow": """
CREATE TABLE IF NOT EXISTS event_seg_shadow (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id TEXT NOT NULL,
  turn_seq INTEGER NOT NULL,
  query TEXT NOT NULL,
  events_seen INTEGER NOT NULL DEFAULT 0,
  picked_ids TEXT,
  chars INTEGER NOT NULL DEFAULT 0,
  tokens INTEGER NOT NULL DEFAULT 0,
  latency_ms INTEGER NOT NULL DEFAULT 0,
  baseline_ids TEXT,
  overlap INTEGER NOT NULL DEFAULT 0,
  created_at INTEGER NOT NULL
)""",
}

V3_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_commitments_open ON commitments(status, due_at)",
    "CREATE INDEX IF NOT EXISTS idx_user_pins_target ON user_pins(target_type, target_id)",
    "CREATE INDEX IF NOT EXISTS idx_lineage_parent ON memory_lineage(parent_type, parent_id)",
    "CREATE INDEX IF NOT EXISTS idx_lineage_child ON memory_lineage(child_type, child_id)",
    "CREATE INDEX IF NOT EXISTS idx_affect_events_msg ON affect_events(message_id)",
    "CREATE INDEX IF NOT EXISTS idx_injection_audit_turn ON injection_audit(turn_id)",
    "CREATE INDEX IF NOT EXISTS idx_candidates_status ON memory_candidates(status, kind)",
    "CREATE INDEX IF NOT EXISTS idx_emotion_transitions_user ON emotion_transitions(user_key, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_schemas_dedup ON memory_schemas(dedup_key, status)",
    "CREATE INDEX IF NOT EXISTS idx_schemas_status ON memory_schemas(status, updated_at)",
    "CREATE INDEX IF NOT EXISTS idx_intents_dedup ON memory_intents(dedup_key, status)",
    "CREATE INDEX IF NOT EXISTS idx_intents_status ON memory_intents(status, expires_at)",
    "CREATE INDEX IF NOT EXISTS idx_evolve_runs_day ON memory_evolve_runs(day_key, status)",
    "CREATE INDEX IF NOT EXISTS idx_proactive_decision_created ON proactive_decision_audit(created_at, allow)",
    "CREATE INDEX IF NOT EXISTS idx_claims_status ON memory_claims(status, source_type, updated_at)",
    "CREATE INDEX IF NOT EXISTS idx_claims_topic ON memory_claims(topic_key, status)",
    "CREATE INDEX IF NOT EXISTS idx_permission_locks_active ON permission_locks(active, scope_type, scope_key)",
    "CREATE INDEX IF NOT EXISTS idx_open_loops_status ON open_loops(status, follow_up_after, expire_at)",
    "CREATE INDEX IF NOT EXISTS idx_repair_log_pending ON repair_log(session_id, status, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_micro_goals_day ON micro_goals(day_key, status)",
    "CREATE INDEX IF NOT EXISTS idx_world_ticks_at ON world_ticks(tick_at)",
]

WORLD_V3_COLUMNS = [
    ("competence", "REAL DEFAULT 0.5"),
    ("autonomy", "REAL DEFAULT 0.5"),
]

EPISODE_V3_COLUMNS = [
    ("state", "TEXT DEFAULT 'normal'"),
    ("emotion", "TEXT DEFAULT ''"),
    ("emotion_intensity", "REAL DEFAULT 0"),
    ("valence", "REAL DEFAULT 0"),
    ("arousal", "REAL DEFAULT 0"),
    ("cause_span", "TEXT DEFAULT ''"),
    ("hits", "INTEGER DEFAULT 0"),
    ("last_hit_at", "INTEGER"),
    ("review_at", "INTEGER"),
    ("source_kind", "TEXT DEFAULT 'user_stated'"),
    ("principal", "TEXT DEFAULT 'owner'"),
    ("pinned_by_user", "INTEGER DEFAULT 0"),
]

DELETION_V3_COLUMNS = [
    ("residual_count", "INTEGER DEFAULT 0"),
    ("verified_at", "INTEGER"),
]

# 情绪状态机（emotion_fsm）持久化列：affect_state 一行保存曲线状态
AFFECT_STATE_V3_COLUMNS = [
    ("fsm_state", "TEXT DEFAULT 'calm'"),
    ("fsm_intensity", "REAL DEFAULT 0.0"),
    ("fsm_since", "INTEGER DEFAULT 0"),
    ("fsm_prev", "TEXT DEFAULT ''"),
    ("fsm_candidate", "TEXT DEFAULT ''"),
    ("fsm_candidate_hits", "INTEGER DEFAULT 0"),
    ("fsm_candidate_intensity", "REAL DEFAULT 0.0"),
    ("fsm_last_event_at", "INTEGER DEFAULT 0"),
    ("fsm_crisis_until", "INTEGER DEFAULT 0"),
    ("fsm_transitions", "INTEGER DEFAULT 0"),
    ("fsm_target", "TEXT DEFAULT 'calm'"),
    ("fsm_route", "TEXT DEFAULT '[]'"),
    ("fsm_route_pos", "REAL DEFAULT 0.0"),
    ("fsm_direction", "TEXT DEFAULT 'steady'"),
    ("fsm_valence", "REAL DEFAULT 0.05"),
    ("fsm_arousal", "REAL DEFAULT 0.30"),
    ("fsm_acute_until", "INTEGER DEFAULT 0"),
]


def _cols(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {r[1] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    except Exception:
        return set()


def ensure_schema(conn: sqlite3.Connection) -> dict:
    """幂等建表/补列；返回本次迁移摘要，供启动日志与测试断言。"""
    added: list[str] = []
    ep_cols_before = _cols(conn, "episodes")
    first_v3 = bool(ep_cols_before) and "state" not in ep_cols_before

    for name, ddl in V3_TABLES.items():
        conn.execute(ddl)
        if not _cols(conn, name):
            added.append(f"table:{name}")

    for table, columns in (
        ("episodes", EPISODE_V3_COLUMNS),
        ("deletion_audit", DELETION_V3_COLUMNS),
        ("affect_state", AFFECT_STATE_V3_COLUMNS),
        ("world_state", WORLD_V3_COLUMNS),
    ):
        have = _cols(conn, table)
        if not have:
            continue
        for col, decl in columns:
            if col not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")
                added.append(f"column:{table}.{col}")

    for sql in V3_INDEXES:
        conn.execute(sql)

    if first_v3:
        # 旧库占位口径 0.5 统一成 0.9，避免权重公式把老记忆砍半
        conn.execute(
            "UPDATE episodes SET confidence=0.9 "
            "WHERE confidence IS NULL OR confidence <= 0.5"
        )

    conn.commit()
    return {
        "first_v3": first_v3,
        "added": added,
        "tables": sorted(V3_TABLES),
        "episode_columns": [c for c, _ in EPISODE_V3_COLUMNS],
    }