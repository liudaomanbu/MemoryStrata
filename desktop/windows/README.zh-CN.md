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

逐条执行，失败后先停止。控制台 `1` 录入本机人工专属待审稿，`2` 列出待审，`3` 须独立确认后才能提名或驳回；提名的日期仍未知，不等于采信。没有批准为可用事实、搜索外发、自动安装或原址迁移入口。暂停会轮换核心本机策略；已经打开的旧控制台须退出，重新打开。备份与旧版本迁移应等另行审查的发布方案，**不要**用本预览修改真实账本。

## 卸载保留数据

从独立解压的安装包运行卸载命令，必须明确指定原程序目录和与其绑定的账本目录。程序文件缺失、校验不符或目录有额外文件时，卸载会拒绝，不做递归清理。操作只移除已知程序文件，保留 Git 账本和绑定记录。重装不会重新接入旧账本；本阶段不支持重接、恢复或迁移。

清理开始前会在同一父目录重命名程序目录。如果此后操作被中断，原入口已停止使用，父目录可能留有 `.memorystrata-retired-*` 目录；程序不会自动递归删除其中的文件。卸载失败时请不要通过删除账本或绑定来重试。

一个程序目录只绑定一个账本目录，两个账本必须分别安装。如果初始化在创建账本前中断，只有保留完整归属记录且仍指向同一路径时才可重试；归属损坏或不确定时拒绝，不自动改绑。新账本仍默认暂停。

## 在本机终端从原文建立待审草稿

全新安装默认暂停。需要使用时，先手动启用本机操作，再从 Windows 交互终端打开控制台，选择 **7 Draft from complete original**。这不是 Codex 桌面图形界面，也不会启用资料外发。

1. 输入一个明确的字段编号，粘贴包含决定、条件和例外的完整多行纯文本，另起一行输入 **END SOURCE**。有混合字段、无法解析的字段标记、代码、引用或列表时，先人工选出一个可独立理解的完整决定；不要截掉条件。程序保留粘贴文本与行尾空格，以 LF 表示终端换行，不能判断未粘贴内容是否缺失。
2. 输入提议值和理由，从预览核对原文及当前授权快照的字段状态和 UTC 查询时点。字段可能待核或在该时点尚无可用状态；查询时点不是新决定的生效日期。
3. 只有明确输入 **SAVE COMPLETE DRAFT** 才会尝试保存。原快照失效时不会写入；菜单重展新快照后需要再次明确确认。输入其它内容取消。暂停、原授权变化或 Core 不支持时拒绝，不走旧入口。成功只创建人工待审，不自动采信或发布。若尝试保存后回执仍无法确认，请用菜单 2 按显示的回执编号先核对，不要把未确认当作未保存，也不要另建草稿盲目重提。
4. 菜单 **1** 是原单行草稿功能，不提供这套快照复核；菜单 **2** 查待审、菜单 **3** 独立裁决。
