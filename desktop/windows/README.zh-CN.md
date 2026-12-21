# Windows Desktop 本机预览（源码草稿）

这不是公开发行版，也不是先前任何私下 Windows 候选包的升级版。只使用新建程序目录和新建账本；不会连接 Codex、Mystra、模型或任何远程服务。旧账本、历史版本、出站许可、备份恢复和回退均不纳入这一阶段。需要原有核心构建能力时，仍使用仓库的核心工具。

`desktop/windows` 是为仓库新写的本地预览源码，不是从此前的私人桌面外层移植；采用仓库根目录的 MIT 许可证，构建产物包含同一份 `LICENSE`。

## 从 GitHub 固定源码新装

这是给开发者的本机预览路径，不是 GitHub Release。需要 Windows、PowerShell 7.2+、Python 3.11+、Git 2.28+。从已复审的 GitHub 提交页面取得完整提交与 Git tree 的 40 位标识；入口本身也应来自已审查的固定提交，按下列命令核对后再执行。示例中的两个占位符须替换成已审查的真实值，不能用可变的 main 或把网上内容直接管道给 PowerShell 执行（例如 irm | iex）。

```powershell
$commit = '<经复审的完整提交 SHA>'
$tree = '<同一提交的完整 Git tree SHA>'
$source = Join-Path $env:LOCALAPPDATA ('MemoryStrata-source-' + [guid]::NewGuid().ToString('N'))
if (Test-Path -LiteralPath $source) { throw '必须使用未占用的新下载目录' }
# 隔离 Git 到新路径，不复用其他工作树、配置或凭据。
$gitNames=@(Get-ChildItem Env:GIT_* | ForEach-Object Name)
$saved=@{}
try {
    foreach($name in $gitNames){
        $saved[$name]=(Get-Item -LiteralPath "Env:$name").Value
        Remove-Item -LiteralPath "Env:$name"
    }
    $env:GIT_CONFIG_NOSYSTEM='1'
    $env:GIT_CONFIG_GLOBAL='NUL'
    $env:GIT_TERMINAL_PROMPT='0'
    $gitOptions=@('-c','core.autocrlf=false','-c','credential.helper=','-c','core.askPass=')
    git @gitOptions init $source
    if ($LASTEXITCODE) { throw '无法初始化空下载目录' }
    git -C $source @gitOptions fetch --depth=1 https://github.com/liudaomanbu/MemoryStrata.git $commit
    if ($LASTEXITCODE) { throw '无法取得固定提交' }
    $actualCommit = git -C $source @gitOptions rev-parse FETCH_HEAD
    if ($LASTEXITCODE -or $actualCommit -cne $commit) { throw '提交与预期不一致' }
    $actualTree = git -C $source @gitOptions rev-parse 'FETCH_HEAD^{tree}'
    if ($LASTEXITCODE -or $actualTree -cne $tree) { throw 'Git tree 与预期不一致' }
    git -C $source @gitOptions checkout --detach $commit
    if ($LASTEXITCODE) { throw '签出的工作副本失败' }
    $status = git -C $source @gitOptions status --porcelain
    if ($LASTEXITCODE) { throw '无法检查工作副本状态' }
    if ($status) { throw '工作副本包含未预期文件' }
}
finally {
    foreach($name in 'GIT_CONFIG_NOSYSTEM','GIT_CONFIG_GLOBAL','GIT_TERMINAL_PROMPT'){
        if(Test-Path -LiteralPath "Env:$name"){Remove-Item -LiteralPath "Env:$name"}
    }
    foreach($name in $saved.Keys){Set-Item -LiteralPath "Env:$name" -Value $saved[$name]}
}
$entry = Join-Path $source 'tools/install_desktop_windows.ps1'
$preview = & $entry -Commit $commit -Tree $tree | ConvertFrom-Json
$preview
```

入口会重新验证下载的提交与 tree、构建 ZIP 并核对清单与各成员摘要，使用全新且彼此独立的下载、程序与账本路径，最后执行状态检查。它不覆盖已有程序或账本，也不会自动启用本机操作。通过时 local_active 与 outbound_enabled 均为 false；输出的 sha256 是本机构建产物摘要，不是正式发布校验值。需要启用本机功能、停用或卸载时，使用下文原生命令中相同的参数，将程序和账本路径替换为输出的 program、ledger，并使用输出的 setup 路径。此入口不支持升级、回退、备份恢复或云端连接。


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

逐条执行，失败后先停止。控制台 `1` 录入本机人工专属待审稿，`2` 列出待审，`3` 须独立确认后才能提名或驳回；提名的日期仍未知，不等于采信。菜单 3 不批准可用事实；具备受保护复审契约的 Core 才能另次从菜单 4 采信。旧 Core 会拒绝菜单 4。没有搜索外发、自动安装或原址迁移入口。暂停会轮换核心本机策略；已经打开的旧控制台须退出，重新打开。备份与旧版本迁移应等另行审查的发布方案，**不要**用本预览修改真实账本。

## 菜单 4：提名后的日期核实和独立采信

菜单 3 的提名仍是待审候选。菜单 4 从同一账本查找待审或出现新证据的字段／时点。队列只提供位置；仅从受保护复审中有编号的人工候选明确选择，不能用队列里的普通异议替代。在本机核对完整原件、条件、范围和例外；已有裁决和日期来源会一并显示。终端显示可读中文并转义控制及不可见排版字符，不改原文；确认前再次回显编号、字段、原值和时点。

先核实实际生效日，支持原有日粒度或 UTC 秒级时点；不清楚日期可直接退出。键入 RECORD DATE 只补日期，不采信、不改变旧裁决。另次打开菜单 4，重新查看并明确选择，只有键入 CONFIRM DECISION 才记录裁决。复审可能因暂停、授权或发布版本改变而拒绝；结果不明先检查当前状态，不自动补票据或重提。旧 Core 拒绝此入口，不回退成普通裁决。此路径不会打开外发，并且不替用户判断事实。

验证组合源码时，使用已复核且支持此契约的 Core，再将环境变量 MEMORYSTRATA_TEST_NOMINATION_GUARD_REQUIRED 设为 1 运行 Desktop 检查；只有受保护流程走通才通过该项。单独基于旧 Core 检查时，菜单 4 只验证安全拒绝，不计为已完成联调。Core 受保护复审回归已进入源码基线后，Desktop 默认要求实际走通受保护流程。

## 卸载保留数据

从独立解压的安装包运行卸载命令，必须明确指定原程序目录和与其绑定的账本目录。程序文件缺失、校验不符或目录有额外文件时，卸载会拒绝，不做递归清理。操作只移除已知程序文件，保留 Git 账本和绑定记录。重装不会重新接入旧账本；本阶段不支持重接、恢复或迁移。

清理开始前会在同一父目录重命名程序目录。如果此后操作被中断，原入口已停止使用，父目录可能留有 `.memorystrata-retired-*` 目录；程序不会自动递归删除其中的文件。卸载失败时请不要通过删除账本或绑定来重试。

一个程序目录只绑定一个账本目录，两个账本必须分别安装。如果初始化在创建账本前中断，只有保留完整归属记录且仍指向同一路径时才可重试；归属损坏或不确定时拒绝，不自动改绑。新账本仍默认暂停。
