# 上游差异与适配清单 · v2.9.1

移植范围为 `a33bf84..9198763`。本地基线为 `develop` 上的 `d21ae86`。上游涉及 189 个文件，每项对应的本地文件、处理方式及校验值见 [审阅记录](tools/upstream_manifest.json)。

| 上游变化 | AstrBot 实现 | 保留的本地行为 |
| --- | --- | --- |
| 重构池、武器申领、期次及赠礼 | `skland/schemas/endfield/gacha/`、`gacha.py`、`service.py`、`store.py` | 旧记录兼容、按角色隔离、负数切片、整批写入、缓存回退 |
| 终末地图标 | `api/resources.py`、`schemas/endfield/item_icons.py`、`resourcesync.py` | 在资源更新时获取官方索引，失败保留缓存，渲染时允许缺图 |
| 罗德岛动态频道 | `api/channel.py`、`channel.py`、`channel_push.py`、`channel_store.py` | 个人和群消息分开。群授权、订阅和进度按平台实例及群 ID 隔离 |
| 卫戍协议查询与同局识别 | `garrison.py`、`schemas/arknights/garrison_detail.py`、`store.py`、`service.py` | 最近 20 局、DPS、策略榜和赛季统计继续使用本地档案。收藏从当前官方响应独立取号 |
| 干员、理智、肉鸽与方舟抽卡 | `schemas/arknights/`、`cards.py`、`card_cache.py`、`service.py` | Box 指定页、完整模组、角色快照与助战导出。头像不可用时保留抽卡结果 |
| PicMenu 帮助与 htmlrender | `schemas/help.py`、`resources/templates/help_*.jinja2`、`renderer.py` | 使用 AstrBot 原生命令和本地 Playwright，文字帮助继续可用 |
| QQ 合并转发 | `interactions.py`、`image_output.py` | OneBot 和 Satori 默认每批 8 张。QQ 官方仍使用原压缩策略 |
| ORM、PostgreSQL 迁移、调度 | `store.py`、`channel_store.py`、`main.py` | 继续使用 SQLite、升级前备份、版本化事务及插件启停任务 |

## 动态频道与上游的差异

- 本群首次订阅或授权时，必须使用发起人本人的扫码或 token 绑定角色并确认。切换默认角色不会引起授权切换。退订清空本群待发记录并保留授权。恢复订阅重新建立当前帖子基线。
- 授权人或 AstrBot 管理员单独撤销该群授权。角色失效、解绑或明确拒绝授权时相关群保留订阅并暂停。私聊撤销校验同平台身份及目标群。
- 公开推送隐藏点赞、已读和个人序号。回复公开消息时精确匹配本群回执，个人详情沿用用户及会话隔离。音乐帖提供官方网页入口。
- 新推送和个人详情的引用记录默认有效 7 天，由 `channel_context_ttl` 按秒配置。普通图片查询继续使用 `context_ttl`。
- 主动消息按平台回执区分已送达、明确失败和结果未知。已提交发送但结果未知的批次不自动重发。仅明确失败且当前仍可见的帖子保留重试资格。

## 验证入口

- `tests/test_channel_astrbot.py` 与 `tests/test_ark_channel_*.py` 覆盖逐群授权、重启、撤销、回执、部分发送失败、凭证与分页。
- `tests/test_garrison_port.py` 配合本地战绩、排行和模拟 DPS 测试，验证详情、收藏顺序、同局筛选、归档和官方总数。
- `tests/test_ef_gacha_*.py` 与 `tests/test_ef_item_icons.py` 验证期次、缺失数据、奖励页、失败回退与旧库回填。
- `tests/test_visual_port.py`、图形帮助和频道、卫戍详情测试采用离线 Chromium。HTTP 模拟与本地事件测试无法验证真实账号权限、群内主动发送限制或 CDN 可达性。

下方保留之前移植的历史记录。当前行为与命令以 [README](README.md) 为准。

---

## 历史记录 · 上游差异与特化保留清单（v2.3.0）

本轮从 `0ac997a99d41e5d7fa36ae37e772ec919a210419` 移植至
`a33bf84199f2511ed0716fa4eb80cf89dbce9f45`。本地起点为
`281e337f1026b6383bbb8e2ec435e44f15433119`，交付为未提交工作区改动。

