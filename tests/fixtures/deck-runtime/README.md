# 文稿转换环境预检

此工具不启动会议、连接网站或上传文稿；不改变服务、数据库和沙箱配置。请在无现场会议的维护窗口，以与部署服务相同的用户、虚拟环境、容器、挂载和安全策略执行。普通 SSH shell 可帮助定位，但其成功不能证明 systemd 服务沙箱同样成功。

1. 在开发机，安装于测试环境的 python-pptx、reportlab 可生成两页（红、蓝）的合成样本。也可直接使用随附 fixtures，目标服务器不需要这两个样本制作工具。
   `python scripts/check_deck_runtime.py --prepare /tmp/kunyu-probe-new`（须为尚不存在的目录）。
2. 将脚本放在仓库 scripts 目录。在目标实例的等价隔离环境中，用服务的 Python 执行：
   `python scripts/check_deck_runtime.py --fixtures tests/fixtures/deck-runtime`
   工具调用实际 server.deck_routes.convert，保留 Bubblewrap、CPU/内存/文件大小限制，使用临时文件夹。使用 Pillow 或现有 OpenCV 解码验证每一页 JPEG。
3. PPTX、PDF 必须分别都是 PASS 且退出 0；任一失败退出 1。结合相同测试时间的服务日志，只核对 [DECK] phase 和 reason。不要通过开放网络、放宽容器权限或关闭沙箱将失败变为“成功”。
4. 本报告不替代旧式二进制 PPT、完整 HTTP/代理/上传大小、特定客户文件、实际大屏翻页验收。HTTP和大屏入口另按现有 tests/verify_deck_import_browser.py 做完整测试，勿在有人使用的大屏上测试。

不要用 sudo/root 的交互 shell 代替服务上下文。若不确定真实启动身份和限制，维护方可先在服务机只读查看 `systemctl show kunyu-app -p User -p Group -p WorkingDirectory -p FragmentPath -p NoNewPrivileges -p RestrictNamespaces`，再使用其已有的同等隔离维护入口和同一个 Python；不要为预检重启服务。回报只需失败时间、格式、对应 `phase=… reason=…`，无需客户文件、完整日志、环境变量、令牌或密码。
