# AstrBot 森空岛移植差异与上游合并保留清单

本文记录 `astrbot_plugin_skland` 相对本地 `nonebot-plugin-skland` 的实际代码差异，供后续移植上游更新时逐项合并、验收。**更新目标是“上游业务能力 + AstrBot 适配 + 本地扩展”；同步脚本检查通过，只代表其有限清单一致，不能代替完整功能对照。**

## 1. 对照基线与记录范围

| 项目 | 本次对照内容 |
| --- | --- |
| 记录日期 | 2026-09-10 |
| AstrBot 项目 | `D:\Projects\Python\astrbot_plugin_skland` |
| AstrBot 版本 / HEAD | v2.2.0 / `89b0aceb6bb57b0a493fa4d1682176f541e769f0` |
| 上游项目 | `D:\Projects\学习项目参考\nonebot-plugin-skland` |
| 上游版本 / HEAD | 0.7.1 / `0ac997a99d41e5d7fa36ae37e772ec919a210419` |
| 上游工作区 | 本次检查无未提交改动 |
| 对照方法 | 本地源码、规范化后的 Python AST 差异、模板/资源内容比较、现有测试；未查询远程最新版本 |

本项目对照的是 **HEAD 加当前工作区改动**。开始检查时 Git 标记了 6 个修改文件；排除换行差异后的实质未提交变更在以下 4 个文件，已纳入本文：

- `skland/service.py`：检查实时干员与目录的差异，必要时强制刷新；多角色先收集角色卡，再统一校验目录。
- `skland/operator_snapshot.py`：拒绝导出空职业字段，并去除职业字符串首尾空白。
- `tests/test_multi_role_snapshot.py`：目录缺失后的强制刷新与刷新后仍缺失的测试。
- `tests/test_operator_snapshot.py`：空职业拒绝导出测试。

另两个被 Git 标记的文件是 `skland/schemas/arknights/game_data.py`、`skland/schemas/arknights/operators.py`；本次相对 HEAD 未发现实质文本变更。它们相对上游的本地扩展仍须保留，见 D04。仅检出上面的 AstrBot HEAD，不能重现 D05 中的全部行为。

本次没有修改业务源码、测试或上游仓库。文中“保留”指后续合并应维护的行为契约；第 6 节单列的限制不应固化成必须保留的缺陷。

## 2. 功能对照总览

| 功能 | 上游 0.7.1 | AstrBot 当前实现 | 分类 / 详细记录 |
| --- | --- | --- | --- |
| token / cred / 扫码绑定、凭证刷新 | 已有 | 移植至独立 Service；重复绑定直接更新 | 适配与行为变化，D01、D08、D09 |
| 私聊和群聊的凭证命令权限 | 手动 bind 限私聊；扫码 handler 没有同样的私聊限制 | bind / qrcode / unbind 统一限制为私聊或白名单群 | 本地权限策略，D01 |
| 方舟、终末地角色卡与签到 | 已有 | 保留核心能力，改用 AstrBot 命令、发送与 SQLite | 适配，D02、D09、D10 |
| 多角色绑定 | 已有角色列表及默认角色 | 角色主键增加区服维度，并新增全部方舟角色快照导出 | 本地扩展，D02、D03 |
| 干员 Box 自然筛选、图鉴、排序 | 已有 | 复用筛选模型；改为按指定页查询 | 继承加交互变化，D06 |
| 干员技能、模组展示 | 已有 | 补足模组身份字段、目录外实时模组、跨插件 DTO | 本地扩展，D03、D04 |
| 本体 / 异格身份关系 | 无本文所述快照契约 | 读取官方 `spCharGroups`，导出关系及完整性标记 | 本地扩展，D04 |
| 新干员目录缺失 | Roster 模型可构造 fallback 干员 | Service 增加目录刷新及职业完整性检查 | 本地未提交改动，D05 |
| ArkCard TTL / LRU / 并发请求合并 | 已有 | 改为独立缓存，使用本地 owner 与区服 UID 键 | 适配，D09 |
| 头像二维码卡片 | 已有 | 提取为独立模块；QQ 官方取得回执并在绑定成功后撤回 | 继承加平台适配，D08 |
| QQ 官方图片压缩 | 无独立对应模块 | 按尺寸、字节数、质量处理 JPEG，二维码保持 PNG | 本地扩展，D07 |
| 肉鸽总览与详情 | 回复指定消息，读取 Argot 数据 | SQLite 保存最近查询，直接发送“战绩详情” | 交互变化，D09 |
| 线索板 | 回复角色卡发送 `clue` | 显式 `/sk clue` 查询自己的默认方舟角色 | 交互变化，D09 |
| 双游戏抽卡及小黑盒导入 | 已有 | 改写持久化、抓取与分页编排；保留统计模型 | 适配与局部变化，D11 |
| 终末地联合寻访、武器池拼写兼容 | 已有 | 保留 `joint`、`weapon` / `wepon` 分类等能力 | 上游共有能力，不能误记为本地原创 |
| 自动签到 | 两个固定 cron，00:15 / 00:20 | 默认关闭；可配置统一时间，顺序执行双游戏 | 行为变化，D09 |
| 自定义快捷指令、背景来源、消息反应 | 已有 | 部分未移植 | 功能缺口，见第 6 节 |

内容比较结果：两个核心包共有 323 个同路径文件，291 个内容一致、32 个不同；AstrBot 包另有 14 个独有文件，上游包另有 29 个文件。统计排除了运行缓存和 `__pycache__`，文本忽略 CRLF / LF 差异；**文件数量不能等同于功能增删数量**，因为大量上游模块已拆分或合并。

- `resources/templates/`：15 个文件全部一致，包括 Jinja 模板及 `index.css`。
- `resources/images/`：249 个文件全部一致。
- `resources/fonts/`：3 个文件全部一致。
- `schemas/`：46 个文件，23 个一致；其余包含导入、格式、Pydantic 适配和少量业务字段扩展。
- `api/login.py` 的主要差异是格式和导入顺序；`api/dId.py` 内容一致。没有证据表明本地重新设计了森空岛登录、签名或接口协议。

