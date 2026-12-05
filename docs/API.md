# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key。业务读取始终重新读取状态或权限。
审计接口只返回动作、时间和输入摘要。

## 搜索与翻页

`search-tenders` 首次请求传 `day`、`criteria` 和可选 `limit`，返回首页、`search`、
`cursor`、`next_cursor` 与 `total`。快照冻结当次的候选与名次；后续翻页只传
`{"cursor": "…"}`（或 `{"search": "…", "page": N}`），也可重复首次请求的 `day` 与
`criteria` 再传 `page`，服务沿用最近一次匹配的首次搜索。翻页不重算候选；翻页前跳过
已不合格的货单并由后续名次补足；同一页并发只落库一次，重试返回同一页并标出已失效
货单。

`issue-release-proof` 可传同一页的 `cursor`（或 `search` 与 `page`）与货单在页面上
的 `token`，服务在页面上下文中重读该货单后签发；货单改报后旧依据失效并返回
`basis_stale`，重新读取原页可领新依据。
