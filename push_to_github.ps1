# 一键推送到 GitHub
# 用法：在本目录打开 PowerShell，执行  .\push_to_github.ps1

$ErrorActionPreference = "Continue"
Set-Location $PSScriptRoot

Write-Host "=== 仓库状态 ===" -ForegroundColor Cyan
git remote -v
Write-Host ""

# 1) 身份检查
$name  = git config user.name
$email = git config user.email
if (-not $name -or -not $email) {
    Write-Host "还没配置 git 身份，请输入：" -ForegroundColor Yellow
    $name  = Read-Host "  你的名字（GitHub 用户名即可）"
    $email = Read-Host "  你的邮箱"
    git config user.name  "$name"
    git config user.email "$email"
}
Write-Host "提交者: $(git config user.name) <$(git config user.email)>" -ForegroundColor Cyan

# 2) 确保有一个提交
$hasHead = $false
git rev-parse --verify HEAD 2>$null | Out-Null
if ($LASTEXITCODE -eq 0) { $hasHead = $true }

if (-not $hasHead) {
    Write-Host "创建初始提交..." -ForegroundColor Cyan
    git add -A
    git commit -m "初始提交：树莓派视觉 + 串口协议 v1.1"
} else {
    Write-Host "已有提交:" -ForegroundColor Cyan
    git log --oneline -3
}

# 3) 远程检查
$remote = git remote get-url origin 2>$null
if (-not $remote) {
    git remote add origin https://github.com/chenjiyan-china/Blue-Net-Exam.git
    $remote = "https://github.com/chenjiyan-china/Blue-Net-Exam.git"
}
Write-Host ""
Write-Host "远程仓库: $remote" -ForegroundColor Cyan

# 4) 推送
Write-Host ""
Write-Host "开始推送（第一次会弹出 GitHub 登录窗口，按提示授权）..." -ForegroundColor Cyan
git push -u origin main
if ($LASTEXITCODE -eq 0) {
    Write-Host ""
    Write-Host "✅ 推送成功: $remote" -ForegroundColor Green
    Write-Host "打开看看: https://github.com/chenjiyan-china/Blue-Net-Exam"
} else {
    Write-Host ""
    Write-Host "❌ 推送失败" -ForegroundColor Red
    Write-Host "常见原因："
    Write-Host "  1) 没登录 GitHub —— 重新运行本脚本，在弹窗里登录"
    Write-Host "  2) 远程仓库已有文件 —— 先执行: git pull --rebase origin main"
    Write-Host "  3) 网络问题 —— 浏览器能打开 github.com 吗"
    Write-Host ""
    Write-Host "手动认证（用令牌）："
    Write-Host "  GitHub -> Settings -> Developer settings -> Personal access tokens -> 生成(勾选 repo)"
    Write-Host "  推送时用户名填 chenjiyan-china，密码粘贴 token"
}