## 3. 模块对应关系：上游改哪里，本地检查哪里

上游路径均相对于 `nonebot_plugin_skland/`；本地路径相对于本仓库根目录。文件名变化不代表相关功能消失。

| 上游模块 | 本地对应模块 | 合并关注点 |
| --- | --- | --- |
| `__init__.py`、`matcher.py`、`extras.py` | [main.py](main.py)、[metadata.yaml](metadata.yaml) | 命令注册、帮助、参数解析、管理员检查 |
| `hook.py`、`tasks.py` | `main.py` 的 `initialize` / `terminate` / `_daily_sign_loop` | 启停、缓存加载、定时任务取消 |
| `config.py` | [_conf_schema.json](_conf_schema.json)、[skland/config.py](skland/config.py)、`main.py.initialize` | 配置名、默认值、范围校验、运行路径 |
| `model.py`、`db_handler.py`、`migrations/` | [skland/models.py](skland/models.py)、[skland/store.py](skland/store.py) | DTO、SQLite 表结构、迁移、隔离与去重 |
| `commands/bind.py` | `main.py`、[skland/access.py](skland/access.py)、[skland/service.py](skland/service.py)、[skland/qrcode_card.py](skland/qrcode_card.py)、[skland/qq_message.py](skland/qq_message.py) | 凭证权限、重复绑定、扫码图与撤回 |
| `commands/char.py` | `main.py._char_update`、`SklandService.sync_characters` | 多角色、默认角色、缓存失效 |
| `commands/card.py`、`commands/endfield/card.py` | `main.py._card_result`、`SklandService.card` | 目标账号解析、默认角色、终末地显示选项 |
| `commands/box.py` | `main.py`、[skland/box_pagination.py](skland/box_pagination.py)、`SklandService.operator_roster` | 页码与目标 ID 的歧义、每次只渲染一页 |
| 无对应公开接口 | [skland/operator_snapshot.py](skland/operator_snapshot.py)、`main.py.export_arknights_operator_snapshot(s)`、`SklandService.operator_rosters` | 供助战表等插件调用的稳定快照契约 |
| `player_data.py` | [skland/card_cache.py](skland/card_cache.py)、`SklandService.card` | TTL、LRU、并发合并、区服键、失效代际 |
| `commands/arksign.py`、`commands/endfield/sign.py` | `main.py._sign_command`、`SklandService.sign` / `sign_all_accounts` | 用户 / 全体权限、签到结果存储 |
| `commands/rogue.py` 与 Argot | `SklandService.rogue` / `rogue_detail`、`SklandStore.rogue_cache`、`main.py` | 最近查询上下文、查询他人后的详情 |
| `commands/gacha.py`、`commands/endfield/gacha.py`、`utils.py` 的抓取/分组/导入函数 | `SklandService`、[skland/gacha.py](skland/gacha.py)、`main.py._page_ranges` | 游标终止、分类、范围切片、数据库字段 |
| `data_source.py`、`download.py`、`commands/sync.py` | [skland/resourcesync.py](skland/resourcesync.py)、`main.py` 的 sync 分支 | 本地缓存、官方表、PRTS、下载并发与覆盖语义 |
| `render.py` | [skland/cards.py](skland/cards.py) | 八类业务图片的渲染参数；抽卡函数签名不同 |
| `image_cache.py`、`nonebot_plugin_htmlrender` | [skland/image_cache.py](skland/image_cache.py)、[skland/renderer.py](skland/renderer.py) | 浏览器、模板环境、就绪等待、响应缓存 |
| `UniMessage` / `CustomNode` 发送 | `main.py._image_result`、[skland/image_output.py](skland/image_output.py) | 原生图片字节、QQ 压缩、顺序发送 |
| `api/`、`schemas/`、`filters.py`、`resources/` | `skland/` 下同名路径 | 业务更新优先复用；保留框架替换和 D04 / D12 扩展 |

注意：本地 [skland/render.py](skland/render.py) **不是上游渲染文件的等价替换**。它现在仅提供 `ArkCard` 懒计算属性需要的时长格式化函数；真正的图片渲染入口是 `cards.py`。

该时长工具也有显示差异：本地将负数钳制为 0、短时长显示秒、长时长累计为小时；上游 filters 的同名函数以天 / 小时 / 分钟表示。合并时要检查实际调用方，不能仅按函数名判定实现一致。

## 4. 必须保留或明确迁移的本地改动

### D01 — AstrBot 入口、身份与权限

依据：`main.py`、`skland/access.py`、`_conf_schema.json`。

- 用 `Star`、`@filter.command`、`AstrMessageEvent`、`GreedyStr`、`MessageChain` 替代 NoneBot 的 Matcher、Alconna、UserSession 和 UniMessage。主命令仍为 `skland` / `sk`。
- 账号归属键为 `event.get_platform_id() + ':' + event.get_sender_id()`；目标 @ 或数字用户 ID 也使用同一平台实例前缀。它不同于上游 `nonebot-plugin-user` 的整型用户 ID，不能直接套用上游数据库关联键。
- `CredentialCommandAccessPolicy` 统一控制手动绑定、扫码、解绑：私聊允许；群聊须匹配 `credential_group_whitelist` 中的群 ID 或 `unified_msg_origin`，空白名单不开放群聊。
- 全体签到、全体签到状态、全体角色更新、资源同步走 AstrBot 管理员检查。
- 增加独立“扫码登录”入口。`ef`、`zmd` 在本地均有注册，但上游本就有这两个快捷名，不能归为新增业务能力。

合并要求：把上游新增命令的业务接入本地分发与权限流程；保留 `GreedyStr` 接收完整参数的签名。`tests/test_commands.py`、`tests/test_access.py` 提供基础检查。

