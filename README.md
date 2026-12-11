# 明日方舟卫戍协议·诗怀雅自动刷金币脚本

## 一、基于 GitHub 的协作与同步流程

> 通过 GitHub 私有仓库同步：你修改代码后双击 `推送更新.bat`，朋友只需右键以管理员身份运行 `更新并运行.bat`，即可自动同步最新版并启动。

### 1. 你这边的首次关联推送（本地仓库已帮你初始化并提交）
1. 登录 [GitHub](https://github.com) 点击右上角 **`+` → `New repository`** 新建仓库：
   - Repository name 填一个名字（例如 `arknights-sw-auto`）
   - 建议选择 **`Private`（私有仓库）**，不要勾选 `Add a README file` 或 `.gitignore`（本地已有）
   - 点击 `Create repository`
2. 复制页面上的仓库 HTTPS 地址（如 `https://github.com/你的用户名/arknights-sw-auto.git`），在当前文件夹终端运行：
   ```powershell
   git remote add origin https://github.com/你的用户名/arknights-sw-auto.git
   git push -u origin main
   ```
3. **邀请朋友加入私有仓库**（若仓库设为 Public 则跳过此步）：
   - 进入仓库页面的 **`Settings` → `Collaborators` → `Add people`**，输入朋友的 GitHub 用户名或邮箱，让朋友在邮箱/GitHub 通知里点击 `Accept invitation`。

### 2. 朋友那边的首次安装配置（只需做一次）
1. 安装 [Python 3.10+](https://www.python.org/downloads/)（**安装第一页务必勾选 `Add Python to PATH`**）和 [Git](https://git-scm.com/downloads)。
2. 找一个英文路径目录右键打开终端，拉取仓库（首次克隆私有仓库时会弹出浏览器登录 GitHub 授权）：
   ```powershell
   git clone https://github.com/你的用户名/arknights-sw-auto.git
   ```
3. 进入拉取下来的文件夹，**双击运行 `安装依赖.bat`** 安装所需第三方库。

### 3. 日常改动与同步
- **你这边更新**：改完代码或图片后，直接**双击运行 `推送更新.bat`** 即可推上 GitHub。
- **朋友那边同步测试**：右键**“以管理员身份运行” `更新并运行.bat`**，会自动从 GitHub 拉取最新版并开始运行。

---

## 二、如果朋友的屏幕/窗口尺寸与你不同怎么办？

基准模板图片是基于约 `833×491` 尺寸的 MuMu 模拟器窗口截取的：

1. **先调整窗口大小**：运行后控制台会显示当前窗口尺寸，建议先让朋友把 MuMu 窗口拉到接近 `833×491`。
2. **使用独立本地截图（不会被 `git pull` 覆盖！）**：
   - 若因屏幕缩放/分辨率差异实在无法对齐，可在项目根目录新建一个 **`local_images`** 文件夹（已在 `.gitignore` 中忽略）。
   - 让朋友按自己的界面重新截取 6 张同名小图放入 `local_images/`：`shihuaiya.png`、`shuaxin.png`、`shihuaiya1.png`、`faguangjinbi.png`、`putongjinbi.png`、`chushou.png`。
   - 脚本会优先加载 `local_images/` 中的图片，后续同步代码更新永远不会冲突或覆盖。

---

## 三、常见注意事项

- **管理员权限**：如果 MuMu 模拟器以管理员身份运行，请务必对 `更新并运行.bat` 右键选择**“以管理员身份运行”**，否则鼠标点击与拖拽无效。
- **紧急停止**：运行期间随时按 **`F12`**（或把鼠标甩到屏幕最左上角）即可立刻安全停止。
- **离线识别调试**：在终端运行 `python auto_shihuaiya.py --test` 可用 `游戏截图.png` 进行离线识别自检并生成 `debug_preview.png`。
- **同步异常强制覆盖**：若朋友不小心修改了 `.py` 文件导致 `git pull` 冲突，可在终端运行以下命令以远程最新版为准覆盖：
  ```powershell
  git fetch --all
  git reset --hard origin/main
  ```
