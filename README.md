# 携程双向票价监控

通过携程手机版查询北京与香港之间的直飞经济舱含税价，在 Ubuntu 上用 systemd 定时运行。支持两个方向、国泰单独比价、ntfy 通知和只读趋势看板。报价以预订页为准。

| 行程 | 起飞时段 | 采集周期 |
| --- | --- | --- |
| 北京至香港 | 06:00 至 11:59 | 每小时，前后随机 10 分钟 |
| [香港至北京](HKG-BJS.md) | 全天 | 每 12 小时，前后随机 10 分钟 |

按照北京时间核对出行日期、机场、舱位、可见价格、币种和含税标志。两个方向均排除香港快运和已经起飞的航班，分别记录全航线及国泰 CX 的历史最低价。只有严格低于对应纪录时才推送。同一报价同时刷新两项纪录时合并通知。失败时保留原有推送基准。

## 本地配置

仓库只提供示例日期和模拟测试数据。新部署可使用 Linux、Python 3.10 及以上版本、curl、Node.js 22 和 systemd。以下命令在项目根目录运行。

```sh
umask 077
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt pytest
cp -n routes.example.json routes.local.json
```

修改 `routes.local.json` 中两条航线的日期。可选的 `baseline` 为首次比较的人民币整数金额，省略时以首次有效报价为准。采集器与看板共用这个文件。更换北京出发的日期前，应先停用对应任务，另存旧的 `history.jsonl` 和 `state.json`，避免混合不同行程。香港出发的记录按日期分目录保存。

正式启用前，为 ntfy.sh 创建独立随机主题，并在手机订阅。主题保存在权限为 600 的 `topic` 文件中，格式为 `fare-` 加 28 个随机十六进制字符。主题持有者可以读取和发布消息，请单独保管。只有收到 ntfy 服务确认后才更新推送基准。

```sh
# 首次创建，已有主题时不覆盖
.venv/bin/python -c 'from pathlib import Path; import secrets; Path("topic").open("x").write("fare-" + secrets.token_hex(14))'
# 检查采集，不更新历史或发送通知
.venv/bin/python watch.py --dry-run
.venv/bin/python watch.py --route hkg-bjs --dry-run
```

用户级服务模板假定项目位于 `~/flight/ctrip_watch`。安装时按实际路径调整 WorkingDirectory 和 ExecStart，将需要的 service 和 timer 文件复制到 `~/.config/systemd/user/`。运行 `systemctl --user daemon-reload`，再按需启用任务。若需登出后继续运行，请确保服务用户已开启 linger。模板按每天执行，采集器到期即停止请求。也可在部署副本中限定定时器的起止日期。

```sh
systemctl --user enable --now ctrip-bjs-hkg.timer ctrip-hkg-bjs.timer
systemctl --user list-timers --all 'ctrip-*'
journalctl --user -u ctrip-bjs-hkg.service -n 20 --no-pager
# 购票后按需停用对应任务
systemctl --user disable --now ctrip-bjs-hkg.timer
```

## 只读看板

首次执行 `node dashboard/server.mjs --init` 生成独立的访问密钥。安装用户服务 `dashboard/flight-board.service` 后启动，或直接运行 `node dashboard/server.mjs`。服务只监听回环地址的 18763 端口。访问路径由斜线、`.view-key` 内容及尾部斜线组成，持链接者可以读取看板，请勿公开。

看板每分钟刷新本地数据。默认展示每次采集的全航线最低价和国泰最低价，以及同一时间点的价差。缺失的国泰报价留空，相邻有效记录间隔超出 90 分钟或 13 小时则对应航线断线。可筛选单个航司和航班，或导出当前航线完整历史。可通过以下命令生成包含票价数据的离线快照。

```sh
umask 077
node dashboard/server.mjs --snapshot > snapshot.html
```

### 可选的 HTTPS 部署

`dashboard/` 中的 Nginx、证书服务及辅助脚本是部署模板。复制到被忽略的 `deploy-local/` 后，将 `__PUBLIC_IP__`、`__SERVICE_USER__`、`__PROJECT_DIR__` 分别替换为公网 IP、服务用户和项目绝对路径。修改完成后检查模板是否仍包含占位符。不要覆盖已有有效部署的私有配置。

模板使用 Nginx HTTP 验证目录 `/var/www/flight-acme`、项目内独立的 `cert-env` 以及支持 IP 短期证书的 Certbot。先检查 80 端口的验证路径和 Nginx 配置。HTTPS 站点配置放在 `/etc/nginx/sites-available/flight-https`，首次签发成功后由管理员安装的 `/usr/local/sbin/flight-enable-https` 启用。系统级 `flight-renew.timer` 每天检查两次。公网只需为看板开放 TCP 80、443，后端端口保持本地监听。

## 验证与版本管理

```sh
.venv/bin/python -m pytest -q test_watch.py test_return.py
node --test dashboard/server.test.mjs
# 可选的浏览器集成检查，需要两条航线均已有报价、快照、Chrome 和 Xvfb
npm ci
xvfb-run -a node dashboard/check.cjs
```

单元测试使用合成数据，不依赖抓取页面或推送凭据。提交前检查 `git diff --cached`。真实日期、价格记录、状态文件、专属链接、订阅主题、证书、安装后的配置和离线快照均应保留在仓库之外或 Git 忽略的文件中。Git 无法恢复这些运行数据，请单独备份。
