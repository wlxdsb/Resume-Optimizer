# 智能简历优化辅助系统（Resume Optimizer）

基于大语言模型的智能简历优化辅助系统：支持用户注册登录、简历上传/粘贴与多版本管理、岗位模板、异步 AI 分析（综合评分 + 四维评价 + 优化建议 + 经历改写）、采纳改写生成新版本、版本对比与分数趋势、Word/PDF 导出，以及完整的管理后台（用户、内容、岗位模板、简历模板、模型配置、提示词版本、操作日志）。

技术栈：Python 3 + Flask（应用工厂 + 6 个蓝图）+ 服务层 + SQLite（WAL）+ 进程内线程池 + 本地文件存储 + 原生 CSS/JS + 本地化 ECharts；无任何外部 CDN 依赖。

---

## 1. 快速开始

### 1.1 环境要求

- Python 3.10+（已在 Python 3.14 下验证）
- 可访问所配置的大模型接口（默认 DeepSeek OpenAI 兼容接口）

### 1.2 安装依赖

```bash
cd resume_optimizer
python -m pip install -r requirements.txt
```

依赖：`flask`、`requests`、`python-docx`、`PyMuPDF`、`cryptography`、`pytest`。

### 1.3 首次启动

```bash
python app.py
```

启动后访问：<http://127.0.0.1:5000>

首次启动会自动完成：

1. 初始化 SQLite 数据库 `resume.db`（自动建表、索引，幂等）；
2. 生成主密钥文件 `secret.key`（用于会话签名与配置加密，请妥善保管）；
3. 写入种子数据：
   - 默认管理员账号：`admin` / `Admin@123456`（控制台会打印提示，**请首次登录后立即修改密码**）；
   - 6 个内置岗位模板（数据分析实习生、Java 后端开发工程师、前端开发工程师、网络工程师、测试工程师、产品经理助理）；
   - 2 套简历导出模板（经典单栏、模块化简约）；
   - 默认提示词 v1（「简历分析默认提示词」）；
   - 各配置项默认值（`system_config`）。
4. 启动线程池（默认 3 个 worker）与任务超时巡检线程，并恢复上次异常退出遗留的未完成任务为失败。

> 如需演示账号，可设置环境变量 `RESUME_OPT_SEED_DEMO_RESUME=true` 后首次启动，会创建 `demo / Demo@12345` 及一份示例简历（默认关闭）。

---

## 2. 模型配置

系统支持三种配置来源，优先级从高到低为：

**管理后台保存（`system_config`） > 环境变量 `RESUME_OPT_*` > `config.json` > 种子默认值 > 内置默认值**

> `config.json` 同时兼容原型扁平键：顶层 `base_url` / `api_key` / `model` 会自动映射为 `llm.*`。

### 2.1 方式一：管理后台配置（推荐）

使用管理员账号登录后进入「管理后台 → 模型配置」，填写 `base_url`、`model`、`api_key`、`temperature` 等并保存：

- `api_key` 使用 Fernet 加密后写入 `system_config`（密文格式 `enc:v1:...`），页面仅显示掩码（如 `sk-****8120`），留空表示不覆盖；
- 保存后即时生效，仅影响之后的新任务或待执行任务；
- 日志与页面不会出现完整 Key。

### 2.2 方式二：环境变量

| 环境变量 | 对应配置键 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `RESUME_OPT_LLM_BASE_URL` | `llm.base_url` | `https://api.deepseek.com` | OpenAI 兼容接口地址 |
| `RESUME_OPT_LLM_API_KEY` | `llm.api_key` | 空 | 模型 API Key |
| `RESUME_OPT_LLM_MODEL` | `llm.model` | `deepseek-chat` | 模型名 |
| `RESUME_OPT_LLM_TEMPERATURE` | `llm.temperature` | `0.4` | 0.0~1.0 |
| `RESUME_OPT_LLM_TIMEOUT` | `llm.timeout` | `120` | 单次 HTTP 读取超时（秒，10~600） |
| `RESUME_OPT_LLM_TASK_TIMEOUT` | `llm.task_timeout` | `180` | 单任务总时限（秒，30~1800，含重试） |
| `RESUME_OPT_LLM_MAX_RESUME_CHARS` | `llm.max_resume_chars` | `8000` | 送模型的简历文本最大字数（1000~30000） |
| `RESUME_OPT_TASK_MAX_WORKERS` | `task.max_workers` | `3` | 线程池大小（1~10，重启生效） |
| `RESUME_OPT_TASK_MAX_RETRY` | `task.max_retry` | `3` | 失败手动重试上限（0~10） |
| `RESUME_OPT_LIMIT_MAX_UPLOAD_MB` | `limit.max_upload_mb` | `5` | 上传大小上限（MB，1~50，重启生效） |
| `RESUME_OPT_LIMIT_MAX_CONCURRENT_PER_USER` | `limit.max_concurrent_per_user` | `3` | 每用户并发分析上限（1~10） |
| `RESUME_OPT_SEED_DEMO_RESUME` | `seed.demo_resume` | `false` | 是否创建演示数据（仅启动初始化） |
| `RESUME_OPT_ADMIN_USERNAME` | `seed.admin_username` | `admin` | 默认管理员用户名 |
| `RESUME_OPT_ADMIN_PASSWORD` | `seed.admin_password` | `Admin@123456` | 默认管理员初始密码（仅首次种子） |
| `RESUME_OPT_SECRET_KEY` | — | 无 | 主密钥（长度 ≥32）；未设置时读取/生成 `secret.key` |
| `RESUME_OPT_SECRET_KEY_PATH` | — | `secret.key` | 主密钥文件路径（可选） |
| `RESUME_OPT_COOKIE_SECURE` | — | 空 | 设为 `true` 时会话 Cookie 仅通过 HTTPS 发送 |
| `RESUME_OPT_CONFIG_FILE` | — | `config.json` | 配置文件路径（可选） |

