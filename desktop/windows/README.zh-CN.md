# Windows Desktop 本机预览（源码草稿）

这不是公开发行版，也不是先前任何私下 Windows 候选包的升级版。只使用新建程序目录和新建账本；不会连接 Codex、Mystra、模型或任何远程服务。旧账本、历史版本、出站许可、备份恢复和回退均不纳入这一阶段。需要原有核心构建能力时，仍使用仓库的核心工具。

`desktop/windows` 是为仓库新写的本地预览源码，不是从此前的私人桌面外层移植；采用仓库根目录的 MIT 许可证，构建产物包含同一份 `LICENSE`。

## 开发验证入口

在经过复审且已固定提交的 GitHub 源码检出中，需要 Windows、Python 3.11+ 和 PATH 中的 Git。建议用 `git -c core.autocrlf=false clone …` 以保持源文件字节。对同一源检出、Git 属性和核心构建器，构建使用明确文件清单、固定 ZIP 元数据和已入仓 MIT 许可证：

```powershell
python tools/build_desktop_windows.py desktop-local-preview.zip
python -I -O -B tools/check_desktop_windows.py
```

开发人员可将构建出的 ZIP 解包到空目录，然后从解包后的 `MemoryStrataDesktop` 目录启动。先核对自行构建或正规渠道提供的 ZIP SHA-256；包内清单本身并不验证发行者身份。旧版普通安装命令不适用。

```powershell
$src = (Get-Location).Path
$lab = Join-Path ([System.IO.Path]::GetTempPath()) ("MemoryStrata-" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $lab | Out-Null
$program = Join-Path $lab program
$ledger = Join-Path $lab ledger
python -I -O -B (Join-Path $src setup.py) install --program $program
python -I -O -B (Join-Path $src setup.py) init-local --program $program --home $ledger
python -I -O -B (Join-Path $src setup.py) enable-local --program $program --home $ledger --confirm-new-generation
python -I -O -B (Join-Path $program run.py) console --home $ledger
python -I -O -B (Join-Path $src setup.py) status --program $program --home $ledger
python -I -O -B (Join-Path $src setup.py) pause-local --program $program --home $ledger
python -I -O -B (Join-Path $src setup.py) uninstall --program $program --home $ledger
```

逐条执行，失败后先停止。控制台 `1` 录入本机人工专属待审稿，`2` 列出待审，`3` 须独立确认后才能提名或驳回；提名的日期仍未知，不等于采信。没有批准为可用事实、搜索外发、自动安装或原址迁移入口。暂停会轮换核心本机策略；已经打开的旧控制台须退出，重新打开。备份与旧版本迁移应等另行审查的发布方案，**不要**用本预览修改真实账本。

## 卸载保留数据

从独立解压的安装包运行卸载命令，必须明确指定原程序目录和与其绑定的账本目录。程序文件缺失、校验不符或目录有额外文件时，卸载会拒绝，不做递归清理。操作只移除已知程序文件，保留 Git 账本和绑定记录。重装不会重新接入旧账本；本阶段不支持重接、恢复或迁移。

清理开始前会在同一父目录重命名程序目录。如果此后操作被中断，原入口已停止使用，父目录可能留有 `.memorystrata-retired-*` 目录；程序不会自动递归删除其中的文件。卸载失败时请不要通过删除账本或绑定来重试。

一个程序目录只绑定一个账本目录，两个账本必须分别安装。如果初始化在创建账本前中断，只有保留完整归属记录且仍指向同一路径时才可重试；归属损坏或不确定时拒绝，不自动改绑。新账本仍默认暂停。
