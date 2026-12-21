# Windows 本机源码预览

需要 Windows、PowerShell 7.2+、Python 3.11+ 和 Git 2.28+（均在 PATH 中）。只用于全新临时目录中的合成数据试用，不覆盖现用安装，不支持升级旧版本、接回旧账本、迁移真实资料或对外发送数据。这不是 Release，也不是标准 Codex 桌面 GUI 或 Mystra 接入验收。

## 从 GitHub 安装

以下命令从已审阅的固定提交下载脚本，核对脚本的 SHA-256 后才运行。安装器会再次核对 Git 提交和 tree、构建并核对程序清单，最后自检。首次安装的 `local_active` 和 `outbound_enabled` 应均为 `false`。

```powershell
$ErrorActionPreference = 'Stop'
$commit = '0bc44fdea100f93bfa667d061130a47738401df7'
$tree = 'f8b7a71018533c358559f5033646d6a0277b5deb'
$lab = Join-Path ([IO.Path]::GetTempPath()) ('MemoryStrata-preview-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $lab | Out-Null
$entry = Join-Path $lab 'install_desktop_windows.ps1'
Invoke-WebRequest "https://raw.githubusercontent.com/liudaomanbu/MemoryStrata/$commit/tools/install_desktop_windows.ps1" -OutFile $entry
if ((Get-FileHash -Algorithm SHA256 -LiteralPath $entry).Hash -ne 'FA812505B767CD1274A16B59A28548E47252364AF5545DCFBC14C0DDCFECA683') { throw 'Installer verification failed' }
$preview = & $entry -Commit $commit -Tree $tree -WorkDir (Join-Path $lab 'stage') | ConvertFrom-Json
$preview
```

## 自检、停用、卸载

分别按需执行下列命令。使用上面同一 PowerShell 会话里的 `$preview`，不要替换成现用程序或账本路径。

自检：

```powershell
python -I -O -B $preview.setup status --program $preview.program --home $preview.ledger
```

停用本机操作：

```powershell
python -I -O -B $preview.setup pause-local --program $preview.program --home $preview.ledger
```

卸载程序并保留新账本：

```powershell
python -I -O -B $preview.setup uninstall --program $preview.program --home $preview.ledger
```

卸载不会删除账本或绑定记录；重装不会自动重新接入保留的账本。其他操作及限制见[本次固定提交的完整中文说明](https://github.com/liudaomanbu/MemoryStrata/blob/0bc44fdea100f93bfa667d061130a47738401df7/desktop/windows/README.zh-CN.md)。
