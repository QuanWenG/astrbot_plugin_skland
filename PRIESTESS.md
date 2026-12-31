# 终末地 2026 年报移植说明

年报参考 [Billtranscend/Priestess-QQbot 的 8dbe332](https://github.com/Billtranscend/Priestess-QQbot/tree/8dbe3320893075f45a35ec5a3cc69cb22692fba4)。原项目代码版权归 © 2026 Billtranscend 所有，按 GNU Affero General Public License v3.0 发布。移植部分沿用该许可，全文见 [LICENSE](LICENSE)。

## 代码对应关系

| 来源 | 本插件的适配 |
| --- | --- |
| [my_year](https://github.com/Billtranscend/Priestess-QQbot/tree/8dbe3320893075f45a35ec5a3cc69cb22692fba4/plugins/my_year)、[ef_theme](https://github.com/Billtranscend/Priestess-QQbot/tree/8dbe3320893075f45a35ec5a3cc69cb22692fba4/plugins/ef_theme) | 将年报模型、文案、排版、抽卡统计和主题移植到 `skland/ef_year/` 与 `skland/resources/templates/ef_year.html.jinja2`，用 AstrBot 的命令、渲染和图片发送流程 |
| [skland/schemas](https://github.com/Billtranscend/Priestess-QQbot/tree/8dbe3320893075f45a35ec5a3cc69cb22692fba4/plugins/skland/schemas)、[endfield_roster](https://github.com/Billtranscend/Priestess-QQbot/tree/8dbe3320893075f45a35ec5a3cc69cb22692fba4/plugins/endfield_roster) | 独立解析年报所需的干员、天赋、基质、装备、地图和丰碑字段，计算养成及排名 |
| [endfield_wiki](https://github.com/Billtranscend/Priestess-QQbot/tree/8dbe3320893075f45a35ec5a3cc69cb22692fba4/plugins/endfield_wiki) | 用 `tools/ef_year_costs.py` 和 `tools/build_ef_year_data.py` 构建 2026 年报所需的材料价格、养成上限与干员索引 |
| [endfield_guide/echoes.py](https://github.com/Billtranscend/Priestess-QQbot/blob/8dbe3320893075f45a35ec5a3cc69cb22692fba4/plugins/endfield_guide/echoes.py) | 按关卡与难度合并最佳阵容，复用插件签名及凭证刷新流程 |
| [heybox_import](https://github.com/Billtranscend/Priestess-QQbot/tree/8dbe3320893075f45a35ec5a3cc69cb22692fba4/plugins/heybox_import) | 私聊核验本人角色，按卡池与官方记录核对，仅为年报补充角色池历史 |

数据库从 v17 升至 v18 时沿用插件备份流程。新增的 `ef_year_sources` 按绑定角色保存高难阵容与可选抽卡摘要。角色删除时关联数据一并删除。导入页面使用独立浏览器，原始网页、登录信息、小黑盒个人资料和 ID 均不写入该表。

## 数据与字体

- 干员、装备、关卡、游戏图像等相关素材的权利归游戏权利人所有。游戏数据和头像来自 [AKEData](https://www.akedata.wiki/)，年报用于个人学习与交流。运行时按需下载头像，立绘优先使用森空岛角色卡提供的地址。
- 精简数据取自 [AKEData 数据清单](https://data.akedata.wiki/manifest.json) 的 `public/1.7.2/13078852-8/TableCfg`。将对应版本的表放入同一目录后，运行 `python tools/build_ef_year_data.py <TableCfg目录> --version 1.7.2@13078852-8`，生成 `skland/ef_year/data.json`。构建工具会检查无法计价的材料。查询时无需下载完整游戏表。
- 备用数字字体 [Barlow Condensed](https://github.com/jpt/barlow) 随包提供，版权归 The Barlow Project Authors 所有，详见 [SIL Open Font License 1.1](skland/ef_year/fonts/OFL.txt)。
- HarmonyOS Sans SC 版权归 Huawei Device Co., Ltd. 所有。插件包不含其字体文件。启用自动下载时由本机从[华为官方字体包](https://developer.huawei.com/images/download/general/HarmonyOS-Sans.zip)读取 Regular、Medium 和 Bold 字重，并在同目录保存原始许可。