### D02 — 独立 SQLite、多角色主键及旧库升级

依据：`skland/store.py`、`skland/models.py`、`SklandService.sync_characters`。

- 使用 `aiosqlite` 取代 NoneBot ORM / SQLAlchemy / Alembic，数据库位于 AstrBot 插件数据目录的 `skland.sqlite3`。
- 五张表为 `accounts`、`characters`、`sign_results`、`gacha_records`、`rogue_cache`；用户隔离使用字符串 `owner_id`。
- `characters` 主键为 `(owner_id, uid, role_id, app_code, channel_master_id)`。官服 / B 服即使 UID 相同也可分别保存。空 `role_id` 在存储时归一化为 `''`，读回为 `None`。
- `_migrate_characters_primary_key()` 识别本地旧四列主键，通过事务建新表、复制、替换，保留记录；未知主键结构会报错。它只迁移 **AstrBot 旧库**，不是 NoneBot 数据库自动导入工具。
- 同步角色时处理 `binding.roles`，保留 `roleId`、`serverId`、默认角色信息；整体替换该 owner 的角色列表后使角色卡缓存失效。
- 解绑在同一次数据库连接事务中清除账号、角色、签到结果、抽卡记录、肉鸽缓存，再使内存角色卡缓存失效。
- 抽卡去重主键增加 owner 维度：`(owner_id, char_uid, app_code, gacha_ts, pos)`；同一游戏角色被不同平台用户绑定时，各自保存记录。

合并要求：上游新增持久化字段应同步改动本地 DTO、建表、读写和已有数据库的迁移流程；不能直接复制上游 `model.py` / migrations。保留 `tests/test_store.py` 中区服区分、旧表迁移和解绑清理场景。当前签到及抽卡表的区服限制见第 6 节。

### D03 — 对外干员快照接口与 DTO v2

依据：`main.py.export_arknights_operator_snapshot` / `export_arknights_operator_snapshots`、`SklandService.operator_rosters`、`skland/operator_snapshot.py`。

这是当前上游没有的独立接口，供助战表等插件联动：

```python
async def export_arknights_operator_snapshot(owner_id: str) -> dict: ...
async def export_arknights_operator_snapshots(owner_id: str) -> list[dict]: ...
```

- 单数接口保留默认方舟角色兼容行为；复数接口导出该 owner 下 **全部已绑定方舟角色**，包括官服和 B 服。
- 任一角色读取或构建失败时整个接口失败；不能悄悄返回部分列表，使调用方误以为角色或干员被删除。
- 仅导出已拥有干员。DTO 不包含 token、cred、数据库 Account 或原始角色卡。
- `schema_version=2`；`snapshot_at` 为带时区的 ISO 时间，默认 UTC。它记录 DTO 构建时间，数据仍可能来自 120 秒角色卡缓存，不能当作 API 实时抓取时间。

| 字段 | 当前契约 |
| --- | --- |
| `role` | `uid`、`nickname`、`server_id`、`server_name` |
| `operators[].char_id` / `name` / `profession` | 稳定干员 ID、名称、职业显示值；当前职业为目录中的中文职业名，不能为空 |
| `rarity` | 目录的 0–5 转为外部 1–6 |
| `evolve_phase` / `level` | 精英阶段、等级 |
| `potential_rank` | 保留森空岛 API 的 0–5；不要套用 Box 展示的潜能 1–6 |
| `skills[]` | `skill_id`、从 1 开始的 `skill_index`、`mastery_level`；按实际技能顺序与数量输出，不补齐或截断成三项 |
| `modules[]` | `module_id`、`module_name`、`type_code`、`type_icon`、`level`；只输出已解锁模组，不限制为三项 |
| `variant_group_id` | 可选，来自官方异格分组；未知时省略 |
| `variant_metadata_complete` | 本次异格关系是否完整；不能把未知关系默认为完整 |

合并要求：保留两个公开方法、字段语义和失败语义。若上游字段或算法发生变化，先在内部转换成此 DTO；破坏性调整须同步版本和联动调用方。调用方通过 AstrBot 注册插件取得当前激活实例，不应直接读取 SQLite 或内部 Service。检查 `tests/test_operator_snapshot.py`、`tests/test_multi_role_snapshot.py`。

### D04 — 干员 Schema 中的模组身份与官方异格分组扩展

依据：`skland/schemas/arknights/game_data.py`、`skland/schemas/arknights/operators.py`、`skland/resourcesync.py`、`tools/sync_upstream.py`。

这些改动混在可同步的上游文件里，最容易被目录覆盖丢失：

1. `OperatorCatalogModule` 新增 `module_name`、`type_code`，从官方模组表的 `uniEquipName`、`typeName2` 读取。
2. `OperatorModule` 新增 `module_id`、`name`、`type_code`。合并实时 `equipmentInfoMap` 与本地目录；缺少类型代码时可从图标后缀识别 X / Y / D / Delta，Delta 归一为 `D`。
3. 构建模组时按 ID 去重，并继续合入角色卡中“已经上线但旧目录尚未包含”的模组。原始 `original` 模组不作为扩展模组输出；快照还会过滤未解锁项。
4. `OperatorCatalogEntry` 新增 `variant_group_id`；`OperatorCard` 暴露同名属性。
5. `OperatorCatalog.from_game_tables()` 增加可选 `char_meta_table` 参数，通过官方 `spCharGroups` 建立身份关系。职业 patch 形态可继承 base ID 的分组，不根据中文名称猜本体 / 异格关系。
6. `GameDataRepository.SYNC_FILES` 在原六张表之外增加 `char_meta_table.json`。旧缓存缺少此表仍能载入；结构损坏或 `spCharGroups` 无效时忽略该可选表。即使游戏版本号相同，也会尝试补齐缺失的表。
7. `variant_groups_loaded` / `variant_groups_checked` 区分目录关系是否完整及是否仍需加载；目录全部有官方分组，且导出项也都有关系时，DTO 的完整性标记才为真。离线降级不应伪造完整性。

