# OpenTutor Sync (Obsidian 插件)

无打包、零依赖的 Obsidian 桌面插件，用于将指定文件夹下的 Markdown 笔记自动/手动推送到 OpenTutor，且**不修改任何本地文件或 frontmatter**（与 LiveSync 完全兼容）。

## 安装方法

1. 将本目录（`manifest.json`、`main.js`、`styles.css`）复制到你的 Obsidian 仓库插件目录：
   ```
   <你的 Vault>/.obsidian/plugins/opentutor-sync/
   ```
2. 打开 Obsidian → 设置 → 第三方插件 → 刷新列表并启用 **OpenTutor Sync**。

## 配对与配置

1. 在浏览器登录你的 OpenTutor，进入 **设置 → 设备配对与长期令牌**，点击 **生成配对码**（5 分钟有效、一次性）。
2. 在 Obsidian 打开 **OpenTutor Sync** 插件设置：
   - 填写 **服务地址**（例如 `https://your-opentutor-host`，不要带 `/api`）。
   - 输入 8 位配对码并点击 **配对设备**（自动换取并保存长期设备令牌，不存密码）。
   - 点击 **拉取课程列表**，添加 **文件夹 → 课程映射**（如 `Python` → 对应课程）。

## 同步行为说明

- **自动防抖同步**：修改或新建映射目录内的 `.md` 文件后，按路径防抖 180 秒合并推送一次。
- **手动立即同步**：通过命令面板运行 `OpenTutor: 立即同步当前笔记` 或 `OpenTutor: 同步所有已映射课程笔记`。
- **保护题目与 FSRS 进度**：默认只更新正文内容树，**不自动归档旧题、不自动烧 LLM 重新出题**；本地删除/重命名文件也不会级联删除远端节点。
- **随时吊销**：在 OpenTutor 设置页吊销对应设备后，插件下一次同步会立刻收到 `401` 并停止重试。
