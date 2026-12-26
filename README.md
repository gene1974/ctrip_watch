# 机票与酒店价格看板

通过携程手机版查询单程直飞经济舱，在 Ubuntu 上用 systemd 定时运行。提供多航线订阅、国泰单独比价、ntfy 通知和价格走势。报价以预订页为准。以下是两条内置航线。

| 行程 | 起飞时段 | 采集周期 |
| --- | --- | --- |
| 北京至香港 | 06:00 至 11:59 | 每小时，前后随机 10 分钟 |
| [香港至北京](HKG-BJS.md) | 全天 | 每 12 小时，前后随机 10 分钟 |

按照北京时间核对出行日期、机场、舱位、可见价格、币种和含税标志。两个方向均排除香港快运和已经起飞的航班，分别记录全航线及国泰 CX 的历史最低价。只有严格低于对应纪录时才推送。同一报价同时刷新两项纪录时合并通知。失败时保留原有推送基准。

## 国泰官网

香港机场 HKG 出发或到达的监控任务默认同时查询[国泰订票日历](https://www.cathaypacific.com/cx/en_HK/book-a-trip.handler.html)。北京使用首都机场 PEK。紫色点线是所选日期、单程经济舱、1 名成人的全天起价。日历不提供可核对的航班号、时段、实际承运人和经停信息，因此不能据此认定为指定直飞航班的可售价格。其历史和携程分开保存，不参与携程低价提醒。预订前请到官网确认。

记录保存在 `private/cathay/` 下，按航线和日期分开。非人民币报价保留原币，人民币估算使用[欧洲央行参考汇率](https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html)，缺失或过期时只显示原币。官网没有返回价格时不重复使用旧价。

安装 Google Chrome、Xvfb、xauth 和项目依赖后，将独立的用户服务模板装到现有监控账号。由正常的机票采集触发，沿用原有频率和扰动。`--dry-run` 不启动官网采集。无需登录国泰，程序不会提交订单。

```sh
npm ci
install -m 600 cathay@.service ~/.config/systemd/user/
systemctl --user daemon-reload
# 手工测试会写入一条真实采集记录
systemctl --user start cathay@bjs-hkg.service
```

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

## 机票看板与航线订阅

点击「＋ 航线」，选择出发城市、到达城市、日期、起飞时段和查价间隔。城市可输入中文名或三字码，时段按出发地当地时间选择。管理操作和酒店页共用管理密钥。首次使用可以粘贴酒店管理链接，或先在同一浏览器解锁酒店页。管理链接持有人可以操作机票和酒店两类订阅。要移除本机授权，请在酒店页点击「锁定」。

订阅前向携程核实匹配的直飞航班。内地航线单独按未含税的票面价记录，其他航线要求携程明确标为含税。首次有效报价只用于建立基准。香港出发或到达时，另查国泰官网日历作为参考。跨时区航线的起降时间均为机场当地时间，采集时间为北京时间。

新增航线由独立的定时器每分钟检查一次到期队列。可选间隔为 1、3、6、12、24 小时，随机前后浮动 10 分钟。相同方向可以订阅不同日期或起飞时段。每条订阅有独立的基准和历史。取消会停止监控并从看板移除，服务器保留历史。两条内置任务仍由原来的 timer 管理。

```sh
install -m 600 flight-subscriptions.service flight-subscriptions.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now flight-subscriptions.timer
systemctl --user restart flight-board.service
```

服务端使用项目的 `.venv/bin/python` 和 `cities.json`。城市表以 IANA 时区分组。订阅列表与采集数据存储在 `private/flights/`，官网参考价保存在 `private/cathay/`。

首次执行 `node dashboard/server.mjs --init` 生成独立的看板访问密钥和酒店管理密钥，已有文件不会被覆盖。安装用户服务 `dashboard/flight-board.service` 后启动，或直接运行 `node dashboard/server.mjs`。服务只监听回环地址的 18763 端口。访问路径由斜线、`.view-key` 内容及尾部斜线组成，持链接者可以读取看板，请勿公开。

首次打开某个机票航线或酒店日期标签时，看板会读取服务器上已有的最新数据。同一页面内再次切回该标签时会沿用已加载的数据和筛选条件。手动刷新和每分钟自动更新仍然生效。切换标签不会触发对外查价。

香港航线默认展示携程全航线最低价、携程国泰最低价和国泰官网全天起价，价差只计算同一次携程采集的两项。缺失的国泰报价留空，相邻有效记录间隔超出设定周期加 30 分钟时断线。可筛选单个航司和航班，或导出当前航线完整历史。可通过以下命令生成包含票价数据的离线快照。

```sh
umask 077
node dashboard/server.mjs --snapshot > snapshot.html
```

### 可选的 HTTPS 部署

`dashboard/` 中的 Nginx、证书服务及辅助脚本是部署模板。复制到被忽略的 `deploy-local/` 后，将 `__PUBLIC_IP__`、`__SERVICE_USER__`、`__PROJECT_DIR__` 分别替换为公网 IP、服务用户和项目绝对路径。修改完成后检查模板是否仍包含占位符。不要覆盖已有有效部署的私有配置。

模板使用 Nginx HTTP 验证目录 `/var/www/flight-acme`、项目内独立的 `cert-env` 以及支持 IP 短期证书的 Certbot。先检查 80 端口的验证路径和 Nginx 配置。HTTPS 站点配置放在 `/etc/nginx/sites-available/flight-https`，首次签发成功后由管理员安装的 `/usr/local/sbin/flight-enable-https` 启用。系统级 `flight-renew.timer` 每天检查两次。公网只需为看板开放 TCP 80、443，后端端口保持本地监听。

## Trip.com 酒店订阅

酒店模块优先通过 [Trip.com 官方 MCP 接口](https://github.com/Trip-com-Group/trip-deals-plugin) 搜索。接口暂停或查询失败时自动使用 Trip.com 公开网页，一小时后可再次尝试接口。浏览器使用匿名会话，无需登录，不执行预订或付款。只接受同时匹配城市、入住与退房日期、房间数、人数和币种的可订含税总价，复查时按酒店编号匹配。网页可能只显示整数金额，无法核实餐食或取消条件的房型将跳过。服务恢复后可用 `/usr/bin/python3 -I hotels.py --recover` 立即复查失败或缺报的订阅，原预算和新低提醒仍然有效。

在 Ubuntu 上使用系统 Python 3.10 或更高版本，酒店模块的 Python 部分只依赖标准库，网页查询还需要 Node.js、Google Chrome、Xvfb、xauth 和 npm ci 安装的依赖。升级旧看板时执行以下命令。确认 Nginx 的 HTTPS 站点与模板一致，允许 POST 并留出 42 秒代理超时。只有专属路径下的 hotel-api 和 flight-api 接受 POST，必须同时验证酒店管理密钥。

```sh
umask 077
node dashboard/server.mjs --init-hotels
install -m 600 trip-hotels.service trip-hotels.timer dashboard/flight-board.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user restart flight-board.service
systemctl --user enable --now trip-hotels.timer
```

首次使用时在原专属链接尾部斜线后加上 `hotels#manage=` 和 `.hotel-key` 的内容。浏览器读取片段后移除地址栏中的密钥，在当前浏览器本地保留授权。点击「锁定」可清除该设备上的本地授权。管理链接持有者可以查询和修改酒店订阅，请勿转发。原机票链接本身不授予酒店权限。离线快照不含酒店管理功能。

搜索支持一间房，按城市、酒店或地标查询，可指定早餐和免费取消。结果 15 分钟内可订阅，服务端保存已核实的入住条件和整段住宿含税总价。每个订阅按酒店编号、日期、人数、儿童年龄和餐食及取消筛选去重。报价可能对应不同的房型或套餐，具体床型、早餐份数和取消期限请在 Trip.com 预订页确认。

「我的订阅」按入住和退房日期分成标签，默认显示最近的未结束时段。每个标签显示对应入住日的日期预算，未设置时显示「不限」。切换时同步显示该时段的酒店、价格走势和对应入住日的预算，并填好可搜索的日期。同一时段内可按入住人数和儿童年龄切换对比。当前浏览器标签页刷新后保留选择，取消该时段的最后一条订阅后自动切换到其他时段。

### 可选提醒预算

在「日期预算」选择入住日期并填写金额，适用于当天入住的已有和新增订阅，不限目的地或退房日期。搜索结果的「按预算订阅」和订阅卡片的「设置预算」可以给某一条订阅单独设置金额，优先于日期预算。清除单独预算后恢复跟随日期预算，两项都未设置时维持原有新低提醒。

预算按一间房、全程人民币含税总价计算，支持两位小数。报价等于上限也符合预算。每条订阅独立计算新低，超预算时仍记录走势并更新最低价。调整预算不会补发历史提醒，也不会重置查价时间或新低基准。预算只保存在本机数据库中，不参与 Trip.com 搜索。

定时器每分钟检查本机 SQLite 队列，只对到期的订阅依次向 Trip.com 查价。每次间隔约 6 小时，随机前后浮动 10 分钟。初次订阅不推送，报价创新低且满足预算时才向现有 ntfy 主题发送提醒。缺价、查价失败和未确认税费的记录不参与比价。入住日结束后按北京时间自动停止，保留历史。确认取消将删除对应订阅和价格历史。数据库 `private/hotels.sqlite`、本地配置和密钥不入库。

```sh
systemctl --user list-timers --all trip-hotels.timer
journalctl --user -u trip-hotels.service -n 15 --no-pager
.venv/bin/python -m pytest -q test_hotels.py
```

浏览器集成测试 `dashboard/hotels.check.cjs` 和 `dashboard/flights.check.cjs` 会添加并取消测试订阅，仅在不含 topic、使用独立数据库和临时密钥的副本中运行。通过 BOARD_PORT 和 BOARD_TEST_PORT 为服务和测试指定相同的备用回环端口。

## 验证与版本管理

```sh
.venv/bin/python -m pytest -q test_watch.py test_return.py
node --test dashboard/server.test.mjs
# 可选的浏览器集成检查，需要两条航线均已有报价、快照、Chrome 和 Xvfb
npm ci
xvfb-run -a node dashboard/check.cjs
```

单元测试使用合成数据，不依赖抓取页面或推送凭据。提交前检查 `git diff --cached`。真实日期、价格记录、状态文件、专属链接、订阅主题、证书、安装后的配置和离线快照均应保留在仓库之外或 Git 忽略的文件中。Git 无法恢复这些运行数据，请单独备份。