### 2.3 方式三：config.json

复制 `config.example.json` 为 `config.json` 并按需填写（**不要把真实 Key 提交到版本库**，`.gitignore` 已排除 `config.json` 与 `secret.key`）。

```json
{
  "llm": {"base_url": "https://api.deepseek.com", "api_key": "sk-xxx", "model": "deepseek-chat"},
  "task": {"max_workers": 3, "max_retry": 3},
  "limit": {"max_upload_mb": 5, "max_concurrent_per_user": 3},
  "seed": {"demo_resume": false, "admin_username": "admin", "admin_password": "Admin@123456"}
}
```

> 安全提示：如果曾使用原型版本的 `config.json` 中的明文 Key，请到服务商控制台重置该 Key；新系统不会沿用原型明文 Key。

---

## 3. 功能使用指南

### 3.1 账号与个人中心

- 注册（用户名 3~20 位字母/数字/下划线/中文，邮箱唯一，密码 8~32 位且同时包含字母和数字）；
- 登录 / 登出（登录成功与注册成功会重建会话，防会话固定）；
- 个人中心：修改昵称、邮箱、求职意向；修改密码（需验证当前密码）。
- 被管理员禁用后，该用户的下一次请求立即失效并被踢出登录。

### 3.2 我的简历

- 新建简历（`/resumes/new`）：
  - 上传 `.txt` / `.docx` / `.pdf`（≤5MB，校验扩展名、文件头与内容，PDF 仅提取文本层，扫描件请改用粘贴）；
  - 或粘贴文本（20~20000 字）；同时提供文件与文本时以文件为准；
  - 上传解析成功后原始文件以 `<uuid>.<ext>` 保存在 `uploads/`（不对外暴露 URL），解析文本与结构存入数据库。
- 简历详情：查看当前版本全文、版本历史、最近 5 条分析；支持重命名、删除（软删除）、在线编辑生成新版本、恢复历史版本。
- 版本只追加不可变：编辑/采纳改写/恢复都会生成新的版本号，原版本始终可回看。

### 3.3 岗位模板

- 内置 6 个岗位模板只读展示，在发起分析时可选择自动带入岗位名与 JD；
- 「我的岗位」（`/jobs`）支持新增、编辑、删除，仅本人可见，同一用户下岗位名唯一。

### 3.4 发起分析与结果

1. 进入「发起分析」，选择简历与版本，选择岗位模板或手动填写目标岗位（1~100 字）与 JD（≤5000 字）；
2. 提交后异步执行，跳转进度页；页面每 1.5 秒轮询 `/api/analysis/<id>/status`，展示排队/分析中/完成/失败与耗时；
3. 任务限制：
   - 每用户同时进行中的任务最多 3 个；
   - 相同简历版本 + 岗位 + JD 在 10 分钟内已有分析时，会弹出确认页，确认后可继续提交；
   - 单个任务最多调用模型 2 次（首次 + 1 次自动重试）：网络/超时/上游 5xx 可重试；鉴权失败/限流/参数错误不重试；输出格式不合规会附带纠错提示重试一次；
   - 单任务总时限默认 180 秒，超时自动置失败。