合并要求：这是一组跨 Schema → 资源加载 → Service → 快照的联动改动。只保留 DTO 字段而漏掉上游数据输入，会产生空值或错误的完整性结论。同步器的 `_apply_operator_snapshot_extensions()` 已为两个 Schema 文件提供精确锚点叠加；更新这两个文件时应同步维护叠加规则。验证见 `tests/test_operator_snapshot.py`、`tests/test_resourcesync.py`。

### D05 — 实时干员与目录的一致性检查（含未提交改动）

依据：`SklandService._ensure_operator_catalog`、`_catalog_gaps`、`operator_roster` / `operator_rosters`、`build_operator_snapshot`。

- 先读取实际角色卡，检查其中每个 `charId` 在目录是否存在、职业是否非空。
- 目录为空或异格数据尚未检查时先正常加载；仍发现实时干员缺口时调用 `game_data.load(force=True)`。
- 强制刷新后仍缺失职业信息则明确报错，并提示执行资源更新，不导出空职业快照。
- 多角色路径先收集全部角色卡，再检查它们合并后的干员集合，最终用同一份目录构造各角色 Roster。
- DTO 构建器再次检查职业字段，为直接调用构建器的路径兜底。

合并要求：上游 Roster 模型原有的新干员 fallback 仍在，但当前本地 Service 入口对缺少目录职业的数据更严格；这会影响 Box 和快照，不只影响联动接口。合并时须保留此数据完整性约束，或用等效可靠的数据源替代。新增回归测试在 `tests/test_multi_role_snapshot.py`、`tests/test_operator_snapshot.py`。

### D06 — Box 从自动发送全部页面改为指定页查询

依据：`main.py` 的 box 分支、`_box_target_owner`、`_box_arguments`、`skland/box_pagination.py`。

- 上游将筛选结果分块后渲染全部页；QQClient 合并转发，其他平台逐图发送。本地默认只渲染第一页，一次命令只发送所选页面。
- 页码从 1 开始，支持裸数字及 `页` / `页码` / `page` / `范围` 标记；验证非正整数、冲突页码、超出范围，返回页数和干员总数提示。
- **Box 中裸数字含义已改变**：`/sk box 2` 是第 2 页，不是用户 ID。查他人用 @，或 `用户` / `user` / `--user` / `--target` / `目标` 加平台数字 ID。
- 继续共用 `OperatorRosterQuery.from_input()` 解析自然筛选词和高级参数，保留同维度 OR、跨维度 AND、冲突拒绝等上游规则。
- 本地固定使用无外部背景的 Box 卡片；每页默认 16 名干员，仍使用上游 706px 四列模板。

合并要求：不能把上游自动全量分页循环覆盖回来；不能让裸数字重新被目标账号解析吞掉。检查 `tests/test_box_pagination.py`、`tests/test_commands.py`、`tests/test_operator_roster.py`。当前对高级参数中纯数字值的歧义见第 6 节。

### D07 — QQ 官方图片输出适配

依据：`skland/image_output.py`、`main.py._image_result`。

- 图片通过 `Image.fromBytes` 发送；通用业务渲染之后才进入平台输出策略。
- 对 `qq_official`：PNG 转 JPEG；图片超长边或字节限制时缩放、降低质量，仍超限则报错。透明区域转换为白色背景。
- 默认目标为 4 MiB、最长边 4096px、JPEG 初始质量 88；逐步降低质量后再缩小尺寸，最多循环 10 次。
- 非 QQ 平台保持原始字节；二维码保持 PNG。本地扫码路径直接发送二维码 PNG，压缩器也对 `purpose='qrcode'` 留有豁免。
- 输出日志记录格式、尺寸、大小等诊断信息。

合并要求：新的上游图片功能也应经过统一 `_image_result`，保留二维码例外；这些配置是插件策略值，不是对 QQ 平台接口上限的永久声明。检查 `tests/test_image_output.py`。

### D08 — 扫码卡片提取、回执和成功后撤回

依据：`skland/qrcode_card.py`、`skland/qq_message.py`、`main.py._qrcode_login`。

- 头像下载校验与二维码合成移自上游 0.7.1，并非本地新发明：HTTP(S) URL 校验、禁止字面本地地址与带凭证 URL、2 MiB / 400 万像素限制、下载失败无头像降级。
- 保留二维码 M 级纠错、4 模块静区、原始黑白点阵；头像和背景绘制在二维码外侧。
- 本地从消息原始 author 读取头像 URL，以发送者名称提示扫码；新增“扫码登录”别名与 D01 权限。
- QQ 官方通过 `send_with_receipt()` 获取返回消息 ID，并记录群 `group_openid` 或 C2C `user_openid`。绑定成功后仅撤回相应二维码消息，撤回失败不影响成功结果。
- 当前回执桥接依赖 AstrBot QQ 事件的 `_post_send` / `send_buffer`；不具备该能力时退回 `event.send` 并记录无法自动撤回。
- 上游在轮询结束后尝试撤回，包含超时场景；本地目前仅 QQ 官方绑定成功后撤回，超时路径和其他平台不等价。

合并要求：保留对准确消息 ID 和场景的追踪，以及撤回失败降级。升级 AstrBot 时单独检查这层私有接口兼容性。验证见 `tests/test_qq_message.py`、`tests/test_qrcode_card.py`、`tests/test_commands.py`。

### D09 — Service、缓存、签到和查询上下文重写

依据：`skland/service.py`、`skland/card_cache.py`、`skland/store.py`、`main.py`。

