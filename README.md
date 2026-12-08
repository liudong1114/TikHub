# TikHub

纯本地、零依赖的个人 GitHub 热门工程发现与推荐桌面应用（受 TikTok 实时兴趣推荐算法启发，打开即用，关窗即彻底退出）。

## 使用方式（推荐：直接双击桌面应用）

1. 双击根目录下的 **`TikHub.app`**（也可以直接拖到「应用程序」或程序坞 Dock 中）。
2. 首次打开会自动抓取 GitHub Trending、GitHub Search 黑马榜、Hacker News 与 Reddit 的热门项目并直接展示，无需任何前置配置。
3. 关闭窗口（或按 `⌘Q`）后，本地后台服务会立即自动清理退出，不常驻任何后台进程。
4. 本地数据库默认保存在 `~/Library/Application Support/TikHub/tikhub.db`。

> 如果你修改了代码，重新运行 `./build_app.sh` 即可重新打包 `TikHub.app`；也可以保留命令行方式 `./start.sh`（适合在手机局域网浏览器访问）。

## 核心特性

- **单卡聚焦刷屏流**：支持滚轮（防误触节流）、`↑`/`↓`（或 `J`/`K`）丝滑切卡，也支持手势上下划动。
- **四路候选工程聚合**：GitHub Trending（日/周榜）+ GitHub Search（早期黑马 / 新晋飙升 / 老树开新花）+ Hacker News（Show HN / Top）+ Reddit 技术社区。
- **真实 Star 飙升曲线**：结合 GitHub Stargazers 时间戳采样与本地快照，在卡片内绘制 SVG 增长曲线与 24h / 7 天增量。
- **AI 大白话总结与反噪音质检**：兼容任意 OpenAI 协议接口（DeepSeek / OpenAI / SiliconFlow），过滤 `awesome-*` 合集、面试八股文与刷榜水项目（未填 API Key 也能用本地规则开箱即用）。
- **迷你版 TikTok 推荐引擎**：支持输入 GitHub 用户名读取公开 Stars 一键冷启动，并根据停留时长、快速划走、收藏、不感兴趣实时演化兴趣权重。
- **灵感收藏夹**：自动按类别整理收藏项目，支持搜索与可选同步真实 GitHub Star。
- **自动资源与缓存规划**：图片与 GIF 仅缓存在内存中，关闭窗口即自动清零；数据库每次刷新自动清理 30 天前未收藏项目、14 天前噪音拦截记录及过期流水日志并回收空间（永久保留收藏夹与兴趣画像），也可在设置高级选项中手动一键清理。

## 快捷键

- `↑` / `↓` 或 `K` / `J`：上一个 / 下一个项目
- `S`：收藏 / 取消收藏
- `X`：不感兴趣（永久减少同类推荐）
- `O`：在默认浏览器中打开 GitHub 仓库
- `Esc`：关闭设置弹窗或大图预览

## 运行测试 & 打包

```bash
python3 -m unittest discover -s tests -v
./build_app.sh
```