4. 结果页展示：综合评分与等级、总体评价、四维雷达图与分项评价（岗位匹配度、经历表述、技能呈现、结构规范）、3~6 条优化建议、2~3 条经历改写示范；
5. 可勾选 1~3 条改写示范「采纳并生成新版本」：系统在被分析版本原文上精确全局替换所选 `original` 片段（未命中自动跳过），生成 `source='rewrite'` 的新版本；内容与最新版本一致时不重复生成；
6. 分析历史（`/history`）支持关键字、状态、评分区间、日期范围筛选与分页；失败任务可手动重试（不超过 `task.max_retry`）。

### 3.5 版本对比与分数趋势

- 版本对比（`/resumes/<id>/compare`）：选择任意两个版本，查看版本信息、综合评分差、四维雷达叠加与明细、行级文本 diff（相同行超过 6 行自动折叠）；
- 分数趋势（`/resumes/<id>/trend`）：按岗位查看历次成功分析的综合分与四维折线图。

### 3.6 导出简历

- 预览（`/resumes/<id>/export`）：选择启用模板与版本，A4 纸张预览；
- 「下载 Word」：服务端按模板样式生成 `.docx`（A4，中文字体、标题/边距/边框/列表样式由模板 JSON 驱动），文件名格式 `{标题}_v{版本号}_{YYYYMMDD}.docx`，同时提供 RFC 5987 中文文件名与 ASCII 回退名；
- 「导出 PDF」：浏览器打印对话框选择「另存为 PDF」（A4，已提供 `@media print` 样式）。

### 3.7 管理后台（仅 `role='admin'`）

- 看板：用户总数/今日新增/近 7 日新增、简历数、分析总数/成功/失败、平均分、近 7 日分析量柱状图、热门岗位 Top5；
- 用户管理：搜索/筛选、启用/禁用、重置密码（生成 12 位临时密码，flash 仅显示一次，不写日志）、查看用户详情；禁止禁用/重置管理员自身或其他管理员；
- 内容管理：简历/分析检索（按用户、标题/岗位、日期），查看简历原文与分析结果（均写审计日志），软删除内容；
- 岗位模板：新增/编辑/删除全局模板；内置模板不可删除仅可停用；被分析记录引用的模板删除时自动降级为停用；
- 简历模板：维护描述、状态、排序与 `style_config_json`（带必填字段校验与前端实时 JSON 校验）；
- 模型配置：分组展示各键当前生效值、来源与生效时机，保存即时生效；
- 提示词管理：当前启用版本编辑保存（新版本启用、旧版本保留）、历史版本查看、设为启用（以历史内容发布新版本）、恢复默认提示词；
- 操作日志：按用户名、动作、日期筛选，每页 20 条，只追加无删除入口；所有敏感信息自动脱敏。

---

## 4. 项目结构

```text
resume_optimizer/
├── app.py                      # create_app() 应用工厂 + 启动入口
├── requirements.txt
├── config.example.json         # 配置模板
├── config.json                 # 本地配置（.gitignore 排除）
├── secret.key                  # 主密钥（首次启动生成，.gitignore 排除）
├── resume.db                   # SQLite（WAL 模式，运行时生成）
├── uploads/                    # 上传原始文件 <uuid>.<ext>（非静态目录）
├── logs/                       # app.log / error.log（5MB×5 轮转）
├── blueprints/                 # 路由层：auth / main / resumes / analysis / export / admin
├── services/                   # 服务层：auth / resume / version / job / analysis / export / admin
├── core/                       # 公共能力层
│   ├── db.py  schema.sql  seed.py  config_manager.py  security.py
│   ├── logging_setup.py  llm_client.py  result_validator.py
│   ├── resume_parser.py  structure_parser.py  task_runner.py  utils.py
├── exporters/                  # resume_model.py（统一视图模型） / docx_exporter.py
├── templates/                  # base.html、_macros.html、auth/、main/、resumes/、analysis/、export/、admin/、errors/
├── static/
│   ├── css/style.css
│   ├── js/common.js  forms.js  progress.js  charts.js
│   └── vendor/echarts.min.js   # 本地化 ECharts
├── samples/                    # 示例简历：示例简历.txt / .docx / .pdf
└── tests/                      # pytest 单元测试、集成测试、并发测试
```

### 数据表（9 张）

`user`、`resume`、`resume_version`、`job_template`、`prompt_template`、`analysis`、`resume_template`、`system_config`、`operation_log`。完整 DDL 见 `core/schema.sql`（全部 `CREATE TABLE/INDEX IF NOT EXISTS`，可重复启动执行）。

---

## 5. 运行测试

```bash
cd resume_optimizer
python -m pytest -q
```

测试覆盖：