- `_with_refresh()` 统一处理授权错误：`UnauthorizedException` 刷新 cred token，`LoginException` 使用保存的 access token 换取新 cred；先存库再重试。缺少 access token 时给出明确错误。该逻辑替代上游依赖消息与 ORM 会话的刷新装饰器。
- `bind()` 对已有账号直接 upsert；传入 cred 时保留该 owner 原有 access token。上游手动更新已有绑定需要 `bind -u`，本地不需要此开关。
- `ArkCardCache` 保留绝对 TTL、LRU、同键并发合并、`asyncio.shield`、owner 失效代际。Service 缓存 subject 为 `server_id:uid`，与 owner / generation 一同组成键；绑定、解绑、同步角色后失效。
- 缓存命中时不再触发 API 读取；实际读取在 loader 中通过 `_with_refresh()` 完成。上游缓存键还显式包含账号 ID、app_code、role_id，本地缓存当前专用于方舟，不能无条件推广到其他游戏。
- 所有经 `sign()` 执行的手动或自动签到结果都写 SQLite，并记录更新时间；上游 status 主要读取全体 / 定时签到生成的 JSON 缓存。本地保存的是每角色最近结果，不是签到历史流水。
- 自动签到默认关闭；开启后按服务器本地时间的同一配置时刻，依次执行方舟、终末地。插件卸载时取消任务，不保留上游两个独立 cron 的时间差。
- `rogue()` 将最新战绩写入 `rogue_cache`，`rginfo` 直接读取，无须回复消息。查询他人时也把本次结果存为命令发起者的最近上下文，便于继续看详情；该缓存不按群或消息 ID 分隔，也没有 Argot 的 300 秒到期行为。
- `/sk clue` 重新读取自己的默认方舟角色卡；不再读取某张已回复角色卡内保存的线索数据。

合并要求：保留账号隔离、刷新后及时落库、失效代际和显式查询流程；上游的新重试逻辑可以引入 Service，但不能引回 UniMessage 或 ORM。验证包含 `tests/test_card_cache.py`、`tests/test_store.py`；真实凭证刷新、定时任务和完整消息交互仍需集成验收。

### D10 — 本地渲染运行时与渲染入口拆分

依据：`skland/renderer.py`、`skland/cards.py`、`skland/image_cache.py`、`skland/config.py`。

- 移除 `nonebot_plugin_htmlrender`，直接使用 Jinja2 + Playwright；浏览器懒启动并复用，每次渲染新建 BrowserContext。
- 支持配置浏览器路径，并尝试 Playwright Chromium、Windows Edge / Chrome；插件终止时关闭浏览器。
- HTML 写入插件数据目录 `render/` 的临时文件，注入本地资源 base URI；完成后关闭上下文并清理临时 HTML。
- Box 保留上游字体 / 图片就绪等待、706px 视口、1.5 倍缩放、JPEG 90 默认值。其余渲染保留各业务模板参数。
- `cards.render_operator_roster()` 显式注入本地模板所需过滤器；`render_gacha_history()` 改为接收本地 `Character`，再提取昵称和区服传给模板。
- 图片缓存从上游的 htmlrender 包装器拆为 `collect_missing_images` / `write_cached_image` 与 renderer 响应监听；成功图片响应原子落盘，限制为指定 hycdn portrait 路由，不为缓存额外发请求。
- `configure_paths()` 将运行数据根设为 AstrBot 插件目录；不能退回 `nonebot-plugin-localstore`。但 `filters.py` 的路径快照仍有待修正项，见第 6 节，不能宣称全部缓存路径已经正确联动。

合并要求：上游 `render.py` 更新应移到本地 `cards.py`，保留浏览器和图片发送适配；本地 `render.py` 的时长工具仍被 `ArkCard` 属性使用，不能按同名文件覆盖。检查 `tests/test_renderer.py`、图片输出和模板兼容测试。

### D11 — 资源同步与抽卡流程的本地编排

依据：`skland/resourcesync.py`、`skland/service.py`、`skland/gacha.py`、`main.py._page_ranges`。

- 上游启动时尝试更新游戏数据；本地初始化只 `load_cached()`，按查询需要或资源更新命令联网加载。官方基础表逐文件临时写入后替换；已有基础缓存时网络失败可回退，并补充 D04 的可选异格表。
- PRTS 分页抓取和元数据补全沿用上游能力；本地校验目录覆盖率至少约 75%，再写快照。与上游显式 `refresh_metadata=True` 不同，本地只在强制同步、有表下载或没有元数据时刷新，因此同版本 `sync --data` 不一定刷新 PRTS，使用 `--force` 才能保证进入刷新分支。
- 图片同步改用 GitHub 递归 tree，下载 avatar / portrait / skill，最多 16 并发。默认跳过已有文件；`force` 或 `update` 任一为真即覆盖。本地未保留上游图片版本相同时提前返回的行为；上游 `force` 仅跳过版本检查，是否覆盖另由 `update` 控制。
- 方舟按类别逐一抓取、按游标连续翻页；终末地五种池类型并发抓取，各类型内部顺序翻页。两个循环均记录已见游标，重复时停止。上游对应工具存在更并发的翻页实现，不能直接复制调用编排。
- 终末地保持默认读抽卡缓存、`-u` 更新；限定 / 联合 / 武器池 UP 信息优先使用本地池表，缺失时请求 Content API，失败时保留基础统计。
- `main.py._page_ranges()` 为双游戏统一产生切片，本地逐页渲染并发送，未移植 QQClient 合并转发。方舟“方舟抽卡记录”快捷命令不再隐含上游的 `-l 3`。
- 小黑盒导入继续检查默认角色 UID、按卡池时间范围匹配、未知池回退、记录去重。本地实际保存的干员名称也将“麒麟X夜刀”替换成“麒麟R夜刀”；上游转换函数虽计算了替换变量，写入 `char_name` 仍使用原始名称。

合并要求：上游新增池类型或字段，应贯通 API / Schema、抓取列表、DTO、SQLite、分组、模板和分页。联合寻访、免费抽、武库配额、`wepon` 兼容本就是当前上游能力，应继续随上游修正统计逻辑。现有检查见 `tests/test_gacha_data.py`、`tests/test_upstream_compat.py`、`tests/test_resourcesync.py`。

