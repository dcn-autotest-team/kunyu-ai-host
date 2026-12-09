# 编导专家台和本机彩排：审阅记录

基线：`main@b8f234338b2349ead2ae0be667b861a3c45ecdba`。只改编导前端、独立彩排与回归；本次不依赖未合并的 #33，也不替它修改普通台的工作流程。未改舞台播放器、控制协议、权限或部署配置。

## 为什么这样改

- **专家台**：来源、节目输出、待播、上屏、回切与应急是主工作区；控制权与舞台回执必须一眼能看见。去掉装饰命令行、假议程/固定进度条、重复英文。读状态才用的资料移到「工具与诊断」，但字幕、声音和录制状态不折叠。窄屏沿底部保留切换和应急键。
- **新手**：用「嘉宾登台」「会中茶歇」两件真实任务，分别练准备、上屏、回切。当前目标只提示一项动作，可求助、跳过或退出。进度看正确预览和模拟回执，不按点击数给分。独立标签页内没有现场传输、存储、设备权限或租约。
- 设计参照：[OBS 的 Studio Mode](https://obsproject.com/kb/OBS-Studio-Overview)、[按需展开的 Details](https://design-system.service.gov.uk/components/details/)、[Apple：Onboarding](https://developer.apple.com/design/human-interface-guidelines/onboarding)、[WAI-ARIA：模态对话框与焦点](https://www.w3.org/WAI/ARIA/apg/patterns/dialog-modal/)。

## 浏览器对照

相同本地 fixture、同一 Chromium，真实 `console.html → 练一次切播`；专家截图为**只读模拟舞台、未连接数字人**，不是生产故障或上线证明。观察视口：桌面 1440×900、手机 390×844。

| 页面 | main 桌面 | 候选桌面 | 候选手机 |
|---|---|---|---|
| 专家台 | [原界面](director-expert-guide/base-expert-desktop.webp) | [新界面](director-expert-guide/candidate-expert-desktop.webp) | [应急操作栏](director-expert-guide/candidate-expert-phone.webp) |
| 本机彩排 | [原界面](director-expert-guide/base-lesson-desktop.webp) | [新界面](director-expert-guide/candidate-lesson-desktop.webp) | [手机指引](director-expert-guide/candidate-lesson-phone.webp) |

## 实测门禁

- `node --test tests/console_director.test.cjs tests/console_practice.test.cjs`：**11 通过、0 失败、0 跳过**。
- `python -m unittest -v tests.test_console_spotlight tests.test_console_stage_safety tests.test_console_director tests.test_console_practice tests.test_console_graphic tests.test_console_programme`：**25 通过、0 失败、0 跳过**，51.134 秒。含一个 Node 子套件包装项，不应把两行数字相加当作独立用例数。
- 专家台 1440、1024、390、320 宽：实际检查按钮中心的命中目标，而非只查 DOM；手机滚动到底仍可点应急。短按不遮断；长按后可恢复。黑场不静音。打开诊断、切换工作区、在输入或抽屉内操作不会意外切播。真实接管/切播/恢复仅发送给内存模拟器；控制面回包与舞台应用分开呈现。
- 彩排 1440、720、600、390、320 宽，含强制配色、减弱动效、200% 字号输入；键盘完成两场，弹窗 Escape 回原素材，退出回到结束标题。错名/未应用草稿不会得分，模拟回执前不更新节目画面，忽略重复切换；跳过/退出清除本场状态。所有彩排请求严格限静态白名单，共享服务写入 **0**，并检测存储、设备/WebRTC/网络 API 及 CSP 违规。
- 实测中发现旧磨砂面板会在手机裁掉固定操作栏；候选清除了该祖先的滤镜，并新增滚动后命中测试。原始选择性副本一度缺资料分页脚本；补齐 main 对应 blob 后才记录最终成绩。

## 放行边界

这是实现者在冻结输入上跑的本机 UI 与控制器回归，不是独立现场验收。**全仓测试和完整 `show_control_gate.py` 本次未运行**；隔离副本缺少该门禁的完整应用树。真实 GPU/媒体、设备、投影、外放、生产主机和登录环境均未验证。审核时先核对当前 main 和 #33 的重叠文件，合并队列再跑仓库门禁；若回执口径、练习隔离、应急可达性回退，勿合并。尚未部署，关闭草稿即可撤回；如后续合并，再整体回退本 PR。