- **单元测试**（`tests/test_unit_core.py`）：`result_validator`（代码块/噪声/缺维度/未知维度/分数夹取/条数边界/纠错文案）、`structure_parser`（样例/标题变体/同名区块合并）、`resume_parser`（UTF-8/GBK/BOM、二进制 NUL、docx 段落+表格、pdf 正常/空白）、`utils`、`security`（加密/掩码/哈希/上传魔数/脱敏/开放重定向）、`config_manager`（优先级/扁平键/非法值回退/后台覆盖/掩码）、`llm_client`（401/403/429/400/5xx/超时/连接错误/响应格式异常分类）、`resume_model`（结构化/实时解析/原文兜底）、`docx_exporter`（两套模板生成并可重新打开）；
- **服务层测试**（`tests/test_services.py`）：版本编辑/恢复/回滚、采纳改写（部分命中/全部未命中/幂等/全局替换/权限）、`run_task`（格式纠错重试/网络重试/鉴权不重试/格式两次失败/提示词回退）、启动恢复与超时置失败竞态；
- **集成测试**（`tests/test_integration.py`，覆盖详细设计 INT-01 ~ INT-20 与 PRD TC-01 ~ TC-21 核心验收场景）：注册登录登出、禁用即时生效、CSRF、越权隔离、上传/粘贴与异常文件、岗位模板、异步分析全链路与状态 API、重复确认与并发上限、重试与失败文案、手动重试上限、采纳改写、编辑/恢复/版本对比/趋势、导出预览与 Word、管理后台全部功能、种子幂等与演示数据、启动恢复/超时、500 页面与响应头；
- **并发测试**（`tests/test_concurrency.py`）：多用户并发浏览、提交分析并执行任务，验证无数据库锁异常与数据串号。

---

## 6. 配置与运维

### 6.1 日志

- `logs/app.log`：INFO+，记录启动摘要、请求摘要（方法/路径/状态/耗时）、任务状态迁移、配置变更键名等；
- `logs/error.log`：ERROR+，记录未捕获异常堆栈、模型调用失败详情（脱敏）等；
- 日志与 `operation_log.detail` 均通过正则与当前已知 Key 替换进行脱敏，不记录密码、API Key 与简历正文。

### 6.2 数据备份

备份以下内容（建议停服后执行，或先执行 SQLite checkpoint）：

```sql
PRAGMA wal_checkpoint(TRUNCATE);
```

- `resume.db`（以及 WAL 模式下的 `resume.db-wal` / `resume.db-shm`）
- `uploads/`
- `secret.key`（丢失将导致 `system_config` 中加密的 API Key 无法解密，需要重新在后台填写）
- `config.json`（如使用）

### 6.3 部署约束与安全建议

- 当前为**单进程**架构（线程池 + 巡检线程 + 进程内配置缓存）：请勿使用多 worker WSGI 部署，否则会重复创建线程池/巡检线程并导致配置缓存不一致；
- 默认仅监听 `127.0.0.1:5000`，如通过反向代理对外提供服务，请启用 HTTPS 并设置 `RESUME_OPT_COOKIE_SECURE=true`；
- 生产环境建议通过环境变量注入 `RESUME_OPT_SECRET_KEY`，并限制 `secret.key`、`config.json` 文件权限（Linux 下 `chmod 600`）；
- 简历文本会发送至管理员配置的大模型服务商（超长按 `llm.max_resume_chars` 截断），新建简历页与分析页已固定展示隐私提示；
- 上传文件仅接受 `.txt/.docx/.pdf`，先校验大小、扩展名与文件头，解析在内存完成，入库成功后才落盘为 UUID 文件名；`uploads/` 不注册为静态目录。

### 6.4 常见问题

| 现象 | 排查/处理 |
| --- | --- |
| 任务失败提示「模型服务未配置，请联系管理员」 | 管理员进入后台「模型配置」填写并保存 API Key，或设置 `RESUME_OPT_LLM_API_KEY` 后重启 |
| 任务失败提示「模型服务鉴权失败」 | 检查 API Key 是否正确/已重置，或接口地址是否匹配 |
| 解析提示「内容过短」 | 扫描版 PDF 无文本层，请改用可复制文本的 PDF/Word 或直接粘贴简历文本 |
| 解析提示「文本文件编码无法识别」 | 将 txt 另存为 UTF-8 后重新上传 |
| 页面提示「页面已过期，请刷新后重试」 | CSRF 令牌失效（会话已重置或页面过期），刷新页面后重试 |
| 修改 `task.max_workers` / `limit.max_upload_mb` 未生效 | 这两项需重启服务生效；其余模型/提示词配置保存后即时生效 |
| 更换 `secret.key` 后后台显示「未配置」 | 旧密文无法解密，请在后台重新保存 API Key（日志中会有解密失败记录） |
