# nikke-notice-mirror

GitHub Actions 每半小时访问一次《胜利女神：妮姬》台服官网（nikke.hotcool.tw），找到新的版本更新公告后，把解析结果写进 `notice.json`。
AstrBot 插件 astrbot_plugin_nikke_news 通过 api.github.com 读取这个文件，在日报卡片里显示「下个版本」。

- `notice.json`：`last_id` 是最新的公告编号；`notice` 是版本公告的解析结果，时间都换成了上海时间（UTC+8），文字保留繁体；`heartbeat` 用来保活。`notice.calendar` 是按 Blablalink 活动日历（GetCalendarDetail）的分组和字段整理出来的条目，包括 character_gacha、skin_gacha、version_event、raid，时间用 Unix 秒，文字保留繁体，插件会把它补进官方日历里。
- `status` 分支的 `status.json`：每次成功运行都会更新，`last_ok` 是 Unix 时间戳。插件用它判断镜像是否正常（3 小时内有成功运行才算正常）。这个分支每次都强推，只保留一个提交。
- 手动运行：Actions → mirror → Run workflow。
