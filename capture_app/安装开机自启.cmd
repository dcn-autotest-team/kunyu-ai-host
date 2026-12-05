@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo [kunyu] 安装“开机自启 + 桌面快捷方式”
echo         目标：%~dp0start-demo.cmd
echo         提示：请先把整个文件夹放在固定目录（如 C:\kunyu-capture），不要放在临时目录。

set "KUNYU_DEMO_DIR=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$d=$env:KUNYU_DEMO_DIR; $t=Join-Path $d 'start-demo.cmd'; if(-not (Test-Path $t)){ Write-Host ('找不到 '+$t); exit 2 }; $ws=New-Object -ComObject WScript.Shell; foreach($f in @([Environment]::GetFolderPath('Startup'),[Environment]::GetFolderPath('Desktop'))){ $p=Join-Path $f '鲲语会议演示.lnk'; $l=$ws.CreateShortcut($p); $l.TargetPath=$t; $l.WorkingDirectory=$d; $l.Description='鲲语无人值守演示：自动开页+开画面+开始会议'; $l.Save(); Write-Host ('已创建：'+$p) }"

if errorlevel 1 (
    echo [kunyu] 创建失败。请确认 PowerShell 可用；也可手动把 start-demo.cmd 的快捷方式
    echo         放到 shell:startup 文件夹（Win+R 输入 shell:startup 回车）。
    pause
    exit /b 1
)

echo [kunyu] 完成：下次登录 Windows 会自动打开页面并开始会议。
echo         取消：删除“启动”文件夹和桌面上的「鲲语会议演示」快捷方式。
pause
