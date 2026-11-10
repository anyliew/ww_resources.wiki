# Debian 部署与定时更新

> 🏠 [首页](https://github.com/anyliew/ww_resources/wiki/Home) ｜ 📖 [使用教程](https://github.com/anyliew/ww_resources/wiki/使用教程/快速开始) ｜ 📊 [资源统计](https://github.com/anyliew/ww_resources/wiki/统计/鸣潮角色面板图资源统计) ｜ 🔖 [角色对照](https://github.com/anyliew/ww_resources/wiki/参考/角色名称与ID对照表)

目标：在服务器上留一份仓库副本，用一条命令把 `custom_role_pile/` 同步到插件数据目录，再交给定时任务自动跑。

> [!NOTE]
> 本文示例路径
>
> - 仓库：`/opt/picture/ww_resources`
> - 插件数据：`/opt/gsuid_core/data/XutheringWavesUID/custom_role_pile/`
>
> 这两个路径**按你的实际部署改**，下文所有命令都要同步替换。

## 1. 安装依赖

```bash
apt update
apt install -y rsync git
```

- `git`：拉取仓库
- `rsync`：增量同步（只传变化的文件，比整目录复制快很多）

## 2. 克隆仓库

```bash
git clone --depth 1 https://github.com/anyliew/ww_resources /opt/picture/ww_resources
```

`--depth 1` 只取最新提交，仓库图片较多，能省下大量时间和磁盘。

目录不存在时 git 会自动创建父目录，无需提前 `mkdir`。

## 3. 首次同步

```bash
rsync -av --delete --progress \
  /opt/picture/ww_resources/custom_role_pile/ \
  /opt/gsuid_core/data/XutheringWavesUID/custom_role_pile/
```

参数说明：

| 参数 | 作用 |
| --- | --- |
| `-a` | 归档模式，保留时间戳与权限 |
| `-v` | 输出文件名，方便确认同步内容 |
| `--delete` | 删除目标端多余文件，保持与源完全一致 |
| `--progress` | 显示传输进度 |

> ⚠️ **`--delete` 会删东西**：确认源路径在左、目标路径在右，且路径末尾的 `/` 没漏。
> 写反了会把仓库里的图删掉。
>
> 第一次跑建议加 `-n`（`--dry-run`）先看会做什么：
> `rsync -avn --delete ...`

## 4. 让 GsCore 认到新图

按插件文档重启一次 GsCore（或用其热重载方式）：

```bash
# 示例：systemd 部署
systemctl restart gsuid_core
```

然后发 `ww面板 散华` 验证底图已更新。

## 5. 配定时任务

### 方案 A：1Panel 计划任务

1. 进入 1Panel → `计划任务` → `创建计划任务`；
2. 类型选 `Shell 脚本`，执行周期按需（例如每天凌晨 4 点）；
3. 脚本内容：

```bash
cd /opt/picture/ww_resources/ && git pull
rsync -av --delete --progress \
  /opt/picture/ww_resources/custom_role_pile/ \
  /opt/gsuid_core/data/XutheringWavesUID/custom_role_pile/
```

![1Panel 计划任务配置](https://raw.githubusercontent.com/wiki/anyliew/ww_resources/images/1panel_scheduled_task.png)

### 方案 B：cron

```bash
crontab -e
```

加入（每天 04:00 执行，日志写到 `/var/log/ww_sync.log`）：

```cron
0 4 * * * cd /opt/picture/ww_resources/ && git pull >> /var/log/ww_sync.log 2>&1 && rsync -av --delete /opt/picture/ww_resources/custom_role_pile/ /opt/gsuid_core/data/XutheringWavesUID/custom_role_pile/ >> /var/log/ww_sync.log 2>&1
```

> cron 的环境变量极少，`git pull` 若失败通常是缺 `HOME` / 凭据问题。
> 公开仓库用 HTTPS 拉取一般不需要凭据；仍然报错时看 `/var/log/ww_sync.log`。

## 6. 排查清单

| 现象 | 排查方向 |
| --- | --- |
| `git pull` 报 `dubious ownership` | `/opt/picture/ww_resources` 属主与执行用户不一致，`git config --global --add safe.directory /opt/picture/ww_resources` |
| 同步后出现 `custom_role_pile/custom_role_pile/` | rsync 源路径漏了末尾 `/` |
| 面板图没变 | 检查目标目录层级、是否重启 GsCore、插件是否配置了自定义资源路径 |
| `--delete` 后图变少了 | 源仓库分支不对（`git branch -a` 确认在 `main`），先 `git pull` 再同步 |
| 磁盘空间紧张 | 仓库 + 目标副本各占一份，可用 `du -sh` 对比；不需要保留 git 历史的话可只留 ZIP 解压副本 |

## 7. 只想要一份静态副本？

不打算跟随更新时，用 ZIP 更省事：

```bash
wget https://github.com/anyliew/ww_resources/archive/refs/heads/main.zip -O ww_resources.zip
apt install -y unzip && unzip -q ww_resources.zip
```

解压出的目录名是 `ww_resources-main`，把其中的 `custom_role_pile` 复制过去即可。

---

返回：[快速开始](https://github.com/anyliew/ww_resources/wiki/使用教程/快速开始) ｜
上一篇：[帮助图标](https://github.com/anyliew/ww_resources/wiki/使用教程/管理-帮助图标)
