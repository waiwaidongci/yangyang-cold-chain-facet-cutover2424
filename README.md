# yangyang-cold-chain-facet-cutover

冷链招标分面索引与版本切换。服务接收冷链货运招标温区筛选字段相关操作，输出可回滚的温区查询发布凭证。业务规则、数据对象及变化见 [业务说明](DOMAIN.md)。

## 本地运行

```sh
python3 --version
python3 -m unittest
python3 -m service actions
python3 -m service --db state/demo.sqlite3 demo
python3 -m service --db state/demo.sqlite3 audit
python3 -m service --db state/demo.sqlite3 serve
```

使用 Python 3.11.2。CLI、HTTP 服务和测试仅依赖标准库。已有 pytest 的环境可直接执行 `pytest -q`。

## 容器

```sh
docker compose up -d --build --wait
docker compose exec api python3 -m service demo
docker compose exec api python3 -m service audit
docker compose down
```

Compose 默认绑定本机端口 19501，命名卷保留数据库。查看 [HTTP 接口](docs/API.md)、[运维说明](docs/OPERATIONS.md)与[业务演示](docs/SCENARIO.md)。