### D12 — 去除 NoneBot 依赖与额外 Schema 字段

依据：`skland/api/request.py`、`skland/exception.py`、`skland/schemas/`、`requirements.txt`。

- `nonebot.compat.model_validator` 改用 Pydantic；`type_validate_python` 改用 `TypeAdapter.validate_python`；NoneBot logger 改为标准 logging；API 使用本地 dataclass `Character`。
- 异常统一继承本地 `SklandError`，不再继承 NoneBotException；主入口统一捕获并转为用户可读消息。
- `ArkCard` 的两个 after validator 和方舟抽卡称号 after validator 改为实例方法。当前还有两个上游风格的 classmethod after validator，见第 8 节的弃用警告，不要误认为全部迁移完毕。
- `ArkCard.inject_uniequip_uris()` 不再导入 filters，改为直接构造模组图标 URI，需与后续资源地址更新一起检查。
- `schemas/endfield/gacha/base.py` 的 `EfWeaponGachaItem` 相对上游增加必填 `kind`、`nameText` 字段。这是实际差异，但当前离线测试未证明所有武器 API 返回都包含它们；未来协议变化时应复核兼容性，不能机械保留“必填”约束。
- 本地依赖声明明确使用 Pydantic v2（`>=2.10.0,<3.0.0`）及独立 aiosqlite、Jinja2、Playwright；不继承上游的 NoneBot 插件依赖和兼容层。

## 5. 配置迁移清单

上游配置放在 `skland` 作用域中，常见环境变量名为 `skland__...`；本地通过 AstrBot WebUI 的 `_conf_schema.json` 提供扁平字段，`main.py.initialize` 再写入 RuntimeConfig。

| 配置项 | AstrBot 运行默认值 | 相对上游的处理 |
| --- | --- | --- |
| `auto_sign` | `false` | 新增开关；上游加载时注册定时任务 |
| `auto_sign_hour` / `auto_sign_minute` | `0` / `15` | 新增统一时间配置；本地小时 / 分钟钳制到合法范围 |
| `credential_group_whitelist` | `[]` | 新增凭证命令群白名单 |
| `browser_executable` | 空字符串 | 新增浏览器查找配置 |
| `github_proxy_url` / `github_token` | 空字符串 | 保留上游能力 |
| `endfield_background_simple` | `false` | 保留 |
| `gacha_render_max` / `ef_gacha_render_max` | `30` / `5` | 与当前上游一致；下限 1 |
| `render_timeout` | `180000` 毫秒 | 保留；下限 1 |
| `ark_portrait_cache_enabled` | `false` | 保留，上游已有 |
| `ark_card_cache_ttl` / `ark_card_cache_max_entries` | `120` 秒 / `64` | 保留；下限 1 |
| `roster_render_max` | `16` | 保留单页容量，但本地只返回所选页 |
| `roster_render_format` / `roster_jpeg_quality` | `jpeg` / `90` | 保留；格式非法回退 JPEG，质量范围 1–100 |
| `qq_image_max_bytes` / `qq_image_max_side` / `qq_image_jpeg_quality` | `4194304` / `4096` / `88` | 新增 QQ 输出策略；分别下限 1024、256，质量范围 1–100 |
| `background_source` / `rogue_background_source` | 无 | 未移植背景来源选择及自定义源 |
| `argot_expire` | 无 | 显式命令及 SQLite 最近查询替代 Argot |
| `check_res_update` | 无 | 未移植启动自动检查图片资源的开关 |

注意 `skland/config.py` 的 dataclass 内 `gacha_render_max` / `ef_gacha_render_max` 初值仍为 `3` / `3`；正常插件初始化会按 WebUI 默认覆盖为 `30` / `5`。分析运行默认值时应同时检查配置 Schema 与初始化代码。

## 6. 未移植能力、语义差异与当前待核对项

这些内容不应被写成“本地独有优化”。后续若补齐，可更新本节和回归检查。

| 项目 | 当前事实与合并时的处理 |
| --- | --- |
| Alconna 动态快捷指令 | 本地没有 `--shortcut` 增删、列举及 `shortcut.db` 持久化，只有代码中注册的快捷指令 |
| 背景来源与暗语 | 没有 CustomSource / 目录随机背景 / Lolicon 选择，也没有回复 `background` 查看原图；本地使用内置背景 |
| QQClient 合并转发及消息反应 | 没有移植 CustomNode、reference 和 `send_reaction`；普通图片发送路径与 QQ 官方适配是另一个实现 |
| 快捷命令的附加参数 | 本地六个主题肉鸽快捷 handler、两个终末地抽卡快捷 handler 未接收 `GreedyStr`；不能依 README 的示例假定它们传递范围或数字目标，需改用 `/sk rogue ...`、`/sk efgacha ...`。@ 消息段仍由统一目标解析处理 |
| Box 数字参数 | 页码解析在高级筛选解析之前遍历所有 token，因此 `--rarity 6`、`--potential 6` 等纯数字值可能被识别为页码，导致筛选参数缺值。当前用自然词 `6星`、`潜6` 可避开；以后修复须保持“裸数字页码 + 显式目标用户”契约 |
| 方舟抽卡负数 begin | 上游使用 Python 切片，并说明 `-b -3` 用法；本地把负 begin 钳为 0，不是倒数三个卡池，不能声称参数完全兼容 |
| 线索与战绩的上下文 | `/sk clue` 只读取自己的默认角色；战绩详情取 owner 最近查询，不是所回复消息，也不按群分开。需要历史消息上下文时须另行设计 |
| 扫码超时撤回 | 本地只在 QQ 官方绑定成功后撤回；超时及其他平台不会按上游行为自动撤回 |
| 多服支持的边界 | 角色表和 ArkCard 缓存包含区服，但签到结果键仍用 `(game, owner_id, nickname)`，同 owner 同名角色可能覆盖；抽卡主键未含区服或 role_id。不能据 D02 宣称全链路多服管理已完成 |
| 图片缓存路径 | `filters.py` 在导入时执行 `CACHE_DIR = paths.CACHE_DIR`；后续 `configure_paths()` 只修改 config 模块变量。按当前初始化顺序，filters 可能继续查包内 `.cache`，而资源同步与图片登记校验使用插件数据目录。源码层面存在路径不一致，现有测试未覆盖完整初始化后的缓存命中 |
| 快照角色服务名 | 当前 `server_id == '1'` 显示官服，其他值全部显示 B 服；未来增加新区服必须调整映射，避免错误标签 |
| 未知职业与旧缓存 | D05 会在强制刷新仍失败时拒绝 Box / 快照；这是当前数据完整性策略，但不等于断网情况下任意新干员都能展示 |
| 武器抽卡必填字段 | D12 的 `kind` / `nameText` 是额外约束；当前现有兼容测试覆盖角色池过滤，没有覆盖真实武器池全部返回形式 |