上一轮未提交的完整差异分析已**原样保留**在
[UPSTREAM_DIFF_v2.2.0.md](UPSTREAM_DIFF_v2.2.0.md)。该文件是历史记录，不能作为当前运行行为说明。
本轮交付及验证详见 [UPDATE_REPORT.md](UPDATE_REPORT.md)。

## 当前分层与上游对应关系

| 上游职责 | 本地承接 | 本轮适配 |
| --- | --- | --- |
| matcher、commands、extras、tasks | `main.py`、`skland/commands.py`、`skland/interactions.py` | AstrBot 注册、权限、快捷指令、确认等待、上下文、09:00 更新 |
| account、services/binding、model、db_handler、migration | `skland/binding.py`、`skland/models.py`、`skland/store.py` | 账号 ID、角色 ID、默认角色、SQLite 事务迁移及差量同步 |
| services/auth、player_data | `skland/service.py`、`skland/card_cache.py` | 账号凭证刷新、角色选择、缓存隔离、失效代际 |
| services/gacha、services/sign | `skland/service.py`、`skland/gacha.py` | 角色历史、自动同步、缓存回退和双游戏签到 |
| data_source、download、services/resources | `skland/resourcesync.py`、`skland/download.py` | 固定提交、连接复用、代理回退、完整数据校验、有效缓存保留 |
| render、utils/background、utils/message | `skland/cards.py`、`skland/renderer.py`、`skland/background.py`、`skland/qq_message.py` | 本地浏览器、背景、QQ 压缩、QQ/OneBot 回执撤回、多图转发 |
| 新战争回响 API、领域模型、模板及静态图 | `skland/api/request.py`、`skland/schemas/endfield/war_echoes.py`、`skland/resources/` | 参数签名、赛季回溯、轮换、空数据提示和资源回退 |

`tools/upstream_manifest.json` 对本轮全部 **123 项上游变更**记录来源哈希、移植结论和本地去向，
并记录 100 个本地实现文件与全部字体、图片资源的校验值。

## 必须继续保留的本地契约

| 契约 | v2.3.0 状态与后续合并要求 |
| --- | --- |
| AstrBot 生命周期与用户隔离 | 保留。owner 使用平台实例 ID + 用户 ID；不能换回 NoneBot 用户主键或 ORM |
| 绑定操作权限 | 手动绑定、扫码、解绑继续限定私聊或群白名单；管理员业务在执行入口再次检查 |
| SQLite | 保留。`user_version=3`；账号、角色、默认选择和历史独立关联；旧库迁移前备份 |
| 助战表单数导出 | 保留 `export_arknights_operator_snapshot(owner_id)`，导出同一已选定默认方舟角色，避免再次查默认角色造成错配 |
| 助战表复数导出 | 保留 `export_arknights_operator_snapshots(owner_id)`，覆盖所有账号；按区服 + UID 去重，默认角色所属账号优先，否则最早绑定账号优先 |
| DTO v2 | 不升消费者协议版本。不输出凭证；保留模组 ID/名称/类型、动态技能数量、官方异格关系、完整性标记 |
| 导出完整性 | 任一角色失败则整体失败。未知干员或空职业仍需强制刷新，刷新仍不完整则拒绝导出 |
| 角色缓存 | 保留 TTL、LRU、并发合并与失效代际；身份包含账号、游戏、区服、游戏角色和绑定 UID |
| Box | 每次只发指定页，裸数字为页码，目标用户需 @ 或显式 `用户 <ID>`；筛选值与 `-r` 不作为页码 |
| QQ 官方图片 | 新业务图片统一经过原压缩策略；二维码继续原始 PNG；回执撤回以实际发送消息 ID 为准 |
| 本地异格关系 | 继续加载官方 `char_meta_table.spCharGroups` 的本地缓存；失败不按名称猜测分组 |
| 默认配置 | 自动签到仍关闭；每日数据更新新增默认开启。已有代理字符串由原配置读取，不改写用户配置 |

## 历史缺口处理结果

