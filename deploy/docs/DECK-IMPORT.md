# 编导台文稿导入排障

“添加文稿”支持 PPT、PPTX、PDF，单份不超过 32 MiB、1–50 页。先选页，再点“应用到待播”、确认上屏；选页本身不会切换观众画面。

| 现象 | 确认与处理 |
| --- | --- |
| 直接访问成功，经路径中转上传 403 | 同步更新 `deploy/relay/kunyu_path_proxy.py` 并重启该中转。若外层 TLS 代理重写 Host，应在**中转进程**明确设置唯一的 `KUNYU_DECK_PUBLIC_ORIGIN`，例如 `https://meeting.example.org:8443`（含实际端口，不带 `/kunyu`）。不信任浏览器提交的 `X-Forwarded-Host`，也不要取消来源和令牌检查。配置一项代表一个对外入口。 |
| 上传 413、入库记录没有新增 | 检查每一层入口的请求体上限；允许完整 multipart 信封（略大于 32 MiB），并保留应用自身 32 MiB 文件限制。 |
| 入口 502/504 或等待超时 | 核对应用日志、转换工具及外层代理读取超时。本仓库的中转只给文稿 POST 最多 180 秒等候响应头，以容纳三个有上限的转换步骤；不自动重传。 |
| 422，服务器转换环境未就绪 | 后端需要允许 bubblewrap 用户/网络命名空间，安装 Poppler（pdfinfo、pdftoppm）；PPT/PPTX 还需可用的 LibreOffice Impress 和字体。不要关闭沙箱、提高容器权限或把原文稿直接作为网页返回。优先用测试环境的无敏感样本验证。 |
| 已入库显示页数，但某页读取失败 | 在编导台重试该页，检查同源页面 JPEG 是否仍存在。仅有页数不能证明图片已成功加载。切勿将未加载的页上屏；重试不影响当前播出。 |

浏览器验收：`CHROMIUM_BIN=/path/to/chromium python tests/verify_deck_import_browser.py`。需使用具有上述转换环境的独立测试机，不连真实会议。脚本自制三种格式的 29 页文件，验证从上传到大屏翻页的内容，并另验同源路径中转。测试样本生成需要本机有 `soffice`、Python 的 `python-pptx` 和 `reportlab`（非产品新依赖）。
