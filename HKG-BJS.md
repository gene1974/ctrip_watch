# 香港至北京的监控规则

在 `routes.local.json` 的 `hkg-bjs` 项中设置出发日期。覆盖香港当地时间全天起飞、直飞首都或大兴的航班，允许次日到达。按人民币含税经济舱价格比较，排除香港快运。每天在 02:20 至 02:40、14:20 至 14:40 各检查一次。

独立的状态、历史和锁文件位于 `hkg-bjs-YYYYMMDD/`。通知主题与另一个方向共用，最低价和国泰最低价分别维护。在看板顶部切换到「香港 → 北京」，或在专属链接末尾添加 `#hkg-bjs`。

```sh
systemctl --user list-timers --all ctrip-hkg-bjs.timer
journalctl --user -u ctrip-hkg-bjs.service -n 15 --no-pager
.venv/bin/python watch.py --route hkg-bjs --dry-run
```

如需停用该方向，执行 `systemctl --user disable --now ctrip-hkg-bjs.timer`。北京出发的监控保持运行。
