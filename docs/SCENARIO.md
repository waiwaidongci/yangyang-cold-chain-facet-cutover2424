# 冷链货运招标温区筛选字段操作演示

在新数据库中运行 `python3 -m service --db state/demo.sqlite3 demo`。输出包含逐步的动作名和结构化结果。下表按顺序列出动作与每步预期响应。

| 步骤 | 动作 | 预期响应字段 |
| --- | --- | --- |
| 1 | `stage-facets` | version |
| 2 | `activate-facets` | activation |
| 3 | `index-tender` | admitted |
| 4 | `index-tender` | admitted |
| 5 | `declare-carrier` | control_version |
| 6 | `declare-carrier` | control_version |
| 7 | `search-tenders` | total, policy_version |
| 8 | `search-tenders` | HTTP 422 |
| 9 | `issue-release-proof` | status, key |
| 10 | `index-tender` | admitted |
| 11 | `get-tender` | source |
| 12 | `stage-facets` | version |
| 13 | `activate-facets` | activation |
| 14 | `search-tenders` | total, policy_version |
| 15 | `declare-carrier` | control_version |
| 16 | `search-tenders` | total |
| 17 | `activate-facets` | activation, version |
| 18 | `search-tenders` | total, policy_version |
| 19 | `index-tender` | admitted |
| 20 | `search-tenders` | total |
| 21 | `release-proof-history` | 动作执行成功 |