2026-09-20 补充：终末地武器记录过滤 `gift_weapon_box` / `giftweaponbox` 两种礼盒条目标识，角色/武器响应保存原始页末游标，
过滤后为空但 `hasMore=true` 时继续翻页；缺失或重复游标明确失败，不提交不完整历史。
该兼容位于 `skland/schemas/endfield/gacha/base.py` 与 `skland/service.py`，由
`tests/test_ef_gacha_response.py` 覆盖，后续移植需保留。

| 历史问题 | 当前处理 |
| --- | --- |
| 只支持单个森空岛账号 | 同一平台用户可绑定多个远端账号；重复远端身份更新原账号，保留稳定角色 ID |
| 绑定直接保存、解绑只接确认字 | 先渲染角色卡，再等待同用户同会话确认。解绑先选择账号/全部，再确认；每步 60 秒 |
| 签到按昵称、抽卡按 UID 容易串服 | 历史绑定角色主键；歧义旧记录保存到 `unresolved_records`，不猜归属 |
| 角色同步重建导致历史失联 | 按角色身份差量更新；不可用角色保留历史。绑定 UID 变化后仍按稳定角色 ID 查询历史 |
| 动态快捷指令缺失 | 管理员 `shortcut add/remove`，所有人 `list`；SQLite 持久化、完整名称匹配、参数透传、禁止递归和内置覆盖 |
| 背景来源缺失 | 默认、随机目录、CustomSource、本地路径/目录、URL、data URI、Lolicon；失败回退内置背景，Box 默认无背景 |
| 回复上下文缺失 | 背景、线索、战绩按平台实例/会话/请求用户隔离，默认 300 秒；有回执精确匹配，无回执使用最近上下文 |
| 快捷入口丢失参数 | 肉鸽、终末地抽卡、签到、角色更新、导入及其他带参数入口统一透传 |
| 数字筛选值误作 Box 页码 | 页码解析跳过筛选参数及其值；角色参数先消费 |
| 抽卡负数范围被钳制 | 恢复 Python 切片语义；终末地累计统计独立于展示范围 |
| 终末地仅显式更新 | 查询自动同步；失败有缓存时显示缓存标记，无缓存时明确失败；保留 `-u` 和旧中文更新入口 |
| 终末地展示与分页落后 | 上游免费抽、五星区间、六星保底、联合寻访；固定三列、按内容高度分页，事件不拆开 |
| 战争回响缺失 | 新增 `efwar` 和中文入口，支持目标、角色、赛季、轮换、负数赛季回溯及空数据提示 |
| 超时或取消未撤回二维码 | QQ 官方与 OneBot 所有结束路径均尝试撤回；无回执平台跳过撤回 |
| 合并转发与反应缺失 | OneBot/Satori 使用节点发送多页图，发送失败回退逐图；其他平台逐图；原生反应按能力启用 |
| 图片缓存路径快照不跟初始化更新 | 过滤器每次读取运行时 `paths.CACHE_DIR`，与下载和缓存登记一致 |
| 未知区服被标 B 服 | 快照、角色总览、方舟抽卡及肉鸽使用明确区服映射/角色标签，未知值保留未知提示 |
| 武器记录过多必填字段 | `kind`、`nameText`、`weaponType` 为可选注释字段，不影响统计 |
| Pydantic 过时校验器 | after 校验器改为实例方法；保留本地模型导出兼容 |

## 后续同步方式

1. 阅读本文件、更新报告及审阅清单；先查看上游提交之间的全部变更。
2. 确定新的提交基线，修改同步清单与明确的本地叠加规则。
3. 脚本只自动写入列举的 **18 个文本文件与 35 个图片文件**。其余手工适配代码不自动覆盖。
4. 模组/异格扩展使用严格锚点，锚点变化时必须重新审阅。其他模板回退和兼容导入叠加也由清单及测试追踪。
5. 完成领域、存储、模拟消息与浏览器验证后，使用 `--record-review --upstream <路径>` 更新已审阅哈希。
6. 运行完整测试及 `--check --upstream <路径>`。无上游路径的 `--check` 只校验本地审阅快照，不能代替显式上游验收。

本轮没有执行真实账号 API、真实平台发送或生产数据库升级；不得将这些事项写成已验证。