仓库根目录还有 `data/cmd_config.json` 和 `data/t2i_templates/`。本次未在本插件入口或 `skland/` 代码中发现它们的业务调用链；不要将这些宿主配置 / 模板文件计入森空岛新增功能，也不要与 `skland/resources/templates/` 的实际卡片模板混淆。

## 7. 同步脚本的实际覆盖范围与正确合并步骤

### 7.1 当前清单只有 9 个文本文件、2 个图片文件

依据：[tools/sync_upstream.py](tools/sync_upstream.py) 的 `TEXT_FILES`、`BINARY_FILES`。

```text
filters.py
schemas/arknights/game_data.py
schemas/arknights/operators.py
schemas/arknights/models/chars.py
schemas/arknights/models/assist_chars.py
resources/templates/gacha.html.jinja2
resources/templates/index.css
resources/templates/operator_roster.html.jinja2
resources/templates/operator_roster_macros.html.jinja2
resources/images/ark_card/confidential_mini.png
resources/images/ark_card/raft_dec_text_01.png
```

其他 API、绝大多数 Schema / 模板、字体和图片虽已移植，**不在当前写入清单中**。上游 `commands/` / `utils.py` / `data_source.py` 等业务编排变化也必须人工按第 3 节映射。

- `normalize()` 替换可识别的框架依赖，再给干员 Schema 叠加 D04。扩展锚点必须恰好命中一次，否则中止，不能随意放宽以绕过新上游结构变化。
- `FORBIDDEN_IMPORTS` 是有限字符串检查，不能证明整个项目已脱离 NoneBot，也不检查全部非清单文件。
- `UPSTREAM_COMMIT='0ac997a'` 是基线标记，脚本实际读取传入目录的**工作区文件**，不会自动检出该提交，也不会替你拉取远程。
- 上游 HEAD 变化时，会查找基线到 HEAD 中清单外的可移植目录变更；`--check` 会因此失败。这个检查不涵盖所有框架业务目录、未提交 / 未跟踪文件。
- **普通写入模式对于上述清单外变更只警告，随后仍可写清单文件。** 写入按文件进行，不是完整事务，也没有三方合并或自动备份功能。
- `--check` 通过仅说明检查范围与“当前上游 + 已编码叠加规则”一致，不代表 D01–D12 的全部契约通过测试。

### 7.2 本机必须显式指定上游包目录

默认路径按兄弟目录推导为 `D:\Projects\Python\nonebot-plugin-skland\nonebot_plugin_skland`，与本次实际参考项目位置不同。`--upstream` 接收的是 **Python 包目录**，不是仓库根目录。

```powershell
$upstreamRepo = 'D:\Projects\学习项目参考\nonebot-plugin-skland'
$upstreamPackage = Join-Path $upstreamRepo 'nonebot_plugin_skland'
python tools/sync_upstream.py --upstream $upstreamPackage --check
```

### 7.3 每次更新的操作顺序

1. **固定三份基线。** 保留旧上游 U0、本地 L、新上游 U1；先保存本地未提交改动，记录双方完整 commit、版本、脏工作区状态。当前 U0 为本文件第 1 节的上游提交。不要把“更新脚本基线号”当作完成了移植。
2. **看 U0 → U1 的完整差异。** 同时检查代码、依赖、配置、资源、测试，尤其是清单之外的命令和工具函数。把新逻辑按第 3 节分配到本地模块。
3. **逐项决定合并方式。** 纯资源可在确认兼容后更新；API / Schema 合入协议变化并保留本地转换；命令、存储、生命周期改动移植其行为；D03–D05、D06、D07–D08 要逐项对照保留。
4. **先维护扩展再运行写入。** 检查新上游是否改变 D04 的锚点或字段，必要时更新清单和 `normalize()` 叠加规则；在隔离分支 / 工作树中审查同步产物。不要删除扩展或禁用失败检查来追求 `--check` 通过。
5. **处理清单外移植。** 同步器不写 Service 不意味着 Service 无需更新；上游新增协议调用、统计输入或业务分支需要在这里接入，同时保留本地行为。
6. **检查兼容性。** 升级已有 SQLite，加载旧资源缓存；核对 DTO v2、配置默认值、命令参数、图片尺寸、权限及多角色失败语义。执行第 8 节的自动检查和必要集成验收。
7. **更新记录后完成合并。** 在 U1 的改动全部有结论后更新 `UPSTREAM_COMMIT`、`UPSTREAM.md`、README 基线和本文件，写明哪些 D 项原样保留、等效实现、由上游吸收或仍有缺口。删除本地实现前须确认上游已提供等效行为。

用于第 2 步的本地只读命令：

