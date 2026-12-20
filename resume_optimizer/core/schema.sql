-- 所有语句幂等：CREATE TABLE/INDEX IF NOT EXISTS，可重复启动执行
PRAGMA foreign_keys = ON;

-- 1) 用户表
CREATE TABLE IF NOT EXISTS user (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT    NOT NULL UNIQUE,
    email         TEXT    NOT NULL UNIQUE,
    password_hash TEXT    NOT NULL,
    nickname      TEXT,
    role          TEXT    NOT NULL DEFAULT 'user' CHECK (role IN ('user','admin')),
    status        INTEGER NOT NULL DEFAULT 1 CHECK (status IN (0,1)),
    job_intention TEXT,
    created_at    TEXT    NOT NULL DEFAULT (datetime('now','localtime')),
    last_login_at TEXT
);

-- 2) 简历主表（逻辑容器）
CREATE TABLE IF NOT EXISTS resume (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id            INTEGER NOT NULL REFERENCES user(id),
    title              TEXT    NOT NULL,
    source_filename    TEXT,
    source_type        TEXT    NOT NULL DEFAULT 'paste' CHECK (source_type IN ('upload','paste')),
    current_version_id INTEGER REFERENCES resume_version(id),
    is_deleted         INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    created_at         TEXT    NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at         TEXT    NOT NULL DEFAULT (datetime('now','localtime'))
);

-- 3) 简历版本表（只追加、不可变）
CREATE TABLE IF NOT EXISTS resume_version (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    resume_id          INTEGER NOT NULL REFERENCES resume(id),
    version_no         INTEGER NOT NULL CHECK (version_no >= 1),
    content            TEXT    NOT NULL,
    structured_json    TEXT,
    source             TEXT    NOT NULL CHECK (source IN ('upload','paste','rewrite','manual','restore')),
    source_analysis_id INTEGER REFERENCES analysis(id),
    change_note        TEXT,
    created_at         TEXT    NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE (resume_id, version_no)
);

-- 4) 岗位模板表（内置模板 + 我的岗位同表）
CREATE TABLE IF NOT EXISTS job_template (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    title         TEXT    NOT NULL,
    category      TEXT,
    jd_text       TEXT,
    owner_user_id INTEGER REFERENCES user(id),
    is_builtin    INTEGER NOT NULL DEFAULT 0 CHECK (is_builtin IN (0,1)),
    status        INTEGER NOT NULL DEFAULT 1 CHECK (status IN (0,1)),
    sort_order    INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT    NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at    TEXT    NOT NULL DEFAULT (datetime('now','localtime'))
);

-- 5) 提示词版本表（每次编辑新增一行）
CREATE TABLE IF NOT EXISTS prompt_template (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    name       TEXT    NOT NULL,
    content    TEXT    NOT NULL,
    version    INTEGER NOT NULL CHECK (version >= 1),
    is_active  INTEGER NOT NULL DEFAULT 0 CHECK (is_active IN (0,1)),
    updated_by INTEGER REFERENCES user(id),
    created_at TEXT    NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at TEXT    NOT NULL DEFAULT (datetime('now','localtime')),
    UNIQUE (name, version)
);

-- 6) 分析任务表（状态机载体 + 结果）
CREATE TABLE IF NOT EXISTS analysis (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id            INTEGER NOT NULL REFERENCES user(id),
    resume_id          INTEGER NOT NULL REFERENCES resume(id),
    version_id         INTEGER NOT NULL REFERENCES resume_version(id),
    job_template_id    INTEGER REFERENCES job_template(id) ON DELETE SET NULL,
    target_job         TEXT    NOT NULL,
    jd_text            TEXT    NOT NULL DEFAULT '',
    prompt_template_id INTEGER REFERENCES prompt_template(id),
    status             TEXT    NOT NULL DEFAULT 'pending'
                       CHECK (status IN ('pending','processing','success','failed')),
    llm_model          TEXT,
    score              INTEGER CHECK (score IS NULL OR (score BETWEEN 0 AND 100)),
    result_json        TEXT,
    error_msg          TEXT,
    retry_count        INTEGER NOT NULL DEFAULT 0,
    is_deleted         INTEGER NOT NULL DEFAULT 0 CHECK (is_deleted IN (0,1)),
    created_at         TEXT    NOT NULL DEFAULT (datetime('now','localtime')),
    started_at         TEXT,
    finished_at        TEXT
);

-- 7) 简历模板表（导出用）
CREATE TABLE IF NOT EXISTS resume_template (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    name              TEXT    NOT NULL UNIQUE,
    description       TEXT,
    style_config_json TEXT    NOT NULL,
    preview_path      TEXT,
    is_builtin        INTEGER NOT NULL DEFAULT 0 CHECK (is_builtin IN (0,1)),
    status            INTEGER NOT NULL DEFAULT 1 CHECK (status IN (0,1)),
    sort_order        INTEGER NOT NULL DEFAULT 0,
    created_at        TEXT    NOT NULL DEFAULT (datetime('now','localtime')),
    updated_at        TEXT    NOT NULL DEFAULT (datetime('now','localtime'))
);

-- 8) 系统配置覆盖表（管理员在后台保存的值）
CREATE TABLE IF NOT EXISTS system_config (
    config_key   TEXT PRIMARY KEY,
    config_value TEXT,
    is_secret    INTEGER NOT NULL DEFAULT 0 CHECK (is_secret IN (0,1)),
    updated_by   INTEGER REFERENCES user(id),
    updated_at   TEXT    NOT NULL DEFAULT (datetime('now','localtime'))
);

-- 9) 操作审计日志表（只追加）
CREATE TABLE IF NOT EXISTS operation_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER REFERENCES user(id),
    username    TEXT,
    role        TEXT,
    action      TEXT    NOT NULL,
    target_type TEXT,
    target_id   INTEGER,
    detail      TEXT,
    ip          TEXT,
    created_at  TEXT    NOT NULL DEFAULT (datetime('now','localtime'))
);

-- ── 索引 ──────────────────────────────────────────────────────────────
CREATE INDEX IF NOT EXISTS idx_resume_user_del        ON resume (user_id, is_deleted, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_version_resume         ON resume_version (resume_id, version_no DESC);
CREATE INDEX IF NOT EXISTS idx_job_owner_status       ON job_template (owner_user_id, status, sort_order);
-- 内置岗位名称全局唯一（owner_user_id IS NULL）；我的岗位同一用户内唯一
CREATE UNIQUE INDEX IF NOT EXISTS uq_job_builtin_title ON job_template (title) WHERE owner_user_id IS NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_job_owner_title   ON job_template (owner_user_id, title) WHERE owner_user_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_analysis_user_created   ON analysis (user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_analysis_resume_version ON analysis (resume_id, version_id, status);
CREATE INDEX IF NOT EXISTS idx_analysis_resume_job     ON analysis (resume_id, target_job, status);
CREATE INDEX IF NOT EXISTS idx_analysis_status         ON analysis (status, started_at);
-- 同一提示词名最多一个启用版本
CREATE UNIQUE INDEX IF NOT EXISTS uq_prompt_active     ON prompt_template (name) WHERE is_active = 1;
CREATE INDEX IF NOT EXISTS idx_oplog_created           ON operation_log (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_oplog_user_created      ON operation_log (user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_oplog_action_created    ON operation_log (action, created_at DESC);