```powershell
$upstreamRepo = 'D:\Projects\学习项目参考\nonebot-plugin-skland'
$oldUpstream = '0ac997a99d41e5d7fa36ae37e772ec919a210419'
git -C $upstreamRepo status --short
git -C $upstreamRepo rev-parse HEAD
git -C $upstreamRepo diff --stat "$oldUpstream..HEAD"
git -C $upstreamRepo diff "$oldUpstream..HEAD" -- nonebot_plugin_skland
```

第 4 步中，只有在扩展与清单已审核、且本地改动已保存后，才执行去掉 `--check` 的写入命令，并立即审阅 `git diff`。本文本次仅执行了检查模式。

## 8. 回归检查与本次验证结果

### 8.1 更新后的保留验收表

表中区分现有测试和需要集成验收的行为；不要将简单源码断言当作完整消息交互测试。

| 必须检查的行为 | 现有自动测试 / 补充验收 |
| --- | --- |
| 凭证命令私聊 / 群 ID / 会话 ID 白名单 | `tests/test_access.py`；实际群聊和私聊命令还需集成验收 |
| 入口快捷名、GreedyStr、原生图片发送、Box 只发所选页 | `tests/test_commands.py` 主要是 AST / 源码断言，另需检查 AstrBot 实际解析 |
| 页码语法、筛选逻辑、冲突条件 | `tests/test_box_pagination.py`、`tests/test_operator_roster.py`；高级数字参数组合目前待补 |
| 同 UID 不同服、旧库迁移、解绑、抽卡去重、肉鸽缓存 | `tests/test_store.py` |
| 并发角色卡只加载一次、失效后重取 | `tests/test_card_cache.py`；未穷尽 TTL / 容量 / 所有取消路径 |
| DTO 不含凭证，动态技能 / 模组数量，异格关系，空职业拒绝 | `tests/test_operator_snapshot.py` |
| 全部方舟角色遍历、区服缓存键、缺失目录强制刷新 | `tests/test_multi_role_snapshot.py`；任一角色失败时不得返回部分 DTO 仍应验收 |
| 可选异格表缺失 / 损坏 / 同版本补齐 / 离线回退 | `tests/test_resourcesync.py` |
| QQ 大图压缩、非 QQ 不改、二维码 PNG | `tests/test_image_output.py` |
| 群聊 / C2C 精确消息撤回、缺失消息 ID | `tests/test_qq_message.py`；真实平台绑定成功撤回还需验收 |
| 头像 URL 校验和无头像二维码 | `tests/test_qrcode_card.py` |
| Jinja + 浏览器生成图片、线索模板 | `tests/test_renderer.py`；其他业务卡片需按实际改动补充验收 |
| 方舟卡池元数据与时间范围匹配 | `tests/test_gacha_data.py` |
| 终末地角色池非抽卡项过滤、资源 URL、黑流树海资源 | `tests/test_upstream_compat.py`；联合寻访及武器池完整统计不由该文件全面覆盖 |
| 清单文件与确定性叠加一致 | `tools/sync_upstream.py --upstream <package-path> --check` |
| 绑定 / 刷新 / 签到 / 抽卡真实 API 和联动消费方 | 本次未调用真实账号 API，也未验证助战表消费端；未来按相关改动验收 |

### 8.2 本次实际执行

- 指定真实上游包路径运行 `tools/sync_upstream.py --check`：**通过**，输出 `upstream portable core is synchronized`。
- 使用仓库 `.venv\Scripts\python.exe` 运行现有测试，排除 `tests/test_sync_upstream.py`：**63 passed，2 warnings**，包含两个浏览器渲染测试。
- 排除该测试的原因：它硬编码调用默认上游路径，没有传 `--upstream`，与本机目录布局不符；其同步检查通过上述显式命令单独执行。
- 系统 `python` 缺少 pytest；仓库虚拟环境具备依赖。默认 pytest 临时目录曾遇到访问限制，改用本次任务可写的全新临时目录并禁用 pytest 缓存后通过。没有通过修改业务代码绕过测试失败。
- 两条 warning 来自 `game_data.py` 与 `operators.py` 的 classmethod `@model_validator(mode='after')` 被当前 Pydantic 标记弃用，不是断言失败，未来更新 Schema 时应处理。

在本仓库中复验，可选择全新的临时目录；下面通过 GUID 避免复用已有测试目录：

```powershell
$upstreamRepo = 'D:\Projects\学习项目参考\nonebot-plugin-skland'
$upstreamPackage = Join-Path $upstreamRepo 'nonebot_plugin_skland'
$testBase = Join-Path $env:TEMP ('skland-porting-' + [guid]::NewGuid().ToString('N'))
& '.\.venv\Scripts\python.exe' tools/sync_upstream.py --upstream $upstreamPackage --check
& '.\.venv\Scripts\python.exe' -m pytest -q -p no:cacheprovider --basetemp $testBase --ignore=tests/test_sync_upstream.py
```

受限环境下将 `$testBase` 改成允许写入的全新目录。测试通过仅覆盖上述离线 / 模拟 / 渲染行为，不等于完成真实平台与账号集成验证。

## 9. 后续更新记录模板

每次移植完成后追加一条，并更新第 1 节基线；D 编号可作为提交说明和代码审查中的保留项索引。

| 项目 | 本次更新填写 |
| --- | --- |
| 日期、上游 U0 → U1、本地提交 | 待填写 |
| 上游新增 / 修复能力 | 待填写 |
| 涉及本地模块与同步清单调整 | 待填写 |
| D01–D12 保留情况 | 逐项记录保留、等效替代、由上游吸收，或不涉及 |
| DTO / 数据库 / 配置兼容变化 | 待填写 |
| 第 6 节缺口的新增或解决情况 | 待填写 |
| 自动测试与平台验收结果 | 写实际执行结果，未执行项目明确注明 |

维护依据应始终是源码和可复现行为。上游未来吸收本地改动时，可以减少补丁，但应继续维护已经对外承诺的接口、数据与用户交互契约。
